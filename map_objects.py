"""Map objects shared between the command view and the phones: markers, shapes, routes, made on either side.

The command view (command.html) sends CoT events it built itself (a marker, a circle, an area, a route) through
steer.py to picture.py, which checks them here and passes them to every phone; the phones' own markers and shapes
(picture.py keeps each phone's last event per uid, Picture.raw) come back the same way, so both sides see one map.

    GET  http://127.0.0.1:8092/objects           {"objects": [{"uid", "type", "xml", "by", "time"}]}
    POST http://127.0.0.1:8092/objects           {"xml": "<event ...>"}  one of the command view's own objects
    POST http://127.0.0.1:8092/objects/delete    {"uid": ...}            off every phone and the command view

Rules: the command view's objects have uids starting "cmd." (so nothing it sends can speak for a drone, a find or
a phone); only map-object types are accepted (markers, points, shapes, routes); events are small, well-formed, and
have no DOCTYPE. A phone's object may be deleted from the command view; our drones' own objects may not.
"""
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import quoteattr

PREFIX = "cmd."                     # every object the command view makes
TYPES = ("b-m-p-", "a-", "u-d-", "b-m-r", "u-rb-a", "b-i-x-i")   # markers/points, units, drawings, routes, range+bearing
MAX_BYTES = 32768
NOT_PHONE = ("b-t-f", "t-", "b-f-t-", "b-a-o-")                    # chat, pings, file shares, beacons: not map objects


class Refused(ValueError):
    pass


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


def check(xml_text):
    """The command view's object, checked: (uid, type, tidy xml). Raises Refused with a plain reason."""
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise Refused("no event")
    if len(xml_text.encode()) > MAX_BYTES:
        raise Refused("too big")
    if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
        raise Refused("not allowed")
    try:
        ev = ET.fromstring(xml_text)
    except ET.ParseError:
        raise Refused("not well-formed") from None
    if ev.tag != "event":
        raise Refused("not a CoT event")
    uid, kind = ev.get("uid") or "", ev.get("type") or ""
    if not uid.startswith(PREFIX) or len(uid) > 120:
        raise Refused(f"the command view's objects have uids starting {PREFIX}")
    if not kind.startswith(TYPES):
        raise Refused(f"not a map object ({kind})")
    point = ev.find("point")
    try:
        lat, lon = float(point.get("lat")), float(point.get("lon"))
    except (AttributeError, TypeError, ValueError):
        raise Refused("no position") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise Refused("off the Earth")
    return uid, kind, ET.tostring(ev, encoding="unicode")


def delete_event(uid, now, by_uid="command-view", by_callsign="Command"):
    """The CoT that takes uid off every phone (t-x-d-d with a forced delete, as iTAK sends)."""
    return (f'<event version="2.0" uid={quoteattr(f"{by_uid}.del.{uid}")} type="t-x-d-d" how="h-g-i-g-o" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + 20)}"><point lat="0" lon="0" hae="0" '
            f'ce="9999999" le="9999999"/><detail><link uid={quoteattr(uid)} relation="none" type="none"/>'
            f'<__forcedelete/><contact callsign={quoteattr(by_callsign)}/></detail></event>')


def listing(raw, mine):
    """Every map object both sides can see: the phones' (raw: uid -> xml, picture.py's Picture.raw, minus their own
    positions and anything that is not a map object) and the command view's own (mine: uid -> (xml, by, time))."""
    out = []
    for uid, xml in raw.items():
        kind = _type(xml)
        if not kind or kind.startswith(NOT_PHONE) or "-G-U-C" in kind:     # a phone's own position is a person, not an object
            continue
        out.append({"uid": uid, "type": kind, "xml": xml, "by": "phone", "time": None})
    for uid, (xml, by, when) in mine.items():
        out.append({"uid": uid, "type": _type(xml), "xml": xml, "by": by, "time": when})
    return out


def _type(xml):
    start = xml.find(' type="')
    return xml[start + 7:xml.find('"', start + 7)] if start >= 0 else ""
