"""Let a team member task the drone from iTAK or ATAK, the way Anduril's Lattice tasks a drone: drop a marker named
GOTO (or GOTO 40, for 40 m up) and the drone flies there; or send the drone a GeoChat message: "goto 57.156 -2.08 40",
"goto Kwaw", "goto me", "hold", "land", "rtl". Every task is checked against safety rules first, and the sender always
gets a GeoChat answer from the drone saying what it is doing, or why not.

This file only reads CoT and decides. picture.py (the TAK hub) hands it each event with the name on the phone's
certificate; steer.py (the cockpit) does the flying, through its /cmd and /goto endpoints.

What iTAK sends that can be a task (CoT XML on the wire):
- a dropped point marker: type b-m-p-s-m (spot map) or b-m-p-w (waypoint), its name in <contact callsign>, who
  dropped it in <link relation="p-p" uid=... parent_callsign=...>. Its hae is ground level or 9999999 (unknown), so
  the height comes from the marker's name, never from hae.
- a marker sent to the drone with "Send To": the same marker with <marti><dest callsign="..."/></marti>.
- a GeoChat message: type b-t-f, the words in <remarks>, the room in <__chat chatroom id senderCallsign>, and
  <chatgrp uid0="sender's uid" uid1="room or the person it is for">. A message straight to the drone has uid1 = the
  drone's uid; in a shared room the message must start with "drone" (or the drone's callsign) to count.
A route (b-m-r, waypoints as <link type="b-m-p-w" point="lat,lon">) is not a task yet.
- a drawn shape whose name starts with SEARCH (SEARCH 40: 40 m above take-off; 20 if no height): "search this
  area" (search_shape, search_run.py). A free shape (u-d-f) or rectangle (u-d-r) has one <link point="lat,lon,hae"/>
  per corner; a circle (u-d-c-c) has its centre in <point> and <shape><ellipse major minor angle/></shape> (major and
  minor are the radii, in metres). A search is planned (search_plan.py) but never flown straight away: it waits for
  Approve in the cockpit, and the sender is told the plan's size.
  SEARCH WOODS [h] is a woodland search: lower (12 m if no height) with lines closer together (half of each sweep
  overlaps the next), flown thermal-first; the cockpit is told with "woods": true (thermal.py finds the warm spots).
  SEARCH ALL WOODS [h] shares one between every drone (fleet_tasking.py).

Safety rules (check() and Tasker.handle()):
- only people named in certs/taskers.txt (one certificate name per line) may task the drone; no file means nobody.
  The certificate name is used, not the callsign, because anyone can type any callsign.
- a person flying from the cockpit always wins: while steer.py says "steering", every task is refused.
- goto only while the drone is armed and in the air (take off from the cockpit), never while it is landing or flying
  home, never on a low battery, only inside the map fence and within MAX_RANGE of the drone, and between MIN_HEIGHT and
  MAX_HEIGHT above take-off.
- hold, land and fly home are always allowed in the air: they only make things safer.
- one task per person every few seconds; another person's goto is not overridden for a few seconds after it; an old
  or repeated event (a phone reconnecting and sending its markers again) is ignored.
"""
import json
import math
import re
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import geo
import roles
import search_plan

HERE = Path(__file__).parent
TASKERS = HERE / "certs" / "taskers.txt"   # certificate names allowed to task the drone (certs/ is never committed)
STEER = "http://127.0.0.1:8091"
DRONE_UID = "aberdeen-sim-x500"             # the same as picture.py's (a test checks they agree)
DRONE_TYPE = "a-f-A-M-H-Q"
DRONE_CALLSIGN = "X500 (sim)"
LOCAL = "this Mac"                          # the sender's name on picture.py's plain port, which only this Mac can reach
ALL_CHAT = "All Chat Rooms"
KINDS = ("goto", "hold", "land", "home", "takeoff", "search", "help", "unknown")
WORDS = {"goto": "goto", "go": "goto", "fly": "goto", "hold": "hold", "stop": "hold", "halt": "hold", "wait": "hold",
         "loiter": "hold", "land": "land", "rtl": "home", "home": "home", "return": "home", "takeoff": "takeoff",
         "help": "help", "?": "help"}
HELP = "I understand: goto <lat> <lon> [height m] | goto <callsign> [height] | goto me | hold | land | rtl"


@dataclass
class Policy:
    min_height: float = 10.0        # metres above take-off: clear of trees and most roofs
    max_height: float = 120.0       # metres above take-off: the UK open-category limit
    max_range: float = 2000.0       # metres from where the drone is now
    edge: float = 9500.0            # metres east or north of the centre: steer.py's EDGE_WARN, inside its FENCE
    battery_min: float = 20.0       # percent: no new goto below this (land and fly home still work)
    min_interval: float = 5.0       # seconds between tasks from one person
    claim: float = 10.0             # seconds another person's goto is not overridden by a new goto
    search_height: float = 20.0     # metres above take-off for a SEARCH shape with no height in its name: the sim
                                    # camera (640 x 360) shows a person big enough to detect up to about 30 m away
    woods_height: float = 12.0      # metres above take-off for SEARCH WOODS with no height: low, for the thermal camera
    woods_overlap: float = 0.5      # SEARCH WOODS lines overlap by half (plain searches: search_plan's 0.2): under
                                    # trees a body shows through gaps, so each spot is seen from more angles
    search_minutes: float = 20.0    # a search plan longer than this is refused (search_run.MAX_MINUTES)
    max_age: float = 120.0          # seconds: an event older than this is a replay, not a task
    allow_takeoff: bool = False     # a phone may not start the motors unless this is turned on


@dataclass
class Task:
    kind: str                       # one of KINDS
    sender: str | None              # the name on the phone's certificate; None on the plain port (this Mac)
    callsign: str = "?"             # what the phone calls itself (only for messages: anyone can type any callsign)
    reply_to: str = ALL_CHAT        # the phone's uid, for the answer
    lat: float | None = None
    lon: float | None = None
    height: float | None = None     # metres above take-off; None: stay at the present height
    via: str = "chat"               # "chat", "marker" or "send-to"
    key: str = ""                   # event uid and time: the same event seen twice is one task
    said: str = ""                  # the words or marker name as written
    problem: str = ""               # for "unknown": what could not be understood
    polygon: list | None = None     # for "search": the area's corners [(lat, lon), ...]
    transit_offset_m: float = 0.0   # for "search": fly to the first waypoint this much higher (SEARCH ALL, fleet_tasking)
    woods: bool = False             # for "search": SEARCH WOODS, a low, close-lined, thermal-first woodland search


@dataclass
class Outcome:
    task: Task
    ok: bool
    reason: str                     # the answer, in words, as the sender reads it
    reply: str                      # that answer as a GeoChat CoT event from the drone
    height: float | None = None     # the height a goto will fly at

    def log_line(self):
        who = self.task.sender or LOCAL
        return f"  task from {who} ({self.task.callsign}, {self.task.via}): {self.task.said!r} -> {'OK' if self.ok else 'refused'}: {self.reason}"


def stamp(t):
    """A time as CoT writes it: UTC, ISO 8601, milliseconds, a Z on the end."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_time(text):
    try:
        text = text.rstrip("Z")
        return datetime.strptime(text[:26], "%Y-%m-%dT%H:%M:%S.%f" if "." in text else "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, AttributeError):
        return None


def load_taskers(path=TASKERS):
    """The certificate names allowed to task the drone: one per line, # for notes. No file: nobody."""
    # roles.py (the role chain): when certs/roles.txt exists, its "requester"s are the tasking list instead
    if path == TASKERS and (named := roles.requesters()) is not None:
        return named
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return set()
    return {line.split("#")[0].strip() for line in lines if line.split("#")[0].strip()}


def _height(text):
    """A height written as "40", "40m", "40 m" or "at 40 m" at the end of text: (height or None, text without it)."""
    m = re.search(r"(?:\bat\s+)?(-?\d+(?:\.\d+)?)\s*m?\s*$", text)
    if not m:
        return None, text
    return float(m.group(1)), text[:m.start()].strip()


def _point(text):
    """Latitude and longitude written as "57.156 -2.08" or "57.156, -2.08" at the start of text: (lat, lon, rest)."""
    m = re.match(r"\s*(-?\d{1,2}\.\d+)\s*[, ]\s*(-?\d{1,3}\.\d+)\s*(.*)$", text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon, m.group(3)


def words_to_task(text, base, known=None):
    """A chat message's words (already addressed to the drone) as a Task, using base for who sent it."""
    words = text.strip().lower().replace("go to", "goto").replace("take off", "takeoff").replace("come home", "home")
    first, _, rest = words.partition(" ")
    kind = WORDS.get(first.strip(",.!:"))
    if kind is None:
        return Task(**{**base, "kind": "unknown", "problem": f"I don't understand {text.strip()[:40]!r}."})
    rest = rest.strip()
    if kind == "goto" and rest in ("home", "back"):     # "go home", "fly home"
        kind = "home"
    if kind != "goto":
        return Task(**{**base, "kind": kind})
    point = _point(rest)
    if point:
        lat, lon, after = point
        height, after = _height(after)
        if after:
            return Task(**{**base, "kind": "unknown", "problem": f"I don't understand {after[:30]!r} after the position."})
        return Task(**{**base, "kind": "goto", "lat": lat, "lon": lon, "height": height})
    height, name = _height(rest)
    if not name:
        return Task(**{**base, "kind": "unknown", "problem": "goto where? Say goto <lat> <lon>, goto <callsign> or goto me."})
    known = {k.lower(): v for k, v in (known or {}).items()}
    where = known.get(base["reply_to"].lower()) if name == "me" else known.get(name)
    if where is None:
        return Task(**{**base, "kind": "unknown", "problem": f"I can't see {'you' if name == 'me' else repr(name)} on the map."})
    return Task(**{**base, "kind": "goto", "lat": where[0], "lon": where[1], "height": height})


def parse_task(xml_text, sender, now=None, known=None, policy=None, drone_uid=DRONE_UID, drone_callsign=DRONE_CALLSIGN, aliases=("drone",)):
    """One CoT event from a phone as a Task, or None when it is not meant for the drone (most traffic: positions,
    ordinary markers, chat between people) or is too old to act on.
    sender: the name on the phone's certificate (picture.phone_name), None on the plain port.
    known: {callsign or uid: (lat, lon)} of things on the map, for "goto Kwaw" and "goto me".
    aliases: other names a shared-room message may start with to mean this drone ("drone", or "drone2" for X500-2)."""
    policy = policy or Policy()
    now = time.time() if now is None else now
    if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        return None
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    kind, detail = ev.get("type", ""), ev.find("detail")
    if ev.tag != "event" or detail is None or not (kind == "b-t-f" or kind.startswith(("b-m-p-", "u-d-"))):
        return None
    sent = parse_time(ev.get("time"))
    if sent is None or now - sent > policy.max_age or sent - now > 60:      # a replay, or a clock far out
        return None
    key = f"{ev.get('uid', '')}@{ev.get('time')}"
    if kind.startswith("u-d-"):                      # a drawn shape: a search, if it is named SEARCH
        return search_task(ev, detail, sender, key, policy, drone_uid)
    link = next((x for x in detail.findall("link") if x.get("relation", "p-p") == "p-p"), None)
    if kind == "b-t-f":
        chat, remarks = detail.find("__chat"), detail.find("remarks")
        grp = chat.find("chatgrp") if chat is not None else None
        if chat is None or remarks is None or not (remarks.text or "").strip():
            return None
        from_uid = (grp.get("uid0") if grp is not None else None) or (link.get("uid") if link is not None else None) or ALL_CHAT
        if from_uid == drone_uid:                    # the drone's own answers, passed back by the hub
            return None
        to = {grp.get("uid1") if grp is not None else None, chat.get("id"), remarks.get("to")}
        text = remarks.text.strip()
        direct = drone_uid in to or drone_callsign in to
        if not direct:                               # a shared room: only messages that start with the drone's name
            names = "|".join(re.escape(n) for n in sorted({*aliases, drone_callsign.split()[0]}, key=len, reverse=True))   # "drone 2" before "drone"
            m = re.match(rf"\s*@?(?:{names})\b[\s,:]*(.*)$", text, re.I | re.S)
            if not m:
                return None
            text = m.group(1)
        base = dict(sender=sender, callsign=chat.get("senderCallsign") or "?", reply_to=from_uid, via="chat", key=key, said=text[:80])
        return words_to_task(text, base, known)
    # a point marker: GOTO / GOTO 40 / RTL / HOME by name, or any marker sent to the drone with "Send To"
    point, contact = ev.find("point"), detail.find("contact")
    name = (contact.get("callsign") if contact is not None else "") or ""
    dests = {d.get("callsign") for d in detail.findall("marti/dest")} | {d.get("uid") for d in detail.findall("marti/dest")}
    base = dict(sender=sender, callsign=(link.get("parent_callsign") if link is not None else None) or "?",
                reply_to=(link.get("uid") if link is not None else None) or ALL_CHAT, key=key, said=name[:80])
    if (link is not None and link.get("uid") == drone_uid) or point is None:
        return None
    m = re.fullmatch(r"\s*go\s*to(?:\s+(?:at\s+)?(-?\d+(?:\.\d+)?)\s*m?)?\s*", name, re.I)
    sent_to = drone_callsign in dests or drone_uid in dests
    if name.strip().lower() in ("rtl", "home"):
        return Task(**base, kind="home", via="marker")
    if not m and not sent_to:
        return None
    try:
        lat, lon = float(point.get("lat")), float(point.get("lon"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    height = float(m.group(1)) if m and m.group(1) else None
    return Task(**base, kind="goto", lat=lat, lon=lon, height=height, via="marker" if m else "send-to")


def goal_height(task, tel, policy=None):
    """The height above take-off a goto will fly at: the one asked for, or the present one kept within the limits."""
    policy = policy or Policy()
    if task.height is not None:
        return task.height
    return min(max((tel or {}).get("height") or 0.0, policy.min_height), policy.max_height)


def compass(east, north):
    return ("north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west")[round(math.degrees(math.atan2(east, north)) % 360 / 45) % 8]


def far(metres):
    return f"{metres / 1000:.1f} km" if metres >= 1000 else f"{metres:.0f} m"


def check(task, tel, steering, allowed, centre, policy=None):
    """Whether the drone may do the task now: (True, what it will do) or (False, why not). Pure: no clock, no state.
    tel: steer.py's /status "tel" (None when there is no link); steering: steer.py's "steering";
    allowed: the certificate names that may task; centre: geo.Flat of the place being flown."""
    policy = policy or Policy()
    who = task.sender or LOCAL
    if who not in allowed:
        return False, f"Refused: {who} is not on the drone's tasking list."
    if task.kind == "help":
        return False, HELP
    if task.kind == "unknown":
        return False, f"{task.problem} {HELP}"
    if not tel:
        return False, "Refused: there is no link to the drone."
    if steering:
        return False, "Refused: a pilot is flying the drone from the cockpit."
    flying = bool(tel.get("armed")) and bool(tel.get("in_air"))
    if task.kind == "takeoff":
        if not policy.allow_takeoff:
            return False, "Refused: take-off is only from the cockpit."
        if tel.get("armed"):
            return False, "Refused: the motors are already running."
        return True, "Taking off."
    if not flying:
        return False, "Refused: the drone is on the ground. Take off from the cockpit first."
    if task.kind == "hold":
        return True, "Holding where I am."
    if task.kind == "land":
        return True, "Landing where I am."
    if task.kind == "home":
        return True, "Flying home to land."
    # goto
    mode = (tel.get("mode") or "").upper()
    if mode in ("LAND", "RETURN", "TAKE OFF") or "LAND" in mode:
        return False, f"Refused: the drone is busy ({mode.lower()}). Cancel that from the cockpit first."
    battery = tel.get("battery")
    if battery is not None and battery < policy.battery_min:
        return False, f"Refused: battery {battery}%. Below {policy.battery_min:.0f}% the drone only holds, lands or flies home."
    if task.kind == "search":
        return search_check(task, tel, centre, policy)
    if task.lat is None or task.lon is None:
        return False, "Refused: no position given."
    east, north = centre.metres(task.lat, task.lon)
    if max(abs(east), abs(north)) > policy.edge:
        return False, f"Refused: that point is outside the map fence ({policy.edge / 1000:.1f} km from the centre)."
    de, dn = east - tel.get("east", 0.0), north - tel.get("north", 0.0)
    distance = math.hypot(de, dn)
    if distance > policy.max_range:
        return False, f"Refused: that point is {far(distance)} away; the most is {far(policy.max_range)}."
    height = goal_height(task, tel, policy)
    if not math.isfinite(height) or height < policy.min_height:
        return False, f"Refused: {height:.0f} m is too low; the least is {policy.min_height:.0f} m above take-off."
    if height > policy.max_height:
        return False, f"Refused: {height:.0f} m is too high; the most is {policy.max_height:.0f} m above take-off."
    return True, f"Going to {task.lat:.5f}, {task.lon:.5f} at {height:.0f} m: {far(distance)} {compass(de, dn)}."


# ---- "search this area": a shape drawn in iTAK and named SEARCH (search_run.py flies it once the cockpit approves)
SHAPES = {"u-d-f": "free shape", "u-d-r": "rectangle", "u-d-c-c": "circle"}
CIRCLE_SIDES = 24
MOST_CORNERS = 64          # search_run.MAX_CORNERS: a shape with more is thinned, which keeps steer.py's request small


def _corner(text):
    """A link's point="lat,lon[,hae]" (iTAK sometimes puts a space after the comma) as (lat, lon), or None."""
    try:
        lat, lon = (float(v) for v in (text or "").split(",")[:2])
    except ValueError:
        return None
    ok = math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat, lon) != (0, 0)
    return (lat, lon) if ok else None


def search_shape(ev, kind):
    """The corners [(lat, lon)] of a drawn shape, or a str saying why it cannot be searched."""
    detail = ev.find("detail")
    if kind in ("u-d-f", "u-d-r"):
        corners = [c for c in (_corner(x.get("point")) for x in detail.findall("link") if x.get("point")) if c]
        if len(corners) > 1 and corners[0] == corners[-1]:       # a closed outline repeats its first corner
            corners.pop()
    elif kind == "u-d-c-c":
        point, ellipse = ev.find("point"), detail.find("shape/ellipse")
        try:
            lat, lon = float(point.get("lat")), float(point.get("lon"))
            major, minor = float(ellipse.get("major")), float(ellipse.get("minor"))
            angle = math.radians(float(ellipse.get("angle") or 0))
        except (AttributeError, TypeError, ValueError):
            return "I can't read that circle."
        if not (math.isfinite(major) and math.isfinite(minor) and major > 0 and minor > 0 and _corner(f"{lat},{lon}")):
            return "I can't read that circle."
        flat, corners = geo.Flat(lat, lon), []
        for k in range(CIRCLE_SIDES):                 # the major axis points `angle` clockwise from north
            t = 2 * math.pi * k / CIRCLE_SIDES
            a, b = major * math.cos(t), minor * math.sin(t)
            corners.append(flat.latlon(a * math.sin(angle) + b * math.cos(angle), a * math.cos(angle) - b * math.sin(angle)))
    else:
        return f"I can't search a {kind} drawing: draw a free shape, a rectangle or a circle."
    if len(set(corners)) < 3:
        return "A search area needs at least three corners."
    if len(corners) > MOST_CORNERS:                   # keep every k-th corner: plenty for a search area
        corners = corners[::math.ceil(len(corners) / MOST_CORNERS)]
    return [(round(a, 7), round(b, 7)) for a, b in corners]


def search_task(ev, detail, sender, key, policy, drone_uid=DRONE_UID):
    """A drawn shape as a "search" Task when its name starts with SEARCH (an "unknown" one when it cannot be searched,
    so the sender hears why), else None: most drawings are only drawings."""
    contact = detail.find("contact")
    name = ((contact.get("callsign") if contact is not None else "") or "").strip()
    m = re.match(r"search\b(.*)$", name, re.I | re.S)
    if not m or ev.get("uid", "").startswith(drone_uid):        # the drone's own shapes, passed back by a phone
        return None
    rest = m.group(1).strip()
    woods = re.search(r"\bwoods?\b", rest, re.I)      # SEARCH WOODS [h]: a woodland search
    if woods:
        rest = (rest[:woods.start()] + rest[woods.end():]).strip()
    height, _ = _height(rest)
    # who drew it: an explicit p-p link to the phone (not a corner), or ATAK's <creator>
    owner = next((x for x in detail.findall("link") if x.get("relation") == "p-p" and not x.get("point")), None)
    creator = detail.find("creator")
    reply_to = (owner.get("uid") if owner is not None else None) or (creator.get("uid") if creator is not None else None) or ALL_CHAT
    callsign = (owner.get("parent_callsign") if owner is not None else None) or (creator.get("callsign") if creator is not None else None) or "?"
    base = dict(sender=sender, callsign=callsign, reply_to=reply_to, via="shape", key=key, said=name[:40])
    kind = ev.get("type", "")
    corners = search_shape(ev, kind)
    if isinstance(corners, str):
        return Task(**base, kind="unknown", problem=corners)
    if re.match(r"woods?\s+all\b", m.group(1).strip(), re.I):    # fleet_tasking shares only names that start SEARCH ALL
        return Task(**base, kind="unknown", problem="To share a woods search between every drone, name it SEARCH ALL WOODS.")
    if woods:
        return Task(**base, kind="search", polygon=corners, woods=True, height=policy.woods_height if height is None else height)
    return Task(**base, kind="search", polygon=corners, height=policy.search_height if height is None else height)


def search_check(task, tel, centre, policy):
    """The search area's own limits (check() has done who, the pilot, in the air, busy and battery): every corner
    inside the map fence and within reach of the drone, and a height within the limits. Every waypoint is checked
    again by steer.py as the drone flies."""
    if not task.polygon:
        return False, "Refused: no search area."
    far_corner = 0.0
    for lat, lon in task.polygon:
        east, north = centre.metres(lat, lon)
        if max(abs(east), abs(north)) > policy.edge:
            return False, f"Refused: part of that area is outside the map fence ({policy.edge / 1000:.1f} km from the centre)."
        far_corner = max(far_corner, math.hypot(east - tel.get("east", 0.0), north - tel.get("north", 0.0)))
    if far_corner > policy.max_range:
        return False, f"Refused: that area reaches {far(far_corner)} away; the most is {far(policy.max_range)}."
    if not (math.isfinite(task.height) and policy.min_height <= task.height <= policy.max_height):
        return False, f"Refused: search heights are {policy.min_height:.0f} to {policy.max_height:.0f} m above take-off."
    return True, "Search accepted."


def search_summary(task, policy):
    """Plans the search (search_plan.plan) to tell the sender its size: (ok, words)."""
    try:      # a woods search plans its closer lines (other searches keep the planner's own overlap)
        plan = search_plan.plan(task.polygon, task.height, **({"overlap": policy.woods_overlap} if task.woods else {}))
    except Exception as e:                        # a sliver or a line the planner cannot use
        return False, f"Refused: I can't plan a search over that shape ({type(e).__name__})."
    minutes = plan.get("est_minutes", 0.0)
    if not plan.get("waypoints"):
        return False, "Refused: that area is too small to search."
    if minutes > policy.search_minutes:
        return False, f"Refused: searching that area would take about {minutes:.0f} min; the most is {policy.search_minutes:.0f}."
    return True, (f"{'Woods search (thermal first)' if task.woods else 'Search'} '{task.said}' planned: {len(plan.get('lines') or [])} passes, {far(plan.get('length_m', 0.0))}, "
                  f"about {max(minutes, 1):.0f} min at {task.height:.0f} m. Waiting for approval in the cockpit.")


def chat_reply(to_uid, text, now, to_callsign=None, at=None, msg_id=None, drone_uid=DRONE_UID, drone_callsign=DRONE_CALLSIGN):
    """A GeoChat message from the drone to one phone (its uid) or to ALL_CHAT, as CoT XML. at: (lat, lon) of the drone."""
    msg_id = msg_id or uuid.uuid4().hex[:8]
    room = to_callsign if to_uid != ALL_CHAT and to_callsign else to_uid
    lat, lon = at if at else (0.0, 0.0)
    dest = "" if to_uid == ALL_CHAT or not to_callsign else f"<marti><dest callsign={quoteattr(to_callsign)}/></marti>"
    return (f'<event version="2.0" uid={quoteattr(f"GeoChat.{drone_uid}.{to_uid}.{msg_id}")} type="b-t-f" how="h-g-i-g-o" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + 86400)}">'
            f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail><__chat parent="RootContactGroup" groupOwner="false" messageId={quoteattr(msg_id)} chatroom={quoteattr(room)} '
            f'id={quoteattr(to_uid)} senderCallsign={quoteattr(drone_callsign)}>'
            f'<chatgrp uid0={quoteattr(drone_uid)} uid1={quoteattr(to_uid)} id={quoteattr(to_uid)}/></__chat>'
            f'<link uid={quoteattr(drone_uid)} type="{DRONE_TYPE}" relation="p-p"/>'
            f'<remarks source={quoteattr(f"BAO.F.ATAK.{drone_uid}")} to={quoteattr(to_uid)} time="{stamp(now)}">{escape(text[:500])}</remarks>'
            f'{dest}</detail></event>')


class Tasker:
    """parse_task + check with the remembered parts: who tasked last, how often, which events were already seen."""

    def __init__(self, allowed=None, centre=None, policy=None, drone_uid=DRONE_UID, drone_callsign=DRONE_CALLSIGN, aliases=("drone",)):
        self.allowed = allowed               # None: read certs/taskers.txt on every task, so edits apply at once
        self.centre = centre
        self.policy = policy or Policy()
        self.drone_uid, self.drone_callsign = drone_uid, drone_callsign
        self.aliases = aliases               # other names a shared-room message may use for this drone (fleet_tasking.py)
        self.last = {}                       # sender -> time of their last task
        self.seen = {}                       # event key -> time first seen
        self.claimed = (None, 0.0)           # (sender, time) of the last accepted goto

    def handle(self, xml_text, sender, tel, steering, now=None, known=None):
        """An Outcome (with the reply to send back) when the event is a task for the drone, else None."""
        now = time.time() if now is None else now
        task = parse_task(xml_text, sender, now, known, self.policy, self.drone_uid, self.drone_callsign, self.aliases)
        if task is None:
            return None
        self.seen = {k: t for k, t in self.seen.items() if now - t < self.policy.max_age * 2}
        if task.key in self.seen:
            return None
        self.seen[task.key] = now
        who = task.sender or LOCAL
        allowed = load_taskers() if self.allowed is None else self.allowed
        centre = self.centre or geo.centre_of(geo.current_place())
        if now - self.last.get(who, -1e9) < self.policy.min_interval:
            ok, reason = False, f"Too fast: one task every {self.policy.min_interval:.0f} s."
        else:
            self.last[who] = now
            ok, reason = check(task, tel, steering, allowed, centre, self.policy)
            by, at = self.claimed
            if ok and task.kind in ("goto", "takeoff") and by not in (None, who) and now - at < self.policy.claim:
                ok, reason = False, f"Refused: {by} tasked the drone {now - at:.0f} s ago. Try again in a few seconds."
            if ok and task.kind == "search":          # planned now, so the sender hears its size; flown only once approved
                ok, reason = search_summary(task, self.policy)
        if ok and task.kind in ("goto", "takeoff"):
            self.claimed = (who, now)
        at = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else None
        reply = chat_reply(task.reply_to, reason, now, task.callsign if task.callsign != "?" else None, at,
                           drone_uid=self.drone_uid, drone_callsign=self.drone_callsign)
        return Outcome(task, ok, reason, reply, goal_height(task, tel, self.policy) if task.kind == "goto" else None)


def execute(task, height=None, base=STEER, opener=urllib.request.urlopen):
    """Asks steer.py to do an accepted task: POST /cmd for hold, land, home and takeoff; POST /goto (to be added to
    steer.py) for goto. Blocks for up to 3 seconds. Returns (ok, what steer.py said)."""
    if task.kind == "goto":
        path, body = "/goto", {"lat": task.lat, "lon": task.lon, "alt": height if height is not None else task.height, "by": task.sender or LOCAL}
    elif task.kind in ("hold", "land", "home", "takeoff"):
        path, body = "/cmd", {"name": task.kind}
    elif task.kind == "search":           # waits in the cockpit for Approve (search_run.py); never flown from here
        path, body = "/search/request", {"polygon": task.polygon, "height": height if height is not None else task.height,
                                         "by": task.sender or LOCAL, "name": task.said, "reply_to": task.reply_to,
                                         "callsign": task.callsign, "transit_offset_m": task.transit_offset_m}
        if task.woods:                    # search_run plans closer lines and looks thermal-first (only sent when true)
            body["woods"] = True
    else:
        return False, f"nothing to do for {task.kind}"
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        with opener(req, timeout=3) as r:
            said = r.read().decode("utf-8", "replace")[:500]
            if task.kind == "search":         # /search/request answers {"error": why} when it will not take it
                try:
                    error = json.loads(said).get("error")
                except (ValueError, AttributeError):
                    error = None
                if error:
                    return False, error
            return True, said[:200] or "sent"
    except OSError as e:                  # urllib's HTTPError (a refusal, e.g. 409) and URLError are both OSErrors
        return False, f"steer.py did not take it: {getattr(e, 'code', '') or e}"
