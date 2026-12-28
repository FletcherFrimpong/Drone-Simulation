"""The team picture: one live list of everything on the map (our drone, the team's phones, their markers),
shared with iTAK, ATAK and WinTAK in TAK's own language, Cursor-on-Target (CoT).

    .venv/bin/python picture.py           # this Mac only (plain TCP on 127.0.0.1:8088): for trying it out
    .venv/bin/python picture.py --lan     # also lets phones on the same Wi-Fi join, encrypted, on port 8089

Phones join with a connection file from tak_certs.py (`.venv/bin/python tak_certs.py <name>`): AirDrop it to the
iPhone, then in iTAK: Settings > Network > Servers > + > Upload Server Package. picture.log says when a phone joins,
or why its encrypted handshake failed. Each phone proves who it is with its own certificate, signed by the team's own
certificate authority in certs/; a name listed in certs/revoked.txt (one per line) is turned away.

How it works:
- Every second it reads the drone from steer.py (http://127.0.0.1:8091/status) and sends it to every connected
  TAK app as a CoT event: position, height, heading and speed, under a fixed ID so phones show one drone, not a trail.
- It is a small TAK hub: each phone that connects sends its own position (and any markers its user drops), and the
  hub passes those on to every other phone, so the team see each other and the drone on one map.
- A TAK app that hears nothing for about 15 s sends a ping, and hangs up after 25 s of silence; the hub answers each
  ping with a pong, so phones stay connected even while the drone is not flying.
- Everything it knows is listed at http://127.0.0.1:8092/entities for the cockpit page (this Mac only).

Each thing on the map is an "entity" with an expiry time ("stale"): one that stops reporting disappears when it goes
stale instead of hanging on the map. Nothing here moves the drone: it only reads steer.py.

The plain port never leaves this Mac. For a team on mobile data, the same encrypted port needs to be reachable from
the internet, or a TAK server on a small cloud machine (a later step).
"""
import argparse
import asyncio
import json
import os
import signal
import socket
import ssl
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from xml.sax.saxutils import quoteattr

import team

import audit
import finds
import tak_finds
import tak_enroll
import map_objects
import tak_join     # Scan to watch: one-time iTAK links (8097), made from the cockpit
import tak_packages
import drones
import export
import fleet
import fleet_tasking
import separation
import relief
import tak_search
import tak_shapes
import tak_tasking
from geo import centre_of

HERE = Path(__file__).parent
PLACE_FILE = HERE / "place.txt"        # the place being flown, which the cockpit's place picker changes
STEER = "http://127.0.0.1:8091/status"
DRONE_UID = "aberdeen-sim-x500"          # fixed, so every phone keeps one icon for the drone
DRONE_TYPE = "a-f-A-M-H-Q"               # CoT type: friendly, air, rotary-wing, unmanned (a quadcopter)
DRONE_STALE = 10                          # seconds: if the drone stops reporting, phones grey it out this soon after
MAX_EVENT = 64 * 1024                     # bytes: a CoT event bigger than this is not a position report; drop the client
HTTP_HOSTS = {"127.0.0.1:8092", "localhost:8092"}
COCKPIT_UID = "r101-cockpit"                # who the cockpit's chat lines come from, on every phone
COCKPIT_CALLSIGN = "Cockpit"
CERTS = HERE / "certs"


def current_place():
    name = PLACE_FILE.read_text().strip() if PLACE_FILE.exists() else ""
    return name if name and (HERE / "places" / f"{name}.json").exists() else "aberdeen"


def geoid_height(place="aberdeen"):
    """How far the geoid (mean sea level) sits above the WGS84 ellipsoid at the place, in metres. TAK wants
    heights above the ellipsoid; the autopilot gives them above sea level. 50.3 m at Aberdeen beach (EGM96 and
    EGM2008 agree within 0.1 m, and it changes by under 0.3 m across the 10 km the drone can reach)."""
    return float(json.loads((HERE / "places" / f"{place}.json").read_text()).get("geoid_height", 0.0))


def stamp(t):
    """A time as CoT writes it: UTC, ISO 8601, milliseconds, a Z on the end."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def drone_event(tel, now, geoid, callsign="X500 (sim)", extra="", uid=DRONE_UID):
    """The drone as one CoT event (XML), from steer.py's telemetry. None when the reading has no position.
    extra: more detail to put inside it, such as tak_shapes.sensor_detail (the camera's view cone).
    uid: which drone (fleet.py's uid; drone 0's by default)."""
    if not tel or tel.get("lat") is None or tel.get("amsl") is None:
        return None
    hae = tel["amsl"] + geoid
    course = tel.get("heading", 0.0) % 360
    remarks = f"{tel.get('mode', '?')} · {'flying' if tel.get('in_air') else 'on the ground'} · {max(tel.get('height', 0), 0):.0f} m above take-off"
    if tel.get("battery") is not None:
        remarks += f" · battery {tel['battery']}%"
    return (f'<event version="2.0" uid={quoteattr(uid)} type="{DRONE_TYPE}" how="m-g" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + DRONE_STALE)}">'
            f'<point lat="{tel["lat"]:.7f}" lon="{tel["lon"]:.7f}" hae="{hae:.1f}" ce="5.0" le="5.0"/>'
            f'<detail><contact callsign={quoteattr(callsign)} endpoint="*:-1:stcp"/>'     # listed as a contact: phones can message it
            f'<__group name="Cyan" role="Team Member"/>'
            f'<track course="{course:.1f}" speed="{tel.get("speed", 0.0):.2f}"/>{extra}'
            f'<remarks>{remarks.replace("&", "and").replace("<", "").replace(">", "")}</remarks></detail></event>')


VIDEO_PORT = 8554          # mediamtx, with video.py publishing the drone's camera as /drone (start_all.sh starts both)


def lan_address():
    """This Mac's address on the Wi-Fi, as phones reach it (no packet is sent: it only asks which way out is used)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))           # a documentation address: never answered, never routed far
            return s.getsockname()[0]
        except OSError:
            return None


def video_running():
    """True if the drone's stream server is answering on this Mac."""
    try:
        with socket.create_connection(("127.0.0.1", VIDEO_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def video_detail(address, uid=DRONE_UID, alias="X500 camera"):
    """The drone's live video, as TAK apps find it on a marker (ATAK's <__video> with its ConnectionEntry): tapping
    the drone offers its feed. address: this Mac on the Wi-Fi."""
    url = f"rtsp://{address}:{VIDEO_PORT}/drone"
    return (f'<__video uid="{uid}.video" url={quoteattr(url)}>'
            f'<ConnectionEntry networkTimeout="12000" uid="{uid}.video" path="/drone" protocol="rtsp" bufferTime="-1" '
            f'address={quoteattr(address)} port="{VIDEO_PORT}" roverPort="-1" rtspReliable="1" ignoreEmbeddedKLV="false" '
            f'alias={quoteattr(alias)}/></__video>')


def is_ping(xml_text):
    """True for a TAK app's keep-alive ping (type t-x-c-t). TAK servers answer each one with a pong."""
    return 'type="t-x-c-t"' in xml_text or "type='t-x-c-t'" in xml_text


def pong(now):
    """The answer to a ping, as TAK Server and FreeTAKServer send it, so the app knows the link is alive."""
    return (f'<event version="2.0" uid="takPong" type="t-x-c-t-r" how="h-g-i-g-o" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + 20)}">'
            f'<point lat="0.0" lon="0.0" hae="0.0" ce="9999999.0" le="9999999.0"/><detail/></event>')


def parse_time(text):
    """CoT's UTC time stamp as seconds since 1970; None if it cannot be read."""
    try:
        return datetime.strptime(text.rstrip("Z")[:26], "%Y-%m-%dT%H:%M:%S.%f" if "." in text else "%Y-%m-%dT%H:%M:%S") \
            .replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, AttributeError):
        return None


def entity_from(xml_text, now):
    """One CoT event from a phone, as an entity (a dict), or None if it is not something to put on the map
    (a keep-alive ping, a server message, or anything without a position)."""
    if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:     # CoT never needs these; refuse rather than expand them
        return None
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    point = ev.find("point")
    kind = ev.get("type", "")
    if ev.tag != "event" or point is None or kind.startswith(("t-", "b-t-")):   # pings, protocol messages, chat
        return None
    try:
        lat, lon, hae = float(point.get("lat")), float(point.get("lon")), float(point.get("hae", "9999999"))
    except (TypeError, ValueError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    detail = ev.find("detail")
    contact = detail.find("contact") if detail is not None else None
    track = detail.find("track") if detail is not None else None
    group = detail.find("__group") if detail is not None else None
    stale = parse_time(ev.get("stale"))
    return {"uid": ev.get("uid", ""), "type": kind,
            "callsign": (contact.get("callsign") if contact is not None else None) or ev.get("uid", "?"),
            "lat": lat, "lon": lon, "hae": None if hae >= 9999999 else hae,
            "course": float(track.get("course", 0)) if track is not None else None,
            "speed": float(track.get("speed", 0)) if track is not None else None,
            "team": group.get("name") if group is not None else None,
            "person": kind.startswith("a-") and "-G-U-C" in kind,    # a phone's own position ("ground unit, combat")
            "seen": now, "stale": stale if stale and stale > now else now + 60}


def delete_target(xml_text):
    """The uid a phone's delete (t-x-d-d) takes off the map, or None if it is not a delete."""
    if 'type="t-x-d-d"' not in xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        return None
    try:
        link = ET.fromstring(xml_text).find("detail/link")
    except ET.ParseError:
        return None
    return link.get("uid") if link is not None and link.get("uid") else None


def is_file_share(xml_text):
    """A phone offering a file or package to others (b-f-t-r), or saying it got one (b-f-t-a acknowledgement): passed on,
    never kept as a map point, as they carry no real position."""
    return 'type="b-f-t-' in xml_text


def destinations(xml_text):
    """Who a message is addressed to: [(uid or None, callsign or None)] from <marti><dest .../></marti>; [] for everyone."""
    if "<marti" not in xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        return []
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    return [(d.get("uid"), d.get("callsign")) for d in ev.iter("dest") if d.get("uid") or d.get("callsign")]


def own_position(xml_text):
    """(uid, callsign) if this is a phone's own position report (a-*-G-U-C...), else None."""
    if 'type="a-' not in xml_text or "-G-U-C" not in xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        return None
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    contact = ev.find("detail/contact")
    return ev.get("uid"), contact.get("callsign") if contact is not None else None


EMERGENCIES = {"b-a-o-tbl": "911 ALERT", "b-a-o-pan": "RING THE BELL", "b-a-o-opn": "TROOPS IN CONTACT",
               "b-a-o-c": "EMERGENCY", "b-a-o-can": "CANCELLED"}


def emergency(xml_text):
    """A phone's emergency beacon (iTAK's Team Emergency Beacons): {"kind", "who", "lat", "lon", "cancel"}, or None."""
    if 'type="b-a-o-' not in xml_text or "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        return None
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    kind = ev.get("type", "")
    if kind not in EMERGENCIES:
        return None
    point, em, link = ev.find("point"), ev.find("detail/emergency"), ev.find("detail/link")
    contact = ev.find("detail/contact")
    who = ((em.text or "").strip() if em is not None else "") or (contact.get("callsign") if contact is not None else "") or "?"
    try:
        lat, lon = float(point.get("lat")), float(point.get("lon"))
    except (AttributeError, TypeError, ValueError):
        lat = lon = None
    cancel = kind == "b-a-o-can" or (em is not None and em.get("cancel") == "true")
    return {"kind": EMERGENCIES[kind] if not cancel else "CANCELLED", "who": who[:40], "lat": lat, "lon": lon,
            "cancel": cancel, "phone": link.get("uid") if link is not None else ev.get("uid")}


def split_events(buffer):
    """Cut complete <event>...</event> pieces off the front of a TCP stream. Returns (events, the rest)."""
    events = []
    while True:
        end = buffer.find(b"</event>")
        if end < 0:
            return events, buffer
        end += len(b"</event>")
        start = buffer.find(b"<event", 0, end)
        if start >= 0:
            events.append(buffer[start:end].decode("utf-8", "replace"))
        buffer = buffer[end:]


class Picture:
    """The live list of entities and the TAK apps connected to it."""

    def __init__(self, geoid, place=None):
        self.geoid = geoid
        self.place, self.follow_place = place, place is not None
        self.entities = {}            # uid -> entity
        self.raw = {}                 # uid -> the phone's last event for it, as sent: a phone that joins late gets it too
        self.clients = set()          # asyncio StreamWriters of connected TAK apps
        self.who = {}                 # StreamWriter -> (uid, callsign) of the phone on it, from its own position report
        self.alerts = {}              # phone uid -> its emergency beacon, while it is on (shown in the cockpit)
        self.mine = {}                # uid -> (xml, by, time): markers, shapes and routes made in the command view
        self.drone_xml = None
        self.book = team.TeamBook()    # the team's people (callsign, team, role, battery) and GeoChat, for the cockpit
        self.loop = None               # the event loop, so the HTTP thread can send the cockpit's chat lines
        self.tel = None                # the drone's latest reading, to place the cockpit's chat lines and check tasks
        self.steering = False          # whether a pilot is steering in the cockpit (a task from a phone then waits)
        self.tasker = None             # a tak_tasking.Tasker when started with --tasking
        self.trail = tak_shapes.Trail()     # where the drone has flown in the last 5 minutes
        self.shapes = {}                    # uid -> (xml, when sent): the drone's trail, home, fence and route
        self.home_at = None
        self.video, self.video_checked = None, 0.0     # the drone's <__video> detail while its stream is up
        self.finds = tak_finds.FindsHub(team_book=self.book)   # possible people the camera spotted (watch_finds)
        audit.watch_marks(self.finds)       # audit.py: each find confirmed or called false (by chat or the cockpit)
        self.packages = tak_packages.Packages()    # each find with its picture, for review in iTAK (tak_packages.py)
        self.share_host = None              # this Mac's Wi-Fi address while the phones' download port (8443) is up
        self.fleet = {d["n"]: drones.Feed(d) for d in drones.enabled()[1:]}    # the other drones (drone 0 is the fields above)
        self.search = tak_search.Feed(self.shapes)      # a search's plan, covered area and news (kept in self.shapes too)
        self.fleet_search = {n: tak_search.Feed(self.shapes, f.uid, f.callsign) for n, f in self.fleet.items()}   # drones 1+
        self.tracks = export.Tracks()       # every drone's whole flown track, for GET /export.kml and .gpx (export.py)
        self.command_alert = None           # the command view's "Alert all" while it is on: {xml, kind, text, by, time}

    def keep(self, entity):
        uid = entity["uid"] if entity else None
        ours = (DRONE_UID, *drones.uids())     # nobody else may speak for our drones, or draw their finds and searches
        if uid and not any(uid == o or uid.startswith(o + ".") for o in ours):
            self.entities[entity["uid"]] = entity
            return True
        return False

    def ours(self, uid):
        """A uid only this hub may speak for: a drone, or one of its finds, searches or shapes."""
        return any(uid == o or uid.startswith(o + ".") for o in (DRONE_UID, *drones.uids()))

    def tidy(self, now):
        for uid in [u for u, e in self.entities.items() if e["stale"] < now]:
            del self.entities[uid]
            self.raw.pop(uid, None)

    def listing(self, now):
        self.tidy(now)
        return sorted(self.entities.values(), key=lambda e: (not e["person"], e["callsign"]))

    async def send(self, text, but=None, to=None):
        """To every phone (but the sender), or only to those named in to: [(uid, callsign)] (a direct message). A phone
        that has not said who it is yet (no position report) still gets it: better than losing a message for it."""
        data = text.encode()
        for w in list(self.clients):
            if w is but:
                continue
            if to and self.who.get(w) and not any((u and u == self.who[w][0]) or (c and c == self.who[w][1]) for u, c in to):
                continue
            try:
                w.write(data)
                await asyncio.wait_for(w.drain(), 2)
            except (OSError, asyncio.TimeoutError, ConnectionError):
                self.clients.discard(w)
                w.close()

    async def client(self, reader, writer):
        who = writer.get_extra_info("peername")
        person = phone_name(writer.get_extra_info("peercert"))
        if person and person in revoked():
            print(f"  turned away {person} ({who[0]}): their certificate is revoked", flush=True)
            writer.close()
            return
        label = f"{person} ({who[0]})" if person else who[0]
        print(f"  TAK app joined: {label}", flush=True)
        self.clients.add(writer)
        if self.drone_xml:
            writer.write(self.drone_xml.encode())
        for feed in self.fleet.values():            # and the other drones
            if feed.xml:
                writer.write(feed.xml.encode())
        for xml, _ in self.shapes.values():         # a phone that joins late sees the trail, home and fence at once
            writer.write(xml.encode())
        for xml in self.finds.current(time.time()):  # and the possible people found so far
            writer.write(xml.encode())
        for xml in self.packages.current():          # and their pictures
            writer.write(xml.encode())
        self.tidy(time.time())
        for xml in list(self.raw.values()):          # and the other phones' positions and markers
            writer.write(xml.encode())
        for xml, _, _ in list(self.mine.values()):   # and the command view's markers, shapes and routes
            writer.write(xml.encode())
        if self.command_alert:                       # and the command view's "Alert all", while it is on (chat_layer.js)
            writer.write(self.command_alert["xml"].encode())
        buffer = b""
        try:
            while chunk := await reader.read(8192):
                buffer += chunk
                events, buffer = split_events(buffer)
                if len(buffer) > MAX_EVENT:
                    print(f"  dropped {who[0]}: sent something that is not CoT", flush=True)
                    break
                for text in events:
                    if is_ping(text):
                        writer.write(pong(time.time()).encode())
                        continue
                    if alarm := emergency(text):               # a team member's emergency beacon: the cockpit and the team
                        await self.raise_alarm(alarm, person)
                    if me := own_position(text):
                        self.who[writer] = me                  # who is on this connection, for direct messages
                    to = destinations(text)                    # a direct message or share goes only to those named
                    # "confirm 3" / "false 3" / "look 3" (tak_finds.py): in a thread, as "look" waits for the cockpit
                    marked = await asyncio.to_thread(self.finds.chat, text, person, time.time()) if "b-t-f" in text else None
                    if marked:
                        for xml in marked[0]:
                            await self.send(xml)
                        if marked[1]:
                            writer.write(marked[1].encode())          # a refusal goes back to the sender only
                    elif self.tasker:                    # first: a marker or chat line may be a task for the drone
                        await self.task(text, person, writer)
                    kind = self.book.add(text, time.time())     # the team's people and chat, for the cockpit
                    if kind == "chat" or 'type="b-t-f' in text:  # chat and its receipts: passed on, but not on the map
                        await self.send(text, but=writer, to=to)
                        continue
                    # one of our find markers sent back recoloured: red confirms it, white calls it false (tak_finds.py)
                    recoloured = await asyncio.to_thread(self.finds.edited, text, person, time.time())
                    if recoloured is not None:
                        for xml in recoloured:
                            await self.send(xml)
                        continue
                    gone = delete_target(text)
                    if gone:                                   # a phone deleted a marker of its own: off every phone
                        if not self.ours(gone):
                            self.entities.pop(gone, None)
                            self.raw.pop(gone, None)
                            self.mine.pop(gone, None)          # or one the command view made
                            await self.send(text, but=writer, to=to)
                        continue
                    if is_file_share(text):                    # a file or package offered to the team or to one person
                        await self.send(text, but=writer, to=to)
                        continue
                    entity = entity_from(text, time.time())
                    if self.keep(entity):
                        if not to:
                            self.raw[entity["uid"]] = text     # for phones that join later
                        await self.send(text, but=writer, to=to)     # pass the phone's report on to the rest of the team
        except (OSError, ConnectionError):
            pass
        finally:
            self.clients.discard(writer)
            self.who.pop(writer, None)
            writer.close()
            print(f"  TAK app left: {label}", flush=True)

    async def raise_alarm(self, alarm, person):
        """An emergency beacon from a phone: kept for the cockpit (GET /team "alerts"), logged, and said in chat."""
        key = alarm["phone"] or alarm["who"]
        if alarm["cancel"]:
            if self.alerts.pop(key, None) is None:
                return
            line = f"Emergency over: {alarm['who']} cancelled their beacon."
        else:
            first = key not in self.alerts
            self.alerts[key] = {**alarm, "time": time.time()}
            if not first:
                return                                  # the phone repeats its beacon: said once
            where = f" at {alarm['lat']:.5f}, {alarm['lon']:.5f}" if alarm["lat"] is not None else ""
            line = f"EMERGENCY: {alarm['who']} sent {alarm['kind']}{where}. Cockpit: see the team panel."
        print(f"  {line}", flush=True)
        audit.record("emergency", who=alarm["who"], kind=alarm["kind"], cancel=alarm["cancel"],    # audit.py
                     lat=alarm["lat"], lon=alarm["lon"], certificate=person)
        await self.send(self.book.say(line, COCKPIT_UID, COCKPIT_CALLSIGN, time.time(),
                                      **({"lat": alarm["lat"], "lon": alarm["lon"]} if alarm["lat"] is not None else {})))

    def say(self, text, to=None):
        """A chat line from the cockpit to every phone ("All Chat Rooms"), or with to=(uid, callsign) a direct
        message to that one phone only. Called from the HTTP thread."""
        tel = self.tel or {}
        where = {"lat": tel["lat"], "lon": tel["lon"]} if tel.get("lat") is not None else {}
        xml = self.book.say(text, COCKPIT_UID, COCKPIT_CALLSIGN, time.time(), to=to, **where)
        if self.loop:
            asyncio.run_coroutine_threadsafe(self.send(xml, to=[to] if to else None), self.loop).result(5)
        return xml

    def known(self):
        """Where everyone and every marker is, by callsign and by uid, for "goto Kwaw" and "goto me"."""
        found = {}
        for e in self.listing(time.time()):
            found[e["callsign"]] = found[e["uid"]] = (e["lat"], e["lon"])
        return found

    async def task(self, text, person, writer):
        """A marker or message that tasks a drone (or "all ..." every drone): routed by fleet_tasking, checked by
        tak_tasking for that drone, done by that drone's steer.py, answered by GeoChat from that drone."""
        tels = {0: self.tel, **{n: f.tel for n, f in self.fleet.items()}}
        steering = {0: self.steering, **{n: f.steering for n, f in self.fleet.items()}}
        for n, outcome in self.tasker.handle(text, person, tels, steering, time.time(), self.known()):
            d = fleet.drone(n)
            reply = outcome.reply
            if outcome.ok:
                done, said = await asyncio.to_thread(tak_tasking.execute, outcome.task, outcome.height, drones.cockpit(n))
                if not done:
                    outcome.reason = f"Could not: {said}"
                    reply = tak_tasking.chat_reply(outcome.task.reply_to, outcome.reason, time.time(),
                                                   outcome.task.callsign if outcome.task.callsign != "?" else None,
                                                   drone_uid=d["uid"], drone_callsign=d["callsign"])
            print(outcome.log_line() + (f" [{d['name']}]" if n else ""), flush=True)
            audit.record("task", drone=n, sender=outcome.task.sender or tak_tasking.LOCAL, callsign=outcome.task.callsign,   # audit.py
                         task=outcome.task.kind, said=outcome.task.said, via=outcome.task.via, ok=outcome.ok, reason=outcome.reason)
            try:
                writer.write(reply.encode())              # the answer goes back to the phone that asked
            except (OSError, ConnectionError):
                pass

    def secure(self, ctx):
        """The encrypted port's handler. It does the TLS handshake itself (rather than leaving it to asyncio, which
        drops failures silently), so picture.log says when a phone reached this Mac but was turned away, and why."""
        said = {}       # address -> the last thing said about it, so a phone retrying every few seconds is said once

        async def handle(reader, writer):
            who = writer.get_extra_info("peername")[0]
            try:
                await writer.start_tls(ctx, ssl_handshake_timeout=10)
            except (ssl.SSLError, OSError, asyncio.TimeoutError) as e:
                note = f"  {who} reached the encrypted port but the encrypted handshake failed: {handshake_reason(e)}"
                if said.get(who) != note:
                    print(note, flush=True)
                    said[who] = note
                writer.close()
                return
            said.pop(who, None)
            await self.client(reader, writer)
        return handle

    async def follow_drone(self):
        """Read the drone from steer.py once a second and send it to every TAK app."""
        self.loop = asyncio.get_running_loop()
        said = None
        while True:
            try:
                with urllib.request.urlopen(STEER, timeout=2) as r:
                    status = json.loads(r.read())
                tel = self.tel = status.get("tel")
                self.steering = bool(status.get("steering"))
                if self.follow_place and current_place() != self.place:     # the cockpit moved to another place
                    self.place = current_place()
                    self.geoid = geoid_height(self.place)
                    print(f"  place: {self.place}, geoid {self.geoid:.1f} m", flush=True)
                    for gone in self.forget_shapes(time.time()):     # the old place's trail and fence come off the phones
                        await self.send(gone)
                cone = tak_shapes.camera_cone(tel)        # the camera's real view cone, to where it meets the ground
                if time.time() - self.video_checked > 30:          # is the drone's video stream up? (asked twice a minute)
                    self.video_checked = time.time()
                    address = lan_address() if video_running() else None
                    if (address is not None) != (self.video is not None):
                        print(f"  drone video: {'rtsp://' + address + f':{VIDEO_PORT}/drone on the marker' if address else 'not running'}", flush=True)
                    self.video = video_detail(address) if address else None
                xml = drone_event(tel, time.time(), self.geoid, extra=cone + (self.video or ""))
                note = "drone: live" if xml else "drone: steer.py has no position yet"
            except OSError:
                self.tel = None
                xml, note = None, "drone: steer.py is not answering (start_all.sh starts it)"
            if note != said:
                print("  " + note, flush=True)
                said = note
            if xml:
                self.drone_xml = xml
                await self.send(xml)
                spot = tak_shapes.looking_at(tel, DRONE_UID, "X500 (sim)", time.time(), self.geoid)
                if spot:                               # where the camera is looking, with a line from the drone
                    await self.send(spot)
                for shape in self.drone_shapes(tel, time.time()):
                    await self.send(shape)
                # "search this area" (tak_search.py): the plan and covered area on the map, news to whoever asked
                for event in self.search.update(await asyncio.to_thread(tak_search.fetch), tel, self.geoid, time.time()):
                    await self.send(event)
            await asyncio.sleep(1)

    async def follow_fleet(self):
        """The other drones (fleet.py, DRONES=2 or more): each read from its own cockpit's /status once a second and
        sent as its own TAK contact, with its own trail, home and route and camera cone. Video is drone 0's only."""
        said = {}
        while True:
            self.grow_fleet()                          # drones launched from the command view since (launcher.py)
            if not self.fleet:
                await asyncio.sleep(2)
                continue
            for n, feed in list(self.fleet.items()):
                status = await asyncio.to_thread(drones.status, n)
                feed.tel = (status or {}).get("tel")
                feed.steering = bool((status or {}).get("steering"))
                tel = feed.tel
                cone = tak_shapes.camera_cone(tel, model=f"{feed.name} camera")
                xml = drone_event(tel, time.time(), self.geoid, feed.callsign, cone, feed.uid)
                spot = tak_shapes.looking_at(tel, feed.uid, feed.callsign, time.time(), self.geoid)
                note = "live" if xml else "its cockpit is not answering" if status is None else "no position yet"
                if said.get(n) != note:
                    print(f"  {feed.name}: {note}", flush=True)
                    said[n] = note
                if xml:
                    feed.xml = xml
                    await self.send(xml)
                    if spot:                           # where its camera is looking, with a line from the drone
                        await self.send(spot)
                    for shape in self.drone_shapes(tel, time.time(), feed):
                        await self.send(shape)
                    search = await asyncio.to_thread(tak_search.fetch, drones.cockpit(n))    # this drone's own search
                    for event in self.fleet_search[n].update(search, tel, self.geoid, time.time()):
                        await self.send(event)
            await asyncio.sleep(1)

    def grow_fleet(self):
        """Adds any drone launched since this hub started (fleet.count() grew): its feed, its search news and its
        tasker, so the phones see it and can task it like the others."""
        for d in drones.enabled()[1:]:
            if d["n"] in self.fleet:
                continue
            feed = self.fleet[d["n"]] = drones.Feed(d)
            self.fleet_search[d["n"]] = tak_search.Feed(self.shapes, feed.uid, feed.callsign)
            if self.tasker is not None and hasattr(self.tasker, "grow"):
                self.tasker.grow(d)
            print(f"  {feed.name}: joined", flush=True)

    def drone_list(self):
        """Every drone being flown, for /entities: where it is and which cockpit flies it."""
        return [drones.summary(fleet.drone(0), self.tel)] + [drones.summary(f.d, f.tel) for f in self.fleet.values()]

    def drone_shapes(self, tel, now, feed=None):
        """The drone's trail, home, fence and route that are due: each resent well before it goes stale, the trail
        within 3 seconds of growing. Returns CoT events to send, including deletes for things that have ended.
        feed: another drone (a drones.Feed), drawn under its own uid and name; None for drone 0."""
        due, base = [], feed.uid if feed else tak_shapes.DRONE_UID
        who, label = feed or self, feed.name if feed else "X500"    # whose trail and home; the name on its shapes
        hae = tel["amsl"] + self.geoid

        def offer(uid, make, every, fresh=False):
            """Send uid's event if it has not been sent for `every` seconds (or 3, when `fresh`); take it off the
            phones if it has ended (make() gives None)."""
            since = now - self.shapes[uid][1] if uid in self.shapes else None
            if since is not None and since < every and not (fresh and since >= 3):
                return
            xml = make()
            if xml:
                self.shapes[uid] = (xml, now)
                due.append(xml)
            elif self.shapes.pop(uid, None):
                due.append(tak_shapes.delete_event(uid, now))

        if tel.get("in_air"):
            who.trail.add(tel["lat"], tel["lon"], hae, now)
            self.tracks.add(base, feed.callsign if feed else fleet.drone(0)["callsign"], tel["lat"], tel["lon"], tel["amsl"], now)
        points = who.trail.points(now)
        offer(base + ".trail", lambda: tak_shapes.trail_polyline(points, now, base, f"{label} track"), 20, fresh=who.trail.changed)
        if base + ".trail" in self.shapes and self.shapes[base + ".trail"][1] == now:
            who.trail.changed = False
        flat = centre_of(self.place or current_place())
        if tel.get("home"):
            lat, lon = flat.latlon(*tel["home"])
            ground = tel["amsl"] - tel.get("height", 0) + self.geoid
            moved = who.home_at != (round(lat, 5), round(lon, 5))
            who.home_at = (round(lat, 5), round(lon, 5))
            offer(base + ".home", lambda: tak_shapes.home_marker(lat, lon, ground, now, base, f"{label} home"), 0 if moved else 60)
        if not feed:                               # one fence for every drone: drone 0 sends it
            offer(base + ".fence", lambda: tak_shapes.fence_polygon(tak_shapes.fence_corners(flat), now, hae=self.geoid), 120)
        goal = tel.get("target") or {}             # {lat, lon, amsl}, once steer.py reports where it is flying to
        there = (goal["lat"], goal["lon"], goal.get("amsl", tel["amsl"]) + self.geoid) if goal.get("lat") is not None else None
        offer(base + ".route", lambda: there and tak_shapes.route([(tel["lat"], tel["lon"], hae), there], now, base, f"{label} route", [label, "Destination"]), 3)
        offer(base + ".goto", lambda: there and tak_shapes.destination_marker(*there, now, base, f"{label} going to"), 10, fresh=there is None)
        return due

    async def watch_finds(self):
        """Twice a second: the person detector's latest frames (detector.py) become finds on every phone."""
        said = None
        while True:
            data = await asyncio.to_thread(finds.fetch)
            for xml in self.finds.update(data, time.time(), self.geoid, self.place or current_place()):
                await self.send(xml)
            for xml in await asyncio.to_thread(self.packages.update, self.finds, time.time(), self.geoid, self.share_host):
                await self.send(xml)                   # the find's picture, as a package the phones fetch on 8443
            note = "person detector: " + ("not answering" if data is None else "running" if data.get("running") else "stopped")
            if note != said:
                print("  " + note, flush=True)
                said = note
            await asyncio.sleep(0.5)

    def send_from_thread(self, events):
        """CoT events to every phone, from the HTTP thread (the cockpit confirming a find)."""
        if self.loop and events:
            asyncio.run_coroutine_threadsafe(self.send("".join(events)), self.loop).result(5)

    def forget_shapes(self, now):
        """Takes the trail, home, fence and route off every phone (the place changed, or the hub is closing): TAK apps
        keep drawings after they go stale."""
        self.trail.clear()
        for feed in self.fleet.values():
            feed.trail.clear()
        gone = [tak_shapes.delete_event(uid, now) for uid in list(self.shapes)]
        self.shapes.clear()
        return gone


def phone_name(peercert):
    """The name on a phone's certificate (tak_certs.py writes the person's name there); None on the plain port."""
    for part in (peercert or {}).get("subject", ()):
        for key, value in part:
            if key == "commonName":
                return value
    return None


def handshake_reason(error):
    """Why an encrypted handshake failed, in words that point at the fix."""
    text = getattr(error, "reason", None) or str(error) or type(error).__name__
    if isinstance(error, asyncio.TimeoutError):
        return "it went quiet (timed out)"
    if "PEER_DID_NOT_RETURN_A_CERTIFICATE" in text:
        return "the app sent no certificate (import the connection file again)"
    if "CERTIFICATE" in text.upper():
        return f"certificate problem ({text}): the app may hold an old connection file"
    return text


def revoked():
    path = CERTS / "revoked.txt"
    return {line.strip() for line in path.read_text().splitlines() if line.strip()} if path.exists() else set()


def tls_context(folder=CERTS):
    """The encrypted port's settings: this Mac's certificate, and only phones with a certificate from the team CA."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(folder / "server.pem", folder / "server.key")
    ctx.load_verify_locations(folder / "ca.pem")
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


# ---- tak_join.py (Scan to watch): the cockpit's invite and revoke, and dropping a revoked phone at once

def join_post(picture, path, size, rfile):
    """POST /join/invite or /join/revoke from steer.py: (status, content type, body). A revoke also drops the
    person's open connections now, rather than only refusing their next one."""
    raw = rfile.read(int(size)) if size.isdigit() and 0 < int(size) <= 4096 else b""
    got = tak_join.http_post(path, raw, picture.share_host or lan_address() or "127.0.0.1")
    if path == "/join/revoke" and got[0] == 200:
        name = json.loads(got[2])["name"]
        try:
            dropped = drop_person(picture, name)
        except Exception:                              # refused at their next connect all the same
            dropped = 0
        got = (200, got[1], json.dumps({**json.loads(got[2]), "dropped": dropped}).encode())
    return got


def drop_person(picture, name):
    """Closes every connection whose certificate names name (picture.client then forgets it). Returns how many."""
    if not picture.loop:
        return 0

    async def close():
        gone = [w for w in list(picture.clients) if phone_name(w.get_extra_info("peercert")) == name]
        for w in gone:
            w.close()
        return len(gone)
    return asyncio.run_coroutine_threadsafe(close(), picture.loop).result(5)


def objects_post(picture, path, length, rfile):
    """POST /objects {"xml", "by"} (one of the command view's objects, to every phone) and /objects/delete {"uid"}
    (off every phone): (status, type, body). map_objects.py checks what may be sent."""
    try:
        size = int(length)
        body = json.loads(rfile.read(size) if 0 < size <= map_objects.MAX_BYTES + 1024 else b"null")
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return 400, "application/json", b'{"error": "not JSON"}'
    now = time.time()
    if path == "/objects":
        try:
            uid, kind, xml = map_objects.check(body.get("xml"))
        except map_objects.Refused as e:
            return 200, "application/json", json.dumps({"error": str(e)}).encode()
        picture.mine[uid] = (xml, str(body.get("by") or "command view")[:40], now)
        events = [xml]
        audit.record("object", uid=uid, type=kind, by=str(body.get("by") or "command view")[:40])    # audit.py
    else:
        uid = body.get("uid")
        if not isinstance(uid, str) or not uid or picture.ours(uid):
            return 200, "application/json", b'{"error": "that cannot be deleted from here"}'
        if uid not in picture.mine and uid not in picture.raw:
            return 200, "application/json", b'{"error": "no such object"}'
        picture.mine.pop(uid, None)
        picture.raw.pop(uid, None)
        picture.entities.pop(uid, None)
        events = [map_objects.delete_event(uid, now)]
        audit.record("object_delete", uid=uid, by=str(body.get("by") or "command view")[:40])    # audit.py
    try:
        picture.send_from_thread(events)
    except Exception as e:
        return 200, "application/json", json.dumps({"error": f"not sent to the phones ({type(e).__name__})"}).encode()
    return 200, "application/json", json.dumps({"ok": True, "uid": uid}).encode()


# ---- the command view's team chat and emergency (chat_layer.js): a direct message to one phone, and "Alert all"

def _json_body(length, rfile):
    """A small JSON object from a POST, or None."""
    try:
        size = int(length)
        body = json.loads(rfile.read(size) if 0 < size <= 4096 else b"null")
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def chat_post(picture, length, rfile):
    """POST /team/chat {"text", "to"?: {"uid", "callsign"}}: a line from the cockpit to every phone, or to one person
    only. (status, type, body); a bad body is a 400, as before."""
    body = _json_body(length, rfile)
    text = body.get("text") if body else None
    to = body.get("to") if body else None
    if not isinstance(text, str) or not text.strip():
        return 400, "application/json", b'{"error": "no text"}'
    if to is not None:
        if not (isinstance(to, dict) and isinstance(to.get("uid"), str) and isinstance(to.get("callsign"), str)
                and 0 < len(to["uid"].strip()) <= 120 and 0 < len(to["callsign"].strip()) <= 40):
            return 400, "application/json", b'{"error": "to: {uid, callsign} of one person"}'
        to = (to["uid"].strip(), to["callsign"].strip())
    try:
        picture.say(text, to=to)
    except Exception as e:                             # the phones could not be reached: say so to the page
        return 200, "application/json", json.dumps({"error": f"not sent to the phones ({type(e).__name__})"}).encode()
    said = None if to else chat_command(picture, text, time.time())
    return 200, "application/json", json.dumps({"ok": True, **({"said": said} if said else {})}).encode()


COMMAND_VIEW = "Command view"           # who a find is confirmed by when the words were typed on this Mac's page


def chat_command(picture, text, now):
    """"confirm 2" / "false 2" / "look 2" typed in the command view's team chat does what the same words do from a
    phone (tak_finds.py): the find is marked, or its drone sent to look again, and every phone told. No tasking-list
    check: only this Mac reaches the page. What to tell the page, or None when the line is not such a command."""
    command = finds.parse_command(text)
    if command is None:
        return None
    state, n = command
    if state == finds.LOOK:
        out, sorry = picture.finds.look(n, COMMAND_VIEW, now)
        said = sorry or f"Looking again at #{n}."
    else:
        f, out = picture.finds.mark(n, state, COMMAND_VIEW, now)
        said = f"There is no find #{n}." if f is None else f"#{n} {'confirmed' if state == finds.CONFIRMED else 'marked a false alarm'}."
    for xml in out:
        if picture.loop:
            asyncio.run_coroutine_threadsafe(picture.send(xml), picture.loop).result(5)
    return said


def command_post_at(picture):
    """Where the command post is: drone 0's take-off spot once known, else the middle of the place being flown."""
    if picture.home_at:
        return picture.home_at
    flat = centre_of(picture.place or current_place())
    return flat.lat0, flat.lon0


def alert_post(picture, length, rfile):
    """POST /alert {"kind": "911" | "cancel", "text"?, "by"?}: the command view's emergency to every phone (as iTAK's
    own Emergency button sends one, from "Command" at the command post), or calling it off. Logged. (status, type, body)."""
    body = _json_body(length, rfile)
    kind = body.get("kind") if body else None
    text = (body.get("text") if body else None) or ""
    if kind not in ("911", "cancel") or not isinstance(text, str) or len(text) > 300:
        return 400, "application/json", b'{"error": "kind: 911 or cancel"}'
    by = str(body.get("by") or "command view")[:40]
    if kind == "cancel" and not picture.command_alert:
        return 200, "application/json", b'{"error": "no alert is on"}'
    now = time.time()
    lat, lon = command_post_at(picture)
    xml = team.alert_event(kind == "cancel", now, lat, lon, text)
    words = (f"COMMAND ALERT from {by}: {text.strip() or 'all stations, emergency'}" if kind == "911"
             else f"Command alert over ({by}).")
    events = [xml, picture.book.say(words, COCKPIT_UID, COCKPIT_CALLSIGN, now, lat=lat, lon=lon)]
    picture.command_alert = None if kind == "cancel" else {"xml": xml, "kind": "911 ALERT", "text": text.strip(),
                                                           "by": by, "time": now, "lat": lat, "lon": lon}
    audit.record("emergency", who="Command", kind="CANCELLED" if kind == "cancel" else "911 ALERT",    # audit.py
                 cancel=kind == "cancel", lat=lat, lon=lon, by=by, said=text.strip())
    try:
        picture.send_from_thread(events)
    except Exception as e:
        return 200, "application/json", json.dumps({"error": f"not sent to the phones ({type(e).__name__})"}).encode()
    return 200, "application/json", json.dumps({"ok": True, "said": words}).encode()


def serve_listing(picture, port):
    """http://127.0.0.1:8092/entities: everyone on the map, for the cockpit page; /team: the people and the chat,
    which steer.py passes to the cockpit; POST /team/chat {"text": ...}: a line from the cockpit to the team.
    This Mac only, and not to a browser (steer.py asks on the page's behalf)."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # export.py: GET /export.kml, /export.gpx (tracks, searches, finds for other maps) and /finds/<n>/share
            got = export.http_get(picture, self.path, time.time()) if self.headers.get("Host") in HTTP_HOSTS else None
            if got:
                self.send_response(got[0])
                for key, value in {"Content-Type": got[1], "Cache-Control": "no-store", **got[3]}.items():
                    self.send_header(key, value)
                self.end_headers()
                return self.wfile.write(got[2])
            if self.headers.get("Host") in HTTP_HOSTS and self.path.startswith("/finds"):    # possible people (tak_finds.py)
                return self.answer(*tak_finds.http_get(picture.finds, self.path, time.time()))
            if self.headers.get("Host") in HTTP_HOSTS and self.path == "/audit":    # audit.py: the log's last 200 lines, read-only
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                if self.headers.get("Origin") in {f"http://localhost:{d['cockpit_port']}" for d in drones.enabled()}:
                    self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])    # the cockpit pages only
                self.end_headers()
                return self.wfile.write(json.dumps({"audit": audit.read(last=200)}).encode())
            # tak_join.py: the people invited by Scan to watch (steer.py passes it to the cockpit)
            if self.headers.get("Host") in HTTP_HOSTS and not self.headers.get("Origin") and (got := tak_join.http_get(self.path)):
                return self.answer(*got)
            if self.headers.get("Host") in HTTP_HOSTS and not self.headers.get("Origin") and self.path == "/objects":
                picture.tidy(time.time())                    # map objects, both sides (map_objects.py)
                return self.answer(200, "application/json", json.dumps(
                    {"objects": map_objects.listing(dict(picture.raw), dict(picture.mine))}).encode())
            if self.headers.get("Host") not in HTTP_HOSTS or self.path not in ("/entities", "/team"):
                self.send_error(404 if self.headers.get("Host") in HTTP_HOSTS else 403)
                return
            if self.path == "/team":
                body = json.dumps({**picture.book.snapshot(time.time()), "apps": len(picture.clients),
                                   "alerts": list(picture.alerts.values()),    # emergency beacons that are on
                                   # chat_layer.js: every phone that said who it is (for "To:"), and "Alert all" if on
                                   "phones": sorted({u: {"uid": u, "callsign": c or u} for u, c in list(picture.who.values()) if u}.values(),
                                                    key=lambda p: str(p["callsign"]).lower()),
                                   "command_alert": {k: v for k, v in (picture.command_alert or {}).items() if k != "xml"} or None}).encode()
            else:
                body = json.dumps({"entities": picture.listing(time.time()), "apps": len(picture.clients),
                                   "drones": picture.drone_list()}).encode()     # every drone being flown (fleet.py)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            # each drone's cockpit page (fleet.py: 8091, 8101..), named one by one
            mine = self.headers.get("Origin") in {f"http://localhost:{d['cockpit_port']}" for d in drones.enabled()[1:]}
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"] if mine else "http://localhost:8091")
            self.end_headers()
            self.wfile.write(body)

        def answer(self, status, kind, body, origin=None):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            if origin:                                         # a cockpit page asking itself (finds settings)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            # only steer.py, on this Mac: a browser always sends Origin on a POST, so any web page is turned away;
            # except the drones' own cockpit pages, whose finds panel sets the confidence threshold here itself
            origin = self.headers.get("Origin")
            page = self.path == "/finds/settings" and origin in tak_finds.cockpit_origins()
            if self.headers.get("Host") in HTTP_HOSTS and (not origin or page) and self.path.startswith("/finds/"):
                size = self.headers.get("Content-Length", "0")      # the cockpit confirms a find, or calls it false
                raw = self.rfile.read(int(size)) if size.isdigit() and 0 < int(size) <= 4096 else b""
                status, kind, body, events = tak_finds.http_post(picture.finds, self.path, raw, time.time())
                try:
                    picture.send_from_thread(events)
                except Exception:                              # marked here; the phones get it with the minute's resend
                    pass
                return self.answer(status, kind, body, origin if page else None)
            if self.headers.get("Host") in HTTP_HOSTS and not origin and self.path in ("/join/invite", "/join/revoke"):
                return self.answer(*join_post(picture, self.path, self.headers.get("Content-Length", "0"), self.rfile))
            if self.headers.get("Host") in HTTP_HOSTS and not origin and self.path in ("/objects", "/objects/delete"):
                return self.answer(*objects_post(picture, self.path, self.headers.get("Content-Length", "0"), self.rfile))
            # the command view's "Alert all" (chat_layer.js): this Mac only, never a web page
            if self.headers.get("Host") in HTTP_HOSTS and not origin and self.path == "/alert":
                return self.answer(*alert_post(picture, self.headers.get("Content-Length", "0"), self.rfile))
            if self.headers.get("Host") not in HTTP_HOSTS or self.headers.get("Origin") or self.path != "/team/chat":
                return self.send_error(403)
            # a line to the team, or {"to": {uid, callsign}} to one phone only (chat_post)
            return self.answer(*chat_post(picture, self.headers.get("Content-Length", "0"), self.rfile))

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    Thread(target=server.serve_forever, daemon=True).start()


async def main():
    p = argparse.ArgumentParser(description="Share the drone and the team's positions with TAK apps (iTAK, ATAK, WinTAK).")
    p.add_argument("--lan", action="store_true", help="let phones on this Wi-Fi connect, encrypted (needs tak_certs.py first)")
    p.add_argument("--port", type=int, default=8088, help="plain TCP port, this Mac only (TAK's usual is 8088)")
    p.add_argument("--ssl-port", type=int, default=8089, help="encrypted port for phones (TAK's usual is 8089)")
    p.add_argument("--tasking", action="store_true", help="let people named in certs/taskers.txt task the drone "
                   "from iTAK: a marker named GOTO or GOTO 40, or a chat message (tak_tasking.py)")
    p.add_argument("--place", help="places/<place>.json, for the geoid height (default: the place being flown, "
                   "followed when the cockpit changes it)")
    a = p.parse_args()
    if not os.environ.get("DRONES"):     # started by hand: fly as many drones as drone 0's cockpit says are up
        listed = drones.flying()
        if listed > 1:
            os.environ["DRONES"] = str(listed)
    print(f"  drones: {fleet.count()} (DRONES={os.environ.get('DRONES', 'unset')})", flush=True)
    place = a.place or current_place()
    audit.start()                                      # audit.py: phone tasks and finds go to audit.log
    picture = Picture(geoid_height(place), None if a.place else place)
    serve_listing(picture, 8092)
    if a.tasking:
        picture.tasker = fleet_tasking.FleetTasker()     # one Tasker per drone, and which drone each task is for
        names = tak_tasking.load_taskers()
        print(f"tasking on: {len(names)} people may task the drone (certs/taskers.txt)" if names else
              "tasking on, but certs/taskers.txt names nobody: every task will be refused", flush=True)
    servers = [await asyncio.start_server(picture.client, "127.0.0.1", a.port)]
    where = f"plain TCP on 127.0.0.1:{a.port}"
    if a.lan:
        if not (CERTS / "server.pem").exists():
            p.error("no certificates yet: run  .venv/bin/python tak_certs.py <your name>  first")
        servers.append(await asyncio.start_server(picture.secure(tls_context()), "0.0.0.0", a.ssl_port))
        where += f"; phones, encrypted, on port {a.ssl_port}"
        try:                                           # the finds' pictures, fetched by the phones (tak_packages.py)
            tak_packages.serve(picture.packages, tls_context(), name_of=phone_name)
            picture.share_host = lan_address()
            where += f"; find pictures on {tak_packages.PORT}"
        except OSError as e:
            print(f"  find pictures not offered: port {tak_packages.PORT} ({e})", flush=True)
        try:                                           # one-scan sign-up for new phones (tak_enroll.py invite NAME)
            tak_enroll.start("0.0.0.0")
            where += f"; sign-up on {tak_enroll.ENROLL_PORT}"
        except OSError as e:
            print(f"  sign-up not offered: port {tak_enroll.ENROLL_PORT} ({e})", flush=True)
        try:                                           # Scan to watch: the cockpit's one-time iTAK links (tak_join.py)
            tak_join.start()
            where += f"; join links on {tak_join.JOIN_PORT}"
        except OSError as e:
            print(f"  join links not offered: port {tak_join.JOIN_PORT} ({e})", flush=True)
    print(f"team picture: {where}; geoid {picture.geoid:.1f} m; list at http://127.0.0.1:8092/entities", flush=True)
    # relief.py: a search ended for low battery is offered to another drone (it still waits for Approve there)
    async def announce(text):
        await picture.send(picture.book.say(text, COCKPIT_UID, COCKPIT_CALLSIGN, time.time()))
    work = asyncio.gather(*(s.serve_forever() for s in servers), picture.follow_drone(), picture.watch_finds(),
                          picture.follow_fleet(),   # follow_fleet: drones 2, 3..
                          # CalTopo live tracking (export.py): off unless caltopo.txt holds a connect key; positions only
                          export.caltopo_loop(lambda: [(fleet.drone(0)["callsign"], picture.tel)]
                                              + [(f.callsign, f.tel) for f in picture.fleet.values()]),
                          # keep the drones apart (separation.py, two drones or more): a hold and a GeoChat warning
                          separation.watch(picture.send, lambda text: picture.book.say(text, COCKPIT_UID, COCKPIT_CALLSIGN, time.time())),
                          relief.Relief().watch(announce))   # relief.py: a fresh drone offered a low drone's lanes
    closing = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):        # a plain kill or Ctrl+C: tidy the phones' maps first
        asyncio.get_running_loop().add_signal_handler(sig, closing.set)
    await asyncio.wait([work, asyncio.ensure_future(closing.wait())], return_when=asyncio.FIRST_COMPLETED)
    for gone in picture.forget_shapes(time.time()):     # TAK apps keep drawings past their stale time
        await picture.send(gone)
    await asyncio.sleep(0.3)
    work.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
