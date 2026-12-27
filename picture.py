"""The team picture: one live list of everything on the map (our drone, the team's phones, their markers),
shared with iTAK, ATAK and WinTAK in TAK's own language, Cursor-on-Target (CoT).

    .venv/bin/python picture.py           # this Mac only: for trying it out
    .venv/bin/python picture.py --lan     # also lets phones on the same Wi-Fi join (iTAK: TCP, this Mac's address, port 8088)

How it works:
- Every second it reads the drone from steer.py (http://127.0.0.1:8091/status) and sends it to every connected
  TAK app as a CoT event: position, height, heading and speed, under a fixed ID so phones show one drone, not a trail.
- It is a small TAK hub: each phone that connects sends its own position (and any markers its user drops), and the
  hub passes those on to every other phone, so the team see each other and the drone on one map.
- Everything it knows is listed at http://127.0.0.1:8092/entities for the cockpit page (this Mac only).

Each thing on the map is an "entity" with an expiry time ("stale"): one that stops reporting disappears when it goes
stale instead of hanging on the map. Nothing here moves the drone: it only reads steer.py.

The connection is plain TCP, unencrypted, so use --lan only on a network you trust. For a team on mobile data, run a
TAK server with encryption (OpenTAKServer) and connect to that instead (a later step).
"""
import argparse
import asyncio
import json
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from xml.sax.saxutils import quoteattr

HERE = Path(__file__).parent
STEER = "http://127.0.0.1:8091/status"
DRONE_UID = "aberdeen-sim-x500"          # fixed, so every phone keeps one icon for the drone
DRONE_TYPE = "a-f-A-M-H-Q"               # CoT type: friendly, air, rotary-wing, unmanned (a quadcopter)
DRONE_STALE = 10                          # seconds: if the drone stops reporting, phones grey it out this soon after
MAX_EVENT = 64 * 1024                     # bytes: a CoT event bigger than this is not a position report; drop the client
HTTP_HOSTS = {"127.0.0.1:8092", "localhost:8092"}


def geoid_height(place="aberdeen"):
    """How far the geoid (mean sea level) sits above the WGS84 ellipsoid at the place, in metres. TAK wants
    heights above the ellipsoid; the autopilot gives them above sea level. 50.3 m at Aberdeen beach (EGM96 and
    EGM2008 agree within 0.1 m, and it changes by under 0.3 m across the 10 km the drone can reach)."""
    return float(json.loads((HERE / "places" / f"{place}.json").read_text()).get("geoid_height", 0.0))


def stamp(t):
    """A time as CoT writes it: UTC, ISO 8601, milliseconds, a Z on the end."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-4] + "Z"


def drone_event(tel, now, geoid, callsign="X500 (sim)"):
    """The drone as one CoT event (XML), from steer.py's telemetry. None when the reading has no position."""
    if not tel or tel.get("lat") is None or tel.get("amsl") is None:
        return None
    hae = tel["amsl"] + geoid
    course = tel.get("heading", 0.0) % 360
    remarks = f"{tel.get('mode', '?')} · {'flying' if tel.get('in_air') else 'on the ground'} · {max(tel.get('height', 0), 0):.0f} m above take-off"
    if tel.get("battery") is not None:
        remarks += f" · battery {tel['battery']}%"
    return (f'<event version="2.0" uid="{DRONE_UID}" type="{DRONE_TYPE}" how="m-g" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + DRONE_STALE)}">'
            f'<point lat="{tel["lat"]:.7f}" lon="{tel["lon"]:.7f}" hae="{hae:.1f}" ce="5.0" le="5.0"/>'
            f'<detail><contact callsign={quoteattr(callsign)}/>'
            f'<track course="{course:.1f}" speed="{tel.get("speed", 0.0):.2f}"/>'
            f'<remarks>{remarks.replace("&", "and").replace("<", "").replace(">", "")}</remarks></detail></event>')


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
    if ev.tag != "event" or point is None or kind.startswith("t-"):   # t-x-...: pings and protocol messages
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

    def __init__(self, geoid):
        self.geoid = geoid
        self.entities = {}            # uid -> entity
        self.clients = set()          # asyncio StreamWriters of connected TAK apps
        self.drone_xml = None

    def keep(self, entity):
        if entity and entity["uid"] and entity["uid"] != DRONE_UID:   # nobody else may speak for our drone
            self.entities[entity["uid"]] = entity
            return True
        return False

    def tidy(self, now):
        for uid in [u for u, e in self.entities.items() if e["stale"] < now]:
            del self.entities[uid]

    def listing(self, now):
        self.tidy(now)
        return sorted(self.entities.values(), key=lambda e: (not e["person"], e["callsign"]))

    async def send(self, text, but=None):
        data = text.encode()
        for w in list(self.clients):
            if w is but:
                continue
            try:
                w.write(data)
                await asyncio.wait_for(w.drain(), 2)
            except (OSError, asyncio.TimeoutError, ConnectionError):
                self.clients.discard(w)
                w.close()

    async def client(self, reader, writer):
        who = writer.get_extra_info("peername")
        print(f"  TAK app joined from {who[0]}", flush=True)
        self.clients.add(writer)
        if self.drone_xml:
            writer.write(self.drone_xml.encode())
        buffer = b""
        try:
            while chunk := await reader.read(8192):
                buffer += chunk
                events, buffer = split_events(buffer)
                if len(buffer) > MAX_EVENT:
                    print(f"  dropped {who[0]}: sent something that is not CoT", flush=True)
                    break
                for text in events:
                    entity = entity_from(text, time.time())
                    if self.keep(entity):
                        await self.send(text, but=writer)     # pass the phone's report on to the rest of the team
        except (OSError, ConnectionError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()
            print(f"  TAK app left ({who[0]})", flush=True)

    async def follow_drone(self):
        """Read the drone from steer.py once a second and send it to every TAK app."""
        said = None
        while True:
            try:
                with urllib.request.urlopen(STEER, timeout=2) as r:
                    tel = json.loads(r.read()).get("tel")
                xml = drone_event(tel, time.time(), self.geoid)
                note = "drone: live" if xml else "drone: steer.py has no position yet"
            except OSError:
                xml, note = None, "drone: steer.py is not answering (start_all.sh starts it)"
            if note != said:
                print("  " + note, flush=True)
                said = note
            if xml:
                self.drone_xml = xml
                await self.send(xml)
            await asyncio.sleep(1)


def serve_listing(picture, port):
    """http://127.0.0.1:8092/entities: everyone on the map, for the cockpit page. This Mac only."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") not in HTTP_HOSTS or self.path != "/entities":
                self.send_error(404 if self.headers.get("Host") in HTTP_HOSTS else 403)
                return
            body = json.dumps({"entities": picture.listing(time.time()), "apps": len(picture.clients)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "http://localhost:8091")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    Thread(target=server.serve_forever, daemon=True).start()


async def main():
    p = argparse.ArgumentParser(description="Share the drone and the team's positions with TAK apps (iTAK, ATAK, WinTAK).")
    p.add_argument("--lan", action="store_true", help="let phones on this Wi-Fi connect (default: this Mac only)")
    p.add_argument("--port", type=int, default=8088, help="TCP port for TAK apps (TAK's usual unencrypted port is 8088)")
    p.add_argument("--place", default="aberdeen", help="places/<place>.json, for the geoid height")
    a = p.parse_args()
    picture = Picture(geoid_height(a.place))
    serve_listing(picture, 8092)
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    server = await asyncio.start_server(picture.client, host, a.port)
    print(f"team picture: TAK apps connect to {'this Mac' if a.lan else '127.0.0.1'} port {a.port} (TCP); "
          f"geoid {picture.geoid:.1f} m; list at http://127.0.0.1:8092/entities", flush=True)
    async with server:
        await asyncio.gather(server.serve_forever(), picture.follow_drone())


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
