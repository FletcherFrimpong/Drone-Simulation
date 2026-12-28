"""No-fly zones: areas no drone may enter (an airport's approach, a crowd, a helicopter landing site), drawn in the
command view and kept in nofly_zones.json, which every cockpit reads.

Each cockpit's goto_refusal() asks crossing() about the straight leg from where the drone is to where it is asked to
go, so a goto, every leg of a search or a route, and a look-again circle are all refused if they would enter a zone
(or start inside one: then only legs that leave it are allowed). A pilot on the sticks is not stopped: the zones
are for tasks.

The phones see each zone as a red hatched shape (a u-d-f polygon, uid "cmd.nofly.<id>", sent through map_objects.py).
"""
import json
import math
import secrets
import threading
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

FILE = Path(__file__).parent / "nofly_zones.json"
MAX_ZONES = 50
MARGIN_M = 5.0                 # legs are refused this close to a zone's edge too
RED = -65536                   # argb ff ff 00 00
FILL = 1442775040              # argb 56 ff 00 00: see-through red
_lock = threading.Lock()


def load(path=None):
    try:
        zones = json.loads(Path(path or FILE).read_text())
    except (OSError, ValueError):
        return []
    return [z for z in zones if isinstance(z, dict) and isinstance(z.get("polygon"), list) and len(z["polygon"]) >= 3] \
        if isinstance(zones, list) else []


def save(zones, path=None):
    tmp = Path(path or FILE).with_suffix(".tmp")
    tmp.write_text(json.dumps(zones, indent=1))
    tmp.replace(Path(path or FILE))


def add(name, polygon, by, path=None, now=None):
    """A new zone: (ok, zone or why)."""
    try:
        poly = [(float(p[0]), float(p[1])) for p in polygon]
    except (TypeError, ValueError, IndexError):
        return False, "the area is not readable"
    if not 3 <= len(poly) <= 64 or not all(-90 <= a <= 90 and -180 <= b <= 180 for a, b in poly):
        return False, "draw 3 to 64 corners"
    with _lock:
        zones = load(path)
        if len(zones) >= MAX_ZONES:
            return False, f"already {MAX_ZONES} zones"
        zone = {"id": secrets.token_hex(4), "name": (str(name or "No-fly zone").strip() or "No-fly zone")[:40],
                "polygon": [list(p) for p in poly], "by": str(by or "command view")[:40], "time": now or time.time()}
        save([*zones, zone], path)
    return True, zone


def remove(zone_id, path=None):
    with _lock:
        zones = load(path)
        kept = [z for z in zones if z.get("id") != zone_id]
        if len(kept) == len(zones):
            return False
        save(kept, path)
    return True


def _flat(lat0, lon0):
    k = math.cos(math.radians(lat0))
    return lambda lat, lon: ((lon - lon0) * 111320.0 * k, (lat - lat0) * 111320.0)


def _inside(pt, poly):
    x, y = pt
    inside = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _seg_dist(p, a, b):
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _segs_cross(a, b, c, d):
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return (side(a, b, c) > 0) != (side(a, b, d) > 0) and (side(c, d, a) > 0) != (side(c, d, b) > 0)


def crossing(start, end, zones=None, margin=MARGIN_M):
    """The zone the straight leg start -> end ((lat, lon) each) would enter, or None. A leg that starts inside a zone
    is allowed only if it ends outside it (the way out). Ends within `margin` metres of an edge count as entering."""
    zones = load() if zones is None else zones
    if not zones or start is None or end is None:
        return None
    to = _flat(*start)
    a, b = to(*start), to(*end)
    for z in zones:
        poly = [to(lat, lon) for lat, lon in z["polygon"]]
        start_in, end_in = _inside(a, poly), _inside(b, poly)
        if start_in:
            if end_in:
                return z
            continue                                     # leaving the zone: allowed
        if end_in or any(_segs_cross(a, b, p, q) for p, q in zip(poly, poly[1:] + poly[:1])):
            return z
        if min(_seg_dist(b, p, q) for p, q in zip(poly, poly[1:] + poly[:1])) < margin:
            return z
    return None


def refusal(start, end, zones=None):
    z = crossing(start, end, zones)
    return f"that would enter the no-fly zone \"{z['name']}\"" if z else None


def cot(zone, now):
    """The zone for the phones: a closed, red, hatched-looking u-d-f polygon that stays a day."""
    uid = f"cmd.nofly.{zone['id']}"
    pts = zone["polygon"] + [zone["polygon"][0]]
    lat = sum(p[0] for p in zone["polygon"]) / len(zone["polygon"])
    lon = sum(p[1] for p in zone["polygon"]) / len(zone["polygon"])
    t = lambda s: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(s)) + "Z"   # noqa: E731
    links = "".join(f'<link point="{a:.7f},{b:.7f}"/>' for a, b in pts)
    return (f'<event version="2.0" uid={quoteattr(uid)} type="u-d-f" how="h-e" time="{t(now)}" start="{t(now)}" '
            f'stale="{t(now + 86400)}"><point lat="{lat:.7f}" lon="{lon:.7f}" hae="0" ce="9999999" le="9999999"/><detail>'
            f'{links}<contact callsign={quoteattr("NO-FLY: " + zone["name"])}/><strokeColor value="{RED}"/>'
            f'<strokeWeight value="3.0"/><fillColor value="{FILL}"/><labels_on value="true"/>'
            f'<remarks>No-fly zone: drones on tasks will not enter it.</remarks><archive/></detail></event>')
