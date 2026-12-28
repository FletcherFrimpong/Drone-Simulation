"""Possible people the drone has spotted (finds.py), on every phone and in the cockpit.

picture.py (the TAK hub) owns one FindsHub: twice a second it hands it the detector's latest frames and sends the CoT
events it returns; it hands it every GeoChat line, so "confirm 3" and "false 3" work from a phone; and its :8092 web
server answers the cockpit's /finds questions through http_get and http_post here. Nothing here touches the network.

On the phones each find is one spot marker under a fixed ID, "<drone uid>.find.<n>", so resending it moves the one
marker: yellow "Person? #3 (red top)" while possible, red "Person #3" once a person has confirmed it; a clue (finds.CLUES)
is blue, "Clue? #5 backpack". A false alarm or a possible find nobody has seen for 10 minutes is deleted from every
phone (t-x-d-d, as tak_shapes.delete_event). A find reaches the phones only once it has held up (finds.py: seen in
enough pictures, or once very surely): until then it is a candidate, in the cockpit's list only. It is then announced in
All Chat Rooms. Pictures stay in the cockpit: phones get where the person is in the picture, in words.

Who may confirm, call false or "look <n>" (fly back and circle it, look_again.py): the people allowed to task the
drone (certs/taskers.txt, read by tak_tasking.load_taskers), and the cockpit. The cockpit's confidence threshold and
pictures-needed (POST /finds/settings) are kept in finds_settings.json.
"""
import json
import re
import xml.etree.ElementTree as ET
import threading
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

import finds
import tak_shapes
import tak_tasking
import team

HERE = Path(__file__).parent
FINDS = HERE / "finds"                  # detector.py saves a picture of each frame with a person here (not committed)
SETTINGS = HERE / "finds_settings.json" # the cockpit's threshold and pictures-needed, kept over restarts (not committed)
DRONE_UID = tak_shapes.DRONE_UID
POSSIBLE_STALE = 600                    # seconds phones keep a possible find if it stops being sent (10 min)
CONFIRMED_STALE = 3600                  # and a confirmed one
RESEND = 60                             # seconds between resends of an unchanged find, well inside its stale time
QUICKEST = 5                            # seconds: a find that only gained sightings is resent no faster than this
CHAT_AGE = 120                          # seconds: an older chat line is a phone replaying its history, not a command
POSSIBLE_COLOUR = tak_shapes.argb(255, 255, 214, 0)      # yellow
CONFIRMED_COLOUR = tak_shapes.argb(255, 255, 0, 0)       # red
CLUE_COLOUR = tak_shapes.argb(255, 0, 122, 255)          # blue: a thing, not a person
CLUE_CONFIRMED_COLOUR = tak_shapes.argb(255, 88, 86, 214)    # indigo


def drone_names(n):
    """(TAK uid, callsign) of drone n: fleet.py's when it is there, else the first drone's own names."""
    try:
        import fleet
        d = fleet.drone(n)
        return d["uid"], d["callsign"]
    except (ImportError, IndexError, KeyError, TypeError, ValueError):
        return (DRONE_UID, tak_tasking.DRONE_CALLSIGN) if not n else (f"{DRONE_UID}-{n + 1}", f"X500-{n + 1} (sim)")


def find_uid(f):
    return f"{drone_names(f.drone)[0]}.find.{f.n}"


def callsign(f):
    """'Person? #4 (red top)', 'Person #4' once confirmed; 'Clue? #5 backpack (red)'."""
    mark = "" if f.state == finds.CONFIRMED else "?"
    if f.kind == finds.PERSON:
        return f"Person{mark} #{f.n}" + (f" ({f.colour} top)" if f.colour else "")
    return f"Clue{mark} #{f.n} {f.label}" + (f" ({f.colour})" if f.colour else "")


def what(f):
    """'person', 'person in a red top', 'red backpack'."""
    if f.kind == finds.PERSON:
        return "person" + (f" in a {f.colour} top" if f.colour else "")
    return f"{f.colour} {f.label}" if f.colour else f.label


def in_picture(f):
    """Where in the drone's best picture of it the find is, in words (phones get no pictures)."""
    if not f.box or not f.frame or len(f.box) != 4 or len(f.frame) != 2 or min(f.frame) <= 0:
        return ""
    x0, y0, x1, y1 = f.box
    w, h = f.frame
    across = ("left", "middle", "right")[min(2, max(0, int(3 * (x0 + x1) / 2 / w)))]
    down = ("top", "middle", "bottom")[min(2, max(0, int(3 * (y0 + y1) / 2 / h)))]
    part = "the middle" if across == down == "middle" else f"the {down} {across}" if down != "middle" else f"the {across}"
    return f" In the drone's best picture it is at {part}: pixels {x0}-{x1} across, {y0}-{y1} down, of {w} x {h}."


def clock(t):
    return time.strftime("%H:%M:%S", time.gmtime(t)) + " UTC"


def remarks(f):
    """What a phone shows when the find is tapped."""
    clue = "" if f.kind == finds.PERSON else " (a clue)"
    text = (f"{'Confirmed' if f.state == finds.CONFIRMED else 'Possible'} {what(f)}{clue} seen by the drone's camera. "
            f"First seen {clock(f.first_seen)}, last {clock(f.last_seen)}; seen {f.sightings} time{'s' if f.sightings != 1 else ''}; "
            f"best score {f.best_score:.2f}; {f.range_m:.0f} m from the drone; within about {f.uncertainty:.0f} m."
            + in_picture(f))
    if f.state == finds.CONFIRMED:
        return text + (f" Confirmed by {f.by}." if f.by else "")
    return text + (f" Reply 'confirm {f.n}', 'false {f.n}' or 'look {f.n}', or change its colour and Send: "
                   f"red to confirm, white for a false alarm.")


def find_marker(f, now, geoid):
    """One find as a spot marker (b-m-p-s-m) standing on the ground, linked to the drone that saw it."""
    uid, _ = drone_names(f.drone)
    confirmed = f.state == finds.CONFIRMED
    if f.kind == finds.PERSON:
        colour = CONFIRMED_COLOUR if confirmed else POSSIBLE_COLOUR
    else:
        colour = CLUE_CONFIRMED_COLOUR if confirmed else CLUE_COLOUR
    return (tak_shapes.head(find_uid(f), "b-m-p-s-m", now, CONFIRMED_STALE if confirmed else POSSIBLE_STALE,
                            f.lat, f.lon, f.ground_h + geoid)
            + f'<detail><contact callsign={quoteattr(callsign(f))}/><color argb="{colour}"/>'
            + f'<link uid={quoteattr(uid)} relation="p-p" type="a-f-A-M-H-Q"/>'
            + f'<remarks>{tak_shapes.clean(remarks(f))}</remarks></detail></event>')


def announcement(f):
    """The All Chat Rooms line for a new find."""
    times = f"{f.sightings} time{'s' if f.sightings != 1 else ''}"
    if f.kind == finds.PERSON:
        name = f"possible person #{f.n}" + (f" ({f.colour} top)" if f.colour else "")
    else:
        name = f"possible clue #{f.n}, a {what(f)},"
    return (f"Drone: {name} at {f.lat:.4f}, {f.lon:.4f} (seen {times}). "
            f"Reply 'confirm {f.n}' or 'false {f.n}'.")


def cockpit_origins():
    """The drones' cockpit pages (8091, 8101 ...): the only web pages that may change the finds settings themselves."""
    import drones
    return frozenset(f"http://{host}:{d['cockpit_port']}" for d in drones.enabled() for host in ("localhost", "127.0.0.1"))


def queue_order(d):
    """The cockpit's review queue: possible finds first, then candidates, each newest first; then confirmed, false."""
    return ((finds.POSSIBLE, finds.CANDIDATE, finds.CONFIRMED, finds.FALSE).index(d["state"])
            if d["state"] in (finds.POSSIBLE, finds.CANDIDATE, finds.CONFIRMED, finds.FALSE) else 4, -d["n"])


class FindsHub:
    """The finds as picture.py shares them: the FindBook, what each phone has been sent, and the detector's state."""

    def __init__(self, book=None, team_book=None, folder=FINDS, allowed=None, settings=SETTINGS):
        self.book = book or finds.FindBook()
        self.settings_file = Path(settings)
        self.load_settings()
        self.team = team_book            # a team.TeamBook: the drone's chat lines also show in the cockpit's chat
        self.folder = Path(folder)
        self.allowed = allowed           # None: read certs/taskers.txt each time, so edits apply at once
        self.place, self.flat, self.ground = None, None, None
        self.geoid = 0.0
        self.sent = {}                   # n -> (what was sent: state and position, when)
        self.heard = {}                  # chat message id -> when: a line relayed twice is one command
        self.detector = {"ok": False, "running": False, "model": ""}
        self.lock = threading.Lock()     # the event loop and the HTTP thread both send

    # ---- the cockpit's threshold and pictures-needed
    def load_settings(self):
        """The settings saved last time; a missing or broken file (or a value out of range) leaves the defaults."""
        try:
            saved = json.loads(self.settings_file.read_text())
            self.book.configure(min_score=saved.get("min_score"), min_frames=saved.get("min_frames"))
        except (OSError, ValueError, AttributeError):
            pass

    def change_settings(self, wanted, now):
        """{"min_score": x, "min_frames": n} (either) from the cockpit. Raises ValueError for a bad value. Saves them, and
        returns the CoT events for candidates that now qualify (fewer pictures needed)."""
        if not isinstance(wanted, dict) or not ({"min_score", "min_frames"} & set(wanted)):
            raise ValueError('say {"min_score": 0.2-0.9, "min_frames": 1-10}')
        made = self.book.configure(min_score=wanted.get("min_score"), min_frames=wanted.get("min_frames"))
        kept = {k: v for k, v in self.book.settings().items() if k in ("min_score", "min_frames")}
        try:
            spare = self.settings_file.with_suffix(".tmp")
            spare.write_text(json.dumps(kept) + "\n")
            spare.replace(self.settings_file)          # whole or not at all
        except OSError:
            pass                                       # used now; only lost at the next restart
        return self.due(now) + self.announce(made, now)

    # ---- the place being flown
    def set_place(self, place, flat=None, ground=None, now=None):
        """Use the ground of another place. Finds from the old place come off the phones; returns those deletes."""
        if place == self.place:
            return []
        if flat is None:
            import geo
            import ground as ground_heights
            flat, ground = geo.centre_of(place), ground_heights.Ground.load(place)
        old, self.place, self.flat, self.ground = self.place, place, flat, ground
        if old is None:
            return []
        self.book.clear()
        return self.due(time.time() if now is None else now)

    # ---- the detector's frames
    def update(self, data, now, geoid=None, place=None):
        """The detector's answer (finds.fetch(), None when it is not answering): files its frames, then returns the CoT
        events to send to every phone: new and changed markers, deletes, and a chat line for each new find."""
        out = self.set_place(place, now=now) if place is not None else []
        if geoid is not None:
            self.geoid = geoid
        self.detector = {"ok": data is not None, "running": bool((data or {}).get("running")),
                         "model": str((data or {}).get("model") or "")[:80]}
        made = []
        for frame in (data or {}).get("frames") or []:
            if isinstance(frame, dict):
                made += self.book.add_frame(frame, now, self.flat, self.ground, self.snapshot_exists)
        out += self.due(now)
        return out + self.announce(made, now)     # after the whole batch, so the line counts every sighting in it

    def announce(self, numbers, now):
        """A chat line for each find just made possible."""
        out = []
        for n in numbers:
            f = self.book.get(n)
            if f is not None and f.state == finds.POSSIBLE:
                out.append(self.say(announcement(f), f, now))
        return out

    def snapshot_exists(self, name):
        return finds.SNAPSHOT.fullmatch(name) is not None and (self.folder / name).is_file()

    def due(self, now):
        """Markers that are new, changed or due a resend, and deletes for finds that have gone (expired, false or
        forgotten)."""
        self.book.tidy(now)
        out, live = [], set()
        with self.lock:
            for d in self.book.listing():
                f = finds.Find(**d)
                if f.state in (finds.FALSE, finds.CANDIDATE):     # candidates stay in the cockpit until they hold up
                    continue
                live.add(f.n)
                looks = (f.state, round(f.lat, 6), round(f.lon, 6), f.sightings)
                was = self.sent.get(f.n)
                if was and was[0] == looks and now - was[1] < RESEND:
                    continue
                if was and was[0][0] == f.state and now - was[1] < QUICKEST:     # only moved or seen again: not yet
                    continue
                self.sent[f.n] = (looks, now, find_uid(f))
                out.append(find_marker(f, now, self.geoid))
            for n in [n for n in self.sent if n not in live]:
                out.append(tak_shapes.delete_event(self.sent.pop(n)[2], now))
        return out

    def current(self, now):
        """Every live find's marker, for a phone that has just joined."""
        return [find_marker(finds.Find(**d), now, self.geoid) for d in self.book.listing()
                if d["state"] in (finds.POSSIBLE, finds.CONFIRMED)]

    # ---- confirming
    def say(self, text, f, now):
        uid, name = drone_names(f.drone)
        where = {"lat": f.lat, "lon": f.lon}
        if self.team is not None:
            return self.team.say(text, uid, name, now, **where)
        return team.chat_event(text, uid, name, now, **where)

    def mark(self, n, state, by, now):
        """Find n confirmed or called false by `by`. Returns (find or None, CoT events for every phone). A candidate
        called false goes quietly: the phones never heard of it."""
        was = self.book.get(n)
        unseen = was is not None and was.state == finds.CANDIDATE
        f = self.book.mark(n, state, by)
        if f is None:
            return None, []
        thing = "person" if f.kind == finds.PERSON else f"clue ({f.label})"
        words = f"Drone: {thing} #{n} confirmed by {by}." if state == finds.CONFIRMED else \
            f"Drone: #{n} marked a false alarm by {by}."
        if unseen and state == finds.FALSE:
            return f, self.due(now)
        return f, self.due(now) + [self.say(words, f, now)]

    def look(self, n, by, now):
        """Fly the drone that made find n back to it and circle it (look_again.py, builder B's), for a phone's "look <n>".
        Returns (CoT events for every phone, an answer for the sender only or None)."""
        f = self.book.get(n)
        if f is None:
            return [], f"There is no find #{n}."
        try:
            import look_again
        except ImportError:
            return [], "look again is not available yet"
        try:
            ok, said = look_again.request(getattr(f, "drone", 0) or 0, f.lat, f.lon, by)    # the drone that saw it
        except (OSError, ValueError) as e:
            ok, said = False, f"the cockpit is not answering ({type(e).__name__})"
        if not ok:
            return [], f"Could not look again at #{n}: {said}"
        return [self.say(f"Drone: looking again at #{n} for {by}.", f, now)], None

    def chat(self, xml_text, sender, now):
        """A GeoChat line from a phone. None if it is not "confirm <n>" / "false <n>" / "look <n>"; else (events for
        every phone, an answer for the sender only or None). sender: the name on the phone's certificate (None on the
        plain port). picture.py calls this off its event loop, as "look" waits for the cockpit to answer."""
        if "b-t-f" not in xml_text:
            return None
        line = team.parse_chat(xml_text)
        command = finds.parse_command(line["text"]) if line else None
        if command is None:
            return None
        if line["time"] is not None and now - line["time"] > CHAT_AGE:
            return None
        with self.lock:
            self.heard = {k: t for k, t in self.heard.items() if now - t < CHAT_AGE * 2}
            if line["id"] in self.heard:
                return None
            self.heard[line["id"]] = now
        state, n = command
        who = sender or tak_tasking.LOCAL
        allowed = tak_tasking.load_taskers() if self.allowed is None else self.allowed
        back = (lambda words: tak_tasking.chat_reply(line["from_uid"] or tak_tasking.ALL_CHAT, words, now,
                                                     line["from"] if line["from"] != "?" else None))
        if who not in allowed:
            return [], back(f"Refused: {who} may not confirm finds (not on the drone's tasking list).")
        if state == finds.LOOK:
            out, said = self.look(n, who, now)
            return out, back(said) if said else None
        f, out = self.mark(n, state, who, now)
        if f is None:
            return [], back(f"There is no find #{n}.")
        return out, None

    def edited(self, xml_text, sender, now):
        """A phone sent one of our find markers back with its colour changed (edit, then Send): red confirms it, white
        (or black) calls it a false alarm, as "confirm n" / "false n" would. None if it is not one of our finds or
        the colour says neither; else the CoT events for every phone. Same people as the chat commands."""
        if 'type="b-m-p-s-m"' not in xml_text or ".find." not in xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
            return None
        try:
            ev = ET.fromstring(xml_text)
        except ET.ParseError:
            return None
        m = re.fullmatch(r".+\.find\.(\d{1,5})", ev.get("uid", ""))
        f = self.book.get(int(m.group(1))) if m else None
        if f is None or ev.get("uid") != find_uid(f):
            return None
        colour = ev.find("detail/color")
        try:
            argb = int(colour.get("argb")) & 0xFFFFFFFF if colour is not None else None
        except (TypeError, ValueError):
            return None
        if argb is None:
            return None
        r, g, b = (argb >> 16) & 255, (argb >> 8) & 255, argb & 255
        if r > 180 and g < 100 and b < 100:
            state = finds.CONFIRMED
        elif min(r, g, b) > 200 or max(r, g, b) < 60:
            state = finds.FALSE
        else:
            return None                            # still yellow (or some other colour): nothing to do
        if f.state == state:
            return []
        who = sender or tak_tasking.LOCAL
        allowed = tak_tasking.load_taskers() if self.allowed is None else self.allowed
        if who not in allowed:
            return []
        _, out = self.mark(f.n, state, who, now)
        return out

    # ---- for the cockpit
    def listing(self, now):
        """Every find, in the review queue's order (queue_order), and the settings for the cockpit's slider."""
        out = []
        for d in sorted(self.book.listing(), key=queue_order):
            f = finds.Find(**d)
            out.append({**d, "uid": find_uid(f), "callsign": callsign(f), "age": round(max(0.0, now - f.last_seen), 1),
                        "jpg": f"/finds/{f.n}.jpg" if self.snapshot_path(f.n) else None})   # None once detector.py has deleted it
        return {"finds": out, "detector": self.detector, "settings": self.book.settings(), "updated": now}

    def snapshot_path(self, n):
        """The best picture of find n, only ever a file directly inside finds/ named <digits>.jpg; else None."""
        f = self.book.get(n)
        name = f.snapshot if f else None
        if not name or not finds.SNAPSHOT.fullmatch(name):
            return None
        folder = self.folder.resolve()
        path = (folder / name).resolve()
        return path if path.parent == folder and path.is_file() else None


JPG = re.compile(r"/finds/(\d{1,5})\.jpg")
MARK = re.compile(r"/finds/(\d{1,5})")


def http_get(hub, path, now):
    """picture.py's GET /finds (the list, as JSON) and /finds/<n>.jpg (the best picture). (status, type, body)."""
    if path == "/finds":
        return 200, "application/json", json.dumps(hub.listing(now)).encode()
    m = JPG.fullmatch(path)
    picture = hub.snapshot_path(int(m.group(1))) if m else None
    if picture is None:
        return 404, "text/plain", b"no such picture"
    return 200, "image/jpeg", picture.read_bytes()


def http_post(hub, path, raw, now):
    """picture.py's POST /finds/<n> {"state": "confirmed" | "false"}, from the cockpit (through steer.py), and
    POST /finds/settings {"min_score": 0.2-0.9, "min_frames": 1-10}, from the cockpit page's slider.
    (status, type, body, CoT events to send to every phone)."""
    if path == "/finds/settings":
        try:
            out = hub.change_settings(json.loads(raw or b"null"), now)
        except ValueError as e:
            return 400, "application/json", json.dumps({"error": str(e)}).encode(), []
        return 200, "application/json", json.dumps({"ok": True, "settings": hub.book.settings()}).encode(), out
    m = MARK.fullmatch(path)
    try:
        state = json.loads(raw or b"null").get("state")
    except (ValueError, AttributeError):
        state = None
    if not m or state not in (finds.CONFIRMED, finds.FALSE):
        return 400, "application/json", b'{"error": "say {\\"state\\": \\"confirmed\\"} or {\\"state\\": \\"false\\"}"}', []
    f, out = hub.mark(int(m.group(1)), state, "Cockpit", now)
    if f is None:
        return 404, "application/json", b'{"error": "no such find"}', []
    return 200, "application/json", json.dumps({"ok": True, "find": f.public()}).encode(), out
