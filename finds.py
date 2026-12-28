"""Possible people the drone's camera has spotted, placed on the real ground and shared as "finds".

The detector (detector.py, GET http://127.0.0.1:8094/detections) says where in each camera picture it saw a person:
a box in pixels and the drone's position and attitude at that moment. This file turns each box into a place on the
ground, and gathers repeated sightings of the same person into one numbered find that a person then confirms or
calls a false alarm. Pure: no network except fetch(), no clock except what callers pass in.

    spot = locate(box, pose, ground, flat)   # (lat, lon, ground height above sea level, uncertainty in m) or None
    book = FindBook()
    new = book.add_frame(frame, now, flat=flat, ground=ground)   # numbers of finds made by this frame
    book.mark(3, CONFIRMED, by="Kwaw")
    book.configure(min_score=0.5, min_frames=2)   # the cockpit's confidence threshold

A find starts as a CANDIDATE, seen in the cockpit only; it becomes POSSIBLE (shown on the phones) once it is seen in
min_frames separate pictures within WINDOW seconds, or once with a score of SURE or more. Boxes labelled with one of
CLUES (a backpack, say) become finds of kind "clue", which never merge with people.

How a box becomes a place: the person's feet are the bottom middle of the box. A line (a ray) leaves the camera
through that pixel; we follow it out from the drone a metre at a time until it goes below the ground (ground.py's
heights, in metres above sea level, the same reference as the autopilot's amsl). Without ground heights there, the
ground is taken to be level with where the drone took off (amsl - height).

The camera (sim_models/x500_feed): 640 x 360 pixels, 1.2 rad (68.8 deg) across, square pixels, looking the way the
drone faces and pitched search_plan.PITCH_DEG below the drone's nose. Its 0.12 m / 0.20 m offset from the drone's centre is ignored.
Axes here are the autopilot's: forward, right, down on the drone; north, east, down on the ground.
"""
import json
import math
import re
import threading
import urllib.request
from dataclasses import asdict, dataclass

import geo
import search_plan

DETECTOR = "http://127.0.0.1:8094/detections"
WIDTH, HEIGHT = 640, 360          # pixels
HFOV = 1.2                        # radians, edge to edge across
TILT = math.radians(search_plan.PITCH_DEG)   # camera below the drone's nose (one number, kept by the planner)
STEP = 1.0                        # metres between looks along the ray
REACH = 1500.0                    # metres along the ray before giving up
MAX_RANGE = 150.0                 # metres along the ground: further away a person is a few pixels, too rough to share
AIM = 0.026                       # radians: how far off a box's feet and the drone's attitude can be (about 1.5 deg)
NEAREST = 2.0                     # metres: the least uncertainty a place is ever given
WORST = 200.0                     # metres: and the most

CANDIDATE, POSSIBLE, CONFIRMED, FALSE = "candidate", "possible", "confirmed", "false"
LOOK = "look"                     # "look 3" in chat: fly back and circle find 3 (look_again.py), not a state
FORGET = 600.0                    # seconds: a possible find not seen again for this long is dropped (10 min)
CANDIDATE_FORGET = 60.0           # seconds: a candidate (only in the cockpit) not seen again for this long is dropped

# Alert-volume control: a search team swamped by false alarms stops trusting the drone, so a sighting only reaches the
# phones once it has held up. Until then it is a CANDIDATE, listed in the cockpit only.
MIN_SCORE = 0.35                  # boxes the detector is less sure of than this are ignored (the cockpit's slider)
SCORE_RANGE = (0.2, 0.9)          # what the slider may set
MIN_FRAMES = 3                    # seen in this many separate pictures ...
FRAMES_RANGE = (1, 10)
WINDOW = 10.0                     # ... within this many seconds, and it goes to the phones
SURE = 0.75                       # or seen once with at least this score

PERSON = "person"
CLUES = ("backpack", "handbag", "suitcase", "umbrella")   # things a missing person may have dropped: finds of kind "clue"
COLOUR_WORD = re.compile(r"[a-z][a-z -]{0,19}")          # the detector's colour, a plain word or two ("red", "dark blue")
MERGE = 8.0                       # metres: sightings at least this close are the same person
SAME_FRAME = 1.5                  # metres: two boxes in one picture this close are one person boxed twice
LOWEST = 5.0                      # metres up: pictures from lower (on the ground, taking off) see other drones and
                                  # the ground crew close up, and are never searched
KEEP_FRAMES = 500                 # frames remembered, so the detector's overlapping lists are counted once


def rotate(v, roll, pitch, yaw):
    """A forward-right-down vector on the drone turned into north-east-down on the ground (angles in radians,
    roll right wing down, pitch nose up, yaw clockwise from north: the autopilot's order, yaw then pitch then roll)."""
    x, y, z = v
    cr, sr, cp, sp, cy, sy = math.cos(roll), math.sin(roll), math.cos(pitch), math.sin(pitch), math.cos(yaw), math.sin(yaw)
    y, z = y * cr - z * sr, y * sr + z * cr              # roll, about forward
    x, z = x * cp + z * sp, -x * sp + z * cp             # pitch, about right
    x, y = x * cy - y * sy, x * sy + y * cy              # yaw, about down
    return x, y, z


def ray(u, v, pose, width=WIDTH, height=HEIGHT):
    """The unit direction (north, east, down) from the camera through pixel (u, v); u across from the left, v down
    from the top. pose: heading, pitch, roll in degrees."""
    focal = (width / 2) / math.tan(HFOV / 2)
    cam = (1.0, (u - width / 2) / focal, (v - height / 2) / focal)
    body = rotate(cam, 0.0, -TILT, 0.0)                  # the camera is pitched down on the drone
    d = rotate(body, math.radians(pose.get("roll") or 0.0), math.radians(pose.get("pitch") or 0.0),
               math.radians(pose.get("heading") or 0.0))
    size = math.sqrt(sum(c * c for c in d))
    return tuple(c / size for c in d)


def locate(box, pose, ground=None, flat=None, width=WIDTH, height=HEIGHT):
    """Where a person stands, from their box: (lat, lon, ground_h, uncertainty_m) or None when the ray from the camera
    through their feet meets no ground within REACH, or meets it more than MAX_RANGE away.
    box: {x0, y0, x1, y1} in pixels. pose: {lat, lon, height (above take-off), amsl, heading, pitch, roll}.
    ground: a ground.Ground (or anything with height(east, north) -> metres above sea level or None).
    flat: the geo.Flat the ground's east/north are measured from (needed with a ground)."""
    try:
        u, v = (float(box["x0"]) + float(box["x1"])) / 2, max(float(box["y0"]), float(box["y1"]))
        lat0, lon0, amsl = float(pose["lat"]), float(pose["lon"]), float(pose["amsl"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in (u, v, lat0, lon0, amsl)):
        return None
    flat = flat or geo.Flat(lat0, lon0)
    level = amsl - float(pose.get("height") or 0.0)        # the take-off ground, where there are no heights
    e0, n0 = flat.metres(lat0, lon0)
    dn, de, dd = ray(u, v, pose, width, height)

    def below(s):
        """How far the ground is above the ray's point s metres out (positive: the ray is underground)."""
        h = ground.height(e0 + de * s, n0 + dn * s) if ground is not None else None
        h = level if h is None else h
        return h - (amsl - dd * s), h

    last, (gap, h) = 0.0, below(0.0)
    if gap >= 0:                                           # the camera is already at or under the ground
        return None
    s = STEP
    while s <= REACH:
        gap, h = below(s)
        if gap >= 0:
            lo, hi = last, s                               # the ground is crossed between these: halve the gap
            for _ in range(12):
                mid = (lo + hi) / 2
                if below(mid)[0] >= 0:
                    hi = mid
                else:
                    lo = mid
            gap, h = below(hi)
            across = math.hypot(dn, de) * hi
            if across > MAX_RANGE:
                return None
            lat, lon = flat.latlon(e0 + de * hi, n0 + dn * hi)
            graze = max(math.asin(min(max(dd, 0.0), 1.0)), 0.05)   # a flatter ray smears the place out along it
            uncertainty = min(max(NEAREST + hi * AIM / math.sin(graze), NEAREST), WORST)
            return lat, lon, h, uncertainty
        last, s = s, s + STEP
    return None


def metres_apart(a_lat, a_lon, b_lat, b_lon):
    north, east = geo.metres_per_degree((a_lat + b_lat) / 2)
    return math.hypot((a_lat - b_lat) * north, (a_lon - b_lon) * east)


@dataclass
class Find:
    n: int                        # 1, 2, 3 ... in the order they were first seen
    lat: float
    lon: float
    ground_h: float               # metres above sea level
    uncertainty: float            # metres
    drone: int                    # which drone first saw them
    first_seen: float
    last_seen: float
    sightings: int = 1
    best_score: float = 0.0
    snapshot: str | None = None   # the picture of the best sighting, a file name in finds/
    range_m: float = 0.0          # how far from the drone the last sighting was
    state: str = CANDIDATE
    by: str | None = None         # who confirmed it or called it false
    kind: str = PERSON            # "person", or "clue" (a thing in CLUES)
    label: str = PERSON           # the detector's word for it: "person", "backpack" ...
    colour: str | None = None     # the detector's colour word for their top or the thing, if it gave one
    box: list | None = None       # [x0, y0, x1, y1]: where it is in the best picture, in that picture's pixels
    frame: list | None = None     # [width, height] of that picture
    weight: float = 0.0           # the sum of 1/uncertainty^2 over the sightings, for the running average
    recent: list | None = None    # when it was seen in the last WINDOW seconds, one time per picture

    def public(self):
        d = asdict(self)
        del d["weight"], d["recent"]
        return d


SNAPSHOT = re.compile(r"\d{10,16}\.jpg")


def colour_word(said):
    """The detector's colour as a short plain word ("red", "dark blue"), or None for anything else."""
    said = said.strip().lower() if isinstance(said, str) else ""
    return said if COLOUR_WORD.fullmatch(said) else None


def pixels(values):
    """Numbers as whole pixels, or None if any is not a finite number."""
    try:
        values = [float(v) for v in values]
    except (TypeError, ValueError):
        return None
    return [round(v) for v in values] if all(math.isfinite(v) for v in values) else None


def snapshot_name(t):
    """The detector's picture of a frame taken at unix time t: finds/<unix milliseconds>.jpg (its file name)."""
    return f"{int(round(float(t) * 1000))}.jpg"


class FindBook:
    """Every find, merging new sightings into the nearest find of the same person. Safe from the hub's event loop and
    its HTTP thread at once."""

    def __init__(self, forget=FORGET, merge=MERGE, min_score=MIN_SCORE, min_frames=MIN_FRAMES, window=WINDOW, sure=SURE):
        self.forget, self.merge = forget, merge
        self.min_score, self.min_frames, self.window, self.sure = min_score, min_frames, window, sure
        self.finds = {}            # n -> Find
        self.next = 1
        self.frames = {}           # (drone, t) -> when first seen: the detector lists each frame several times
        self.lock = threading.Lock()

    def settings(self):
        with self.lock:
            return {"min_score": self.min_score, "min_frames": self.min_frames, "window_s": self.window, "sure": self.sure}

    def configure(self, min_score=None, min_frames=None):
        """The cockpit's confidence threshold and how many pictures make a find. Raises ValueError for a value out of
        SCORE_RANGE / FRAMES_RANGE (nothing is changed then). Returns the numbers of candidates that now qualify and
        have become possible (fewer pictures asked for), for the phones."""
        if min_score is not None:
            if isinstance(min_score, bool) or not isinstance(min_score, (int, float)) or not math.isfinite(min_score) \
                    or not SCORE_RANGE[0] <= min_score <= SCORE_RANGE[1]:
                raise ValueError(f"min_score must be between {SCORE_RANGE[0]} and {SCORE_RANGE[1]}")
        if min_frames is not None:
            if isinstance(min_frames, bool) or not isinstance(min_frames, (int, float)) or min_frames != int(min_frames) \
                    or not FRAMES_RANGE[0] <= min_frames <= FRAMES_RANGE[1]:
                raise ValueError(f"min_frames must be a whole number from {FRAMES_RANGE[0]} to {FRAMES_RANGE[1]}")
        with self.lock:
            if min_score is not None:
                self.min_score = round(float(min_score), 3)
            if min_frames is not None:
                self.min_frames = int(min_frames)
            return [f.n for f in sorted(self.finds.values(), key=lambda f: f.n) if self.promote(f)]

    def promote(self, f):
        """A candidate seen in enough pictures lately, or once very surely, becomes possible (goes to the phones).
        Returns whether it did just now. Called with the lock held."""
        if f.state != CANDIDATE:
            return False
        lately = [t for t in f.recent or () if f.last_seen - t < self.window]
        if len(lately) >= self.min_frames or f.best_score >= self.sure:
            f.state = POSSIBLE
            return True
        return False

    def sighting(self, lat, lon, ground_h, uncertainty, score, drone, now, snapshot=None, range_m=0.0, busy=(),
                 kind=PERSON, label=PERSON, colour=None, box=None, frame=None):
        """One placed person (or clue). Returns (find, shown): shown when this sighting made it a possible find, one
        for the phones. busy: finds already matched in the same picture (two people side by side are two finds, not
        one seen twice). A sighting near a find called false joins it quietly. A person and a clue never merge, nor two
        different kinds of clue. box: [x0, y0, x1, y1] in the picture `snapshot`, frame: its [width, height]."""
        with self.lock:
            best, near = None, None
            for f in self.finds.values():
                if f.n in busy or f.kind != kind or (kind != PERSON and f.label != label):
                    continue
                d = metres_apart(lat, lon, f.lat, f.lon)
                if d <= max(self.merge, 2 * max(uncertainty, f.uncertainty)) and (near is None or d < near):
                    best, near = f, d
            w = 1.0 / max(uncertainty, NEAREST) ** 2
            if best is None:
                best = Find(self.next, lat, lon, ground_h, uncertainty, drone, now, now, best_score=score,
                            snapshot=snapshot, range_m=range_m, kind=kind, label=label, colour=colour, box=box,
                            frame=frame, weight=w, recent=[now])
                self.finds[best.n] = best
                self.next += 1
                return best, self.promote(best)
            best.recent = [t for t in (best.recent or []) if now - t < self.window] + [now]
            total = best.weight + w                        # running average, the surer sightings counting more
            best.lat = (best.lat * best.weight + lat * w) / total
            best.lon = (best.lon * best.weight + lon * w) / total
            best.ground_h = (best.ground_h * best.weight + ground_h * w) / total
            best.weight = total
            best.uncertainty = max(1.0 / math.sqrt(total), NEAREST)
            best.sightings += 1
            best.last_seen = max(best.last_seen, now)
            best.range_m = range_m
            better = score > best.best_score
            if better or (best.snapshot is None and snapshot):
                best.best_score = max(best.best_score, score)
                if snapshot or best.snapshot is None:      # the box always goes with the picture it was drawn on
                    best.snapshot, best.box, best.frame = snapshot or best.snapshot, box, frame
                    best.colour = colour or best.colour
            if colour and best.colour is None:
                best.colour = colour
            return best, self.promote(best)

    def add_frame(self, frame, now, flat=None, ground=None, snapshot_exists=None):
        """One detector frame ({t, drone, pose, width, height, boxes}). Returns the numbers of finds it made possible
        (new for the phones); candidates it made or added to are only in the listing. Boxes below the threshold
        (min_score) are ignored. A frame already seen does nothing. snapshot_exists(name): whether finds/<name> is
        there to show."""
        try:
            key = (int(frame.get("drone") or 0), float(frame["t"]))
            pose = frame["pose"]
        except (KeyError, TypeError, ValueError, AttributeError):
            return []
        with self.lock:
            if key in self.frames:
                return []
            self.frames[key] = now
            if len(self.frames) > KEEP_FRAMES:
                for k in sorted(self.frames, key=self.frames.get)[:len(self.frames) - KEEP_FRAMES]:
                    del self.frames[k]
        # the detector names the picture itself ("find": "finds/<ms>.jpg"): use its name, as rounding the time here can
        # land a millisecond away from the detector's; work it out from the time only when it doesn't say
        given = frame.get("find")
        name = given.rsplit("/", 1)[-1] if isinstance(given, str) and SNAPSHOT.fullmatch(given.rsplit("/", 1)[-1]) else snapshot_name(key[1])
        snap = name if snapshot_exists is None or snapshot_exists(name) else None
        made, busy, placed = [], set(), []
        try:
            if float(pose.get("height") if pose.get("height") is not None else LOWEST) < LOWEST:
                return []
        except (TypeError, ValueError, AttributeError):
            return []
        width, height = frame.get("width") or WIDTH, frame.get("height") or HEIGHT
        for box in frame.get("boxes") or []:
            label = box.get("label", PERSON) if isinstance(box, dict) else None
            if label != PERSON and label not in CLUES:
                continue
            try:
                score = float(box.get("score") or 0.0)
            except (TypeError, ValueError):
                continue
            if score < self.min_score:
                continue                   # too unsure to be worth anyone's time (the cockpit's threshold)
            spot = locate(box, pose, ground, flat, width, height)
            if spot is None:
                continue
            lat, lon, h, unc = spot
            if any(metres_apart(lat, lon, a, b) < SAME_FRAME and k == label for a, b, k in placed):
                continue                   # the same person boxed twice (body and legs, say): not a second person
            placed.append((lat, lon, label))
            range_m = metres_apart(lat, lon, float(pose["lat"]), float(pose["lon"]))
            f, shown = self.sighting(lat, lon, h, unc, score, key[0], key[1], snap, range_m, busy,
                                     kind=PERSON if label == PERSON else "clue", label=label,
                                     colour=colour_word(box.get("colour")),
                                     box=pixels(box[k] for k in ("x0", "y0", "x1", "y1")), frame=pixels((width, height)))
            busy.add(f.n)
            if shown:
                made.append(f.n)
        return made

    def mark(self, n, state, by):
        """A person says find n is a real person (CONFIRMED) or not (FALSE). Returns the find, or None if there is
        no such find."""
        if state not in (CONFIRMED, FALSE):
            raise ValueError(f"not a state: {state!r}")
        with self.lock:
            f = self.finds.get(n)
            if f is None:
                return None
            f.state, f.by = state, by
            return f

    def tidy(self, now):
        """Drops possible finds unseen for `forget` seconds, and false ones too (they only kept quiet the sightings
        of the same thing meanwhile), and candidates unseen for CANDIDATE_FORGET. Confirmed finds stay. Returns the
        dropped finds that phones still show."""
        with self.lock:
            gone = [f for f in self.finds.values() if f.state != CONFIRMED and now - f.last_seen >
                    (min(CANDIDATE_FORGET, self.forget) if f.state == CANDIDATE else self.forget)]
            for f in gone:
                del self.finds[f.n]
        return [f for f in gone if f.state == POSSIBLE]

    def get(self, n):
        with self.lock:
            return self.finds.get(n)

    def listing(self):
        with self.lock:
            return [f.public() for f in sorted(self.finds.values(), key=lambda f: f.n)]

    def clear(self):
        """Forgets every find (the place being flown changed). Returns the ones phones show."""
        with self.lock:
            gone = [f for f in self.finds.values() if f.state in (POSSIBLE, CONFIRMED)]
            self.finds.clear()
            self.frames.clear()
        return gone


COMMAND = re.compile(r"\s*@?(?:drone\b[\s,:]*)?(confirm|confirmed|false|look(?:\s+again)?(?:\s+at)?)\s*(?:#\s*)?(\d{1,5})"
                     r"\s*[.!]?\s*$", re.I)


def parse_command(text):
    """'confirm 3', 'false 3' or 'look 3' ('look again 3', 'look at #3'; any case, '#3' too, 'drone' in front
    allowed) as (CONFIRMED / FALSE / LOOK, 3); None otherwise."""
    m = COMMAND.fullmatch(text or "")
    if not m:
        return None
    word = m.group(1).lower()
    return (CONFIRMED if word.startswith("confirm") else LOOK if word.startswith("look") else FALSE), int(m.group(2))


def fetch(url=DETECTOR, opener=urllib.request.urlopen):
    """The detector's latest frames as its dict, or None if it is not answering."""
    try:
        with opener(url, timeout=2) as r:
            d = json.loads(r.read())
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None
