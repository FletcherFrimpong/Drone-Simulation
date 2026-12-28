"""The search beyond TAK: the same picture for teams on other mapping tools, from picture.py's web server
(127.0.0.1:8092, this Mac only, Host-checked like its other routes).

    GET /export.kml        every drone's flown track, every search's area, plan and covered patches, and every find,
    GET /export.gpx        as KML 2.2 (Google Earth, MRMap, most UK mountain-rescue tools) or GPX 1.1 (CalTopo,
                           SARTopo, Garmin). ?since=<unix seconds> keeps only what happened from then on.
    GET /finds/<n>/share   one find as a plain page to pass on (WhatsApp, a phone call): its coordinates in decimal,
                           a geo: link, an Ordnance Survey grid reference in Great Britain, Google and Apple Maps links.

CalTopo live tracking (OFF unless caltopo.txt holds a connect key; caltopo.txt is gitignored): every 10 s each
drone's position, and nothing else, goes to CalTopo's position report API so a CalTopo team sees the drones live.

Nothing here moves a drone: it only reads what picture.py already knows, steer.py's GET /search and searches.log.
"""
import asyncio
import html
import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import drones
import tak_search
from tak_shapes import metres_apart

HERE = Path(__file__).parent
SEARCH_LOG = HERE / "searches.log"     # search_run.py's log: one JSON line per change of a search's state
CALTOPO_FILE = HERE / "caltopo.txt"
KML_NS = "http://www.opengis.net/kml/2.2"
GPX_NS = "http://www.topografix.com/GPX/1/1"
GAP = 60.0                             # seconds without a position: the track is cut there (landed, or not reporting)
MOST_SEARCHES = 200                    # the newest searches in searches.log; older ones are history, not today's job
STATE_WORDS = {"confirmed": "confirmed", "possible": "possible", "false": "false alarm"}
# KML colours are aabbggrr. The same colours as the cockpit's finds panel and the phones' search shapes.
KML_STYLES = {
    "find-confirmed": ("ff303bff", None), "find-possible": ("ff00d6ff", None), "find-false": ("ff7d7777", None),
    "track": ("ffffb400", None),                         # the drone's track: sky blue, like its route on TAK
    "search-area": ("ff00c8ff", "1a00c8ff"),             # amber outline, barely tinted inside
    "search-plan": ("ff00c8ff", None),
    "search-covered": ("a082e65a", "3c82e65a"),          # pale green, mostly see-through
}
GPX_SYMBOLS = {"confirmed": "Flag, Red", "possible": "Flag, Yellow", "false": "Flag, Gray"}


def utc(t):
    """ISO 8601 UTC, as KML and GPX both write time."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- the drones' tracks, kept for the whole session
class Tracks:
    """Every drone's flown track since picture.py started: a point about every `spacing` metres, at most `most` per
    drone (older points thinned, like tak_shapes.Trail, whose 5 minutes are too short for a report).
    Fed from picture.py's event loop, read from its HTTP thread."""

    def __init__(self, spacing=5.0, most=20000):
        self.spacing, self.most = spacing, most
        self.drones = {}            # uid -> {"name": callsign, "points": [(t, lat, lon, amsl)]}
        self.lock = threading.Lock()

    def add(self, uid, name, lat, lon, amsl, t):
        if lat is None or lon is None:
            return
        with self.lock:
            d = self.drones.setdefault(uid, {"name": name, "points": [], "seen": None})
            d["name"], pts = name, d["points"]
            # landed, or not reporting, for a minute: a new piece of track starts here (hovering still reports)
            gap = d["seen"] is None or t - d["seen"] > GAP
            d["seen"] = t
            if not gap and metres_apart(pts[-1][1:3], (lat, lon)) < self.spacing:
                return
            pts.append((t, lat, lon, amsl, gap))
            if len(pts) > self.most:                     # every other old point goes, but never where a piece starts
                half = len(pts) // 2
                d["points"] = [p for i, p in enumerate(pts[:half]) if i % 2 == 0 or p[4]] + pts[half:]

    def segments(self, since=0.0):
        """[(name, [(t, lat, lon, amsl)])]: each drone's track from `since`, in pieces where it stopped reporting."""
        out = []
        with self.lock:
            drones = [(d["name"], list(d["points"])) for d in self.drones.values()]
        for name, pts in drones:
            seg = []
            for p in (p for p in pts if p[0] >= since):
                if seg and p[4]:
                    out.append((name, seg))
                    seg = []
                seg.append(p[:4])
            if seg:
                out.append((name, seg))
        return out


# ---------------------------------------------------------------- searches: searches.log and each cockpit's GET /search
def read_log(path=SEARCH_LOG):
    """searches.log as {id: search}, each with name, drone, polygon, state (its last event) and times."""
    found = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            e = json.loads(line)
            sid = str(e["id"])
        except (ValueError, KeyError, TypeError):
            continue
        s = found.setdefault(sid, {"id": sid, "name": e.get("name") or "SEARCH", "drone": e.get("drone", 0),
                                   "polygon": None, "plan": None, "covered": [], "height": e.get("height"),
                                   "by": e.get("by"), "start": e.get("time", 0.0)})
        if e.get("polygon"):
            s["polygon"] = [tuple(p[:2]) for p in e["polygon"]]
        s["state"], s["end"] = str(e.get("event", "")).upper(), e.get("time", 0.0)
        s["covered_fraction"] = e.get("covered")
    return dict(list(found.items())[-MOST_SEARCHES:])


def searches(log, answers, since=0.0):
    """Every search, newest last: the log's, with each cockpit's live answer (GET /search: the plan's waypoints and
    the covered patches, which the log does not keep) laid over the one it is about."""
    found = dict(log)
    for status in answers:
        s = (status or {}).get("search")
        if not s or not s.get("id"):
            continue
        times = s.get("times") or {}
        found[s["id"]] = {**found.get(s["id"], {}), "id": s["id"], "name": s.get("name") or "SEARCH",
                          "drone": s.get("drone", 0), "state": s.get("state"), "height": s.get("height"),
                          "by": s.get("by"), "polygon": [tuple(p[:2]) for p in s.get("polygon") or []],
                          "plan": [tuple(w[:2]) for w in (s.get("plan") or {}).get("waypoints") or []],
                          "covered": [[tuple(c[:2]) for c in patch] for patch in status.get("covered") or []],
                          "covered_fraction": (s.get("progress") or {}).get("covered"),
                          "start": times.get("requested") or 0.0,
                          "end": times.get("ended") or time.time()}
    return [s for s in found.values() if (s.get("end") or s.get("start") or 0) >= since]


def search_label(s):
    covered = s.get("covered_fraction")
    covered = f", {covered * 100:.0f}% covered" if isinstance(covered, (int, float)) else ""
    return f"{s['name']} (drone {int(s.get('drone') or 0)}, {str(s.get('state') or '?').lower()}{covered})"


# ---------------------------------------------------------------- finds
def find_name(f):
    """'Person #3', 'Person? #4', 'Clue #5: red backpack', 'False alarm #6'."""
    state, kind = f.get("state"), f.get("kind") or "person"
    if state == "false":
        return f"False alarm #{f['n']}"
    if kind == "clue":
        what = " ".join(w for w in (f.get("colour"), f.get("label")) if w) or "clue"
        return f"Clue{'?' if state != 'confirmed' else ''} #{f['n']}: {what}"
    return f"Person{'?' if state != 'confirmed' else ''} #{f['n']}"


def find_text(f):
    words = [f"{STATE_WORDS.get(f.get('state'), f.get('state'))} {f.get('kind') or 'person'}",
             f"±{float(f.get('uncertainty') or 0):.0f} m", f"seen {f.get('sightings', 1)}×",
             f"best score {float(f.get('best_score') or 0):.2f}", f"drone {int(f.get('drone') or 0)}"]
    if f.get("colour") and f.get("kind") != "clue":
        words.append(f"wearing {f['colour']}")
    if f.get("first_seen"):
        words.append(f"first seen {utc(f['first_seen'])}, last {utc(f.get('last_seen') or f['first_seen'])}")
    if f.get("by"):
        words.append(f"marked by {f['by']}")
    return "; ".join(words)


SHARED = ("possible", "confirmed", "false")    # all but finds.CANDIDATE, which stays in the cockpit (a marked false alarm says "checked")


def live_finds(listing, since=0.0):
    return [f for f in (listing or {}).get("finds") or []
            if f.get("state", "possible") in SHARED and f.get("lat") is not None and f.get("lon") is not None and (f.get("last_seen") or 0) >= since]


# ---------------------------------------------------------------- KML 2.2
def sub(parent, tag, text=None, **attrs):
    e = ET.SubElement(parent, tag, attrs)
    if text is not None:
        e.text = str(text)
    return e


def kml_coords(points, alt=None):
    """KML's "lon,lat,alt lon,lat,alt ..."."""
    return " ".join(f"{lon:.7f},{lat:.7f},{(alt[i] if alt else 0):.1f}" for i, (lat, lon) in enumerate(points))


def kml_ring(parent, ring):
    ring = list(ring)
    if ring and ring[0] != ring[-1]:
        ring.append(ring[0])                  # KML rings are closed: the first point repeated
    poly = sub(parent, "Polygon")
    sub(sub(sub(poly, "outerBoundaryIs"), "LinearRing"), "coordinates", kml_coords(ring))


def kml(tracks, search_list, find_list, now, title="Drone search"):
    root = ET.Element("kml", xmlns=KML_NS)
    doc = sub(root, "Document")
    sub(doc, "name", f"{title} {utc(now)}")
    sub(doc, "description", "Exported from the drone team picture (export.py): drone tracks, search areas and finds.")
    for sid, (line, fill) in KML_STYLES.items():
        style = sub(doc, "Style", id=sid)
        if sid.startswith("find-"):
            sub(sub(style, "IconStyle"), "color", line)
            sub(sub(style, "LabelStyle"), "color", line)
        else:
            ls = sub(style, "LineStyle")
            sub(ls, "color", line)
            sub(ls, "width", 3 if sid in ("track", "search-plan") else 2)
            ps = sub(style, "PolyStyle")
            sub(ps, "color", fill or "00ffffff")
            sub(ps, "fill", 1 if fill else 0)

    folder = sub(doc, "Folder")
    sub(folder, "name", "Finds")
    for f in find_list:
        pm = sub(folder, "Placemark", id=f"find-{f['n']}")
        sub(pm, "name", find_name(f))
        sub(pm, "description", find_text(f))
        sub(sub(pm, "TimeStamp"), "when", utc(f.get("last_seen") or now))
        sub(pm, "styleUrl", f"#find-{f.get('state') if f.get('state') in ('confirmed', 'false') else 'possible'}")
        sub(sub(pm, "Point"), "coordinates", f"{f['lon']:.7f},{f['lat']:.7f},0")

    folder = sub(doc, "Folder")
    sub(folder, "name", "Searches")
    for s in search_list:
        sf = sub(folder, "Folder")
        sub(sf, "name", search_label(s))
        if s.get("polygon"):
            pm = sub(sf, "Placemark")
            sub(pm, "name", f"{s['name']} area")
            sub(pm, "styleUrl", "#search-area")
            kml_ring(pm, s["polygon"])
        if s.get("plan") and len(s["plan"]) >= 2:
            pm = sub(sf, "Placemark")
            sub(pm, "name", f"{s['name']} plan")
            sub(pm, "description", f"the drone's planned path at {s.get('height') or '?'} m above take-off")
            sub(pm, "styleUrl", "#search-plan")
            sub(sub(pm, "LineString"), "coordinates", kml_coords(s["plan"]))
        if s.get("covered"):
            pm = sub(sf, "Placemark")
            sub(pm, "name", f"{s['name']} covered")
            sub(pm, "description", "what the drone's camera has seen")
            sub(pm, "styleUrl", "#search-covered")
            multi = sub(pm, "MultiGeometry")
            for patch in s["covered"]:
                kml_ring(multi, patch)

    folder = sub(doc, "Folder")
    sub(folder, "name", "Drone tracks")
    for name, seg in tracks:
        pm = sub(folder, "Placemark")
        sub(pm, "name", f"{name} track")
        span = sub(pm, "TimeSpan")
        sub(span, "begin", utc(seg[0][0]))
        sub(span, "end", utc(seg[-1][0]))
        sub(pm, "styleUrl", "#track")
        line = sub(pm, "LineString")
        sub(line, "altitudeMode", "absolute")          # heights above sea level, as the autopilot gives them
        sub(line, "coordinates", kml_coords([p[1:3] for p in seg], [p[3] or 0.0 for p in seg]))
        if len(seg) == 1:                              # a LineString needs two points: one reading is drawn twice
            line.find("coordinates").text += " " + line.find("coordinates").text
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


# ---------------------------------------------------------------- GPX 1.1
def gpx(tracks, search_list, find_list, now, title="Drone search"):
    # the schema's order: metadata, wpt*, rte*, trk*; inside wpt: ele, time, name, cmt, desc, ..., sym, type
    root = ET.Element("gpx", {"version": "1.1", "creator": "robotics101 export.py", "xmlns": GPX_NS})
    meta = sub(root, "metadata")
    sub(meta, "name", f"{title} {utc(now)}")
    sub(meta, "time", utc(now))
    for f in find_list:
        w = sub(root, "wpt", lat=f"{f['lat']:.7f}", lon=f"{f['lon']:.7f}")
        if f.get("ground_h") is not None:
            sub(w, "ele", f"{float(f['ground_h']):.1f}")
        sub(w, "time", utc(f.get("last_seen") or now))
        sub(w, "name", find_name(f))
        sub(w, "desc", find_text(f))
        sub(w, "sym", GPX_SYMBOLS.get(f.get("state"), "Flag, Yellow"))
        sub(w, "type", f"{f.get('kind') or 'person'} {f.get('state')}")
    for s in search_list:
        if s.get("plan") and len(s["plan"]) >= 2:
            r = sub(root, "rte")
            sub(r, "name", f"{s['name']} plan")
            sub(r, "desc", search_label(s))
            for i, (lat, lon) in enumerate(s["plan"]):
                sub(sub(r, "rtept", lat=f"{lat:.7f}", lon=f"{lon:.7f}"), "name", f"{s['name']} {i + 1}")
    for s in search_list:                        # areas and covered patches: GPX has no polygons, so closed tracks
        for label, rings in ((f"{s['name']} area", [s["polygon"]] if s.get("polygon") else []),
                             (f"{s['name']} covered", s.get("covered") or [])):
            if not rings:
                continue
            t = sub(root, "trk")
            sub(t, "name", label)
            sub(t, "desc", search_label(s))
            sub(t, "type", "search area" if label.endswith("area") else "covered")
            for ring in rings:
                seg = sub(t, "trkseg")
                for lat, lon in [*ring, ring[0]]:
                    sub(seg, "trkpt", lat=f"{lat:.7f}", lon=f"{lon:.7f}")
    for name, pts in tracks:
        t = sub(root, "trk")
        sub(t, "name", f"{name} track")
        sub(t, "type", "drone track")
        seg = sub(t, "trkseg")
        for when, lat, lon, amsl in pts:
            p = sub(seg, "trkpt", lat=f"{lat:.7f}", lon=f"{lon:.7f}")
            if amsl is not None:
                sub(p, "ele", f"{amsl:.1f}")
            sub(p, "time", utc(when))
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


# ---------------------------------------------------------------- Ordnance Survey National Grid (OSGB36)
# WGS84 -> OSGB36: the OS's 7-parameter Helmert transformation (about 5 m), then the National Grid's Transverse
# Mercator on the Airy 1830 ellipsoid. Both from Ordnance Survey's "A guide to coordinate systems in Great Britain".
WGS84 = (6378137.0, 6356752.314245)
AIRY = (6377563.396, 6356256.909)
HELMERT = {"tx": -446.448, "ty": 125.157, "tz": -542.060, "s": 20.4894e-6,
           "rx": math.radians(-0.1502 / 3600), "ry": math.radians(-0.2470 / 3600), "rz": math.radians(-0.8421 / 3600)}
F0, LAT0, LON0, E0, N0 = 0.9996012717, math.radians(49.0), math.radians(-2.0), 400000.0, -100000.0
# the island of Ireland, roughly (lat, lon): the OS grid covers some of it but is not used there (Irish Grid is)
IRELAND = [(55.45, -8.6), (55.45, -6.9), (55.25, -6.05), (54.65, -5.4), (54.0, -5.9), (53.3, -5.95),
           (52.15, -6.2), (51.4, -9.7), (51.5, -10.6), (54.3, -10.3)]


def _inside(point, ring):
    lat, lon = point
    inside = False
    for (a_lat, a_lon), (b_lat, b_lon) in zip(ring, ring[1:] + ring[:1]):
        if (a_lat > lat) != (b_lat > lat) and lon < a_lon + (lat - a_lat) * (b_lon - a_lon) / (b_lat - a_lat):
            inside = not inside
    return inside


def wgs84_to_osgb36(lat, lon):
    """(lat, lon) on WGS84 -> (lat, lon) on OSGB36, in degrees, at ground level (height 0)."""
    a, b = WGS84
    e2 = 1 - b * b / (a * a)
    phi, lam = math.radians(lat), math.radians(lon)
    nu = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
    x, y, z = nu * math.cos(phi) * math.cos(lam), nu * math.cos(phi) * math.sin(lam), (1 - e2) * nu * math.sin(phi)
    h = HELMERT
    s1 = 1 + h["s"]
    x2 = h["tx"] + s1 * x - h["rz"] * y + h["ry"] * z
    y2 = h["ty"] + h["rz"] * x + s1 * y - h["rx"] * z
    z2 = h["tz"] - h["ry"] * x + h["rx"] * y + s1 * z
    a, b = AIRY
    e2 = 1 - b * b / (a * a)
    p = math.hypot(x2, y2)
    phi = math.atan2(z2, p * (1 - e2))
    for _ in range(10):
        nu = a / math.sqrt(1 - e2 * math.sin(phi) ** 2)
        phi = math.atan2(z2 + e2 * nu * math.sin(phi), p)
    return math.degrees(phi), math.degrees(math.atan2(y2, x2))


def osgb_en(lat, lon):
    """(easting, northing) in metres on the National Grid, from WGS84 (lat, lon)."""
    a, b = AIRY
    phi, lam = map(math.radians, wgs84_to_osgb36(lat, lon))
    e2 = 1 - b * b / (a * a)
    n = (a - b) / (a + b)
    sin, cos, tan = math.sin(phi), math.cos(phi), math.tan(phi)
    nu = a * F0 / math.sqrt(1 - e2 * sin ** 2)
    rho = a * F0 * (1 - e2) / (1 - e2 * sin ** 2) ** 1.5
    eta2 = nu / rho - 1
    d1, d2 = phi - LAT0, phi + LAT0
    m = b * F0 * ((1 + n + 5 / 4 * n ** 2 + 5 / 4 * n ** 3) * d1
                  - (3 * n + 3 * n ** 2 + 21 / 8 * n ** 3) * math.sin(d1) * math.cos(d2)
                  + (15 / 8 * n ** 2 + 15 / 8 * n ** 3) * math.sin(2 * d1) * math.cos(2 * d2)
                  - 35 / 24 * n ** 3 * math.sin(3 * d1) * math.cos(3 * d2))
    i = m + N0
    ii = nu / 2 * sin * cos
    iii = nu / 24 * sin * cos ** 3 * (5 - tan ** 2 + 9 * eta2)
    iiia = nu / 720 * sin * cos ** 5 * (61 - 58 * tan ** 2 + tan ** 4)
    iv = nu * cos
    v = nu / 6 * cos ** 3 * (nu / rho - tan ** 2)
    vi = nu / 120 * cos ** 5 * (5 - 18 * tan ** 2 + tan ** 4 + 14 * eta2 - 58 * tan ** 2 * eta2)
    dl = lam - LON0
    north = i + ii * dl ** 2 + iii * dl ** 4 + iiia * dl ** 6
    east = E0 + iv * dl + v * dl ** 3 + vi * dl ** 5
    return east, north


def grid_ref(lat, lon, digits=10):
    """An Ordnance Survey grid reference such as 'NN 16667 71283' (digits: 10 = to the metre), or None outside
    Great Britain (the grid's 700 x 1300 km, less the island of Ireland and the Channel Islands)."""
    if not (49.8 <= lat <= 61.0 and -8.7 <= lon <= 2.0) or _inside((lat, lon), IRELAND):
        return None
    east, north = osgb_en(lat, lon)
    if not (0 <= east < 700000 and 0 <= north < 1300000):
        return None
    e100, n100 = int(east // 100000), int(north // 100000)
    # the 500 km squares (S, T, N, O, H, J) then the 100 km squares inside them, each A-Z without I, in rows of 5
    l1 = (19 - n100) - (19 - n100) % 5 + (e100 + 10) // 5
    l2 = (19 - n100) * 5 % 25 + e100 % 5
    letters = "ABCDEFGHJKLMNOPQRSTUVWXYZ"
    half = digits // 2
    scale = 10 ** (5 - half)
    return (f"{letters[l1]}{letters[l2]} {int(east % 100000) // scale:0{half}d} "
            f"{int(north % 100000) // scale:0{half}d}")


# ---------------------------------------------------------------- the share page
def share_page(f):
    """One find as a small HTML page with no scripts: everything a rescuer on the phone or WhatsApp needs."""
    lat, lon = float(f["lat"]), float(f["lon"])
    where = f"{lat:.6f}, {lon:.6f}"
    geo = f"geo:{lat:.6f},{lon:.6f}"
    osgb = grid_ref(lat, lon)
    name = find_name(f)
    google = f"https://www.google.com/maps/search/?api=1&query={lat:.6f},{lon:.6f}"
    apple = f"https://maps.apple.com/?ll={lat:.6f},{lon:.6f}&q={urllib.parse.quote(name)}"
    message = (f"{name} ({STATE_WORDS.get(f.get('state'), f.get('state'))}, ±{float(f.get('uncertainty') or 0):.0f} m): "
               f"{where}" + (f" / OS grid {osgb}" if osgb else "") + f" {google}")
    whatsapp = "https://wa.me/?text=" + urllib.parse.quote(message)
    e = html.escape
    rows = [("Decimal (WGS84)", e(where)), ("geo: link", f'<a href="{e(geo)}">{e(geo)}</a>')]
    if osgb:
        rows.append(("OS grid reference", e(osgb)))
    rows += [("Uncertainty", f"±{float(f.get('uncertainty') or 0):.0f} m"), ("Details", e(find_text(f))),
             ("Maps", f'<a href="{e(google)}">Google Maps</a> · <a href="{e(apple)}">Apple Maps</a>'),
             ("Send", f'<a href="{e(whatsapp)}">WhatsApp</a>')]
    table = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    colour = {"confirmed": "#ff3b30", "false": "#77777d"}.get(f.get("state"), "#ffd600")
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" '
            f'content="width=device-width,initial-scale=1"><title>{e(name)}</title><style>'
            'body{font:15px -apple-system,Inter,sans-serif;background:#111;color:#f2f2f3;margin:0;padding:18px;max-width:560px}'
            f'h1{{font-size:20px;margin:0 0 12px;border-left:6px solid {colour};padding-left:10px}}'
            'table{border-collapse:collapse;width:100%}th,td{text-align:left;vertical-align:top;padding:7px 4px;'
            'border-bottom:1px solid #2a2a2e}th{color:#9a9aa0;font-weight:600;width:38%}a{color:#64b5ff}'
            'pre{white-space:pre-wrap;background:#1c1c1f;padding:10px;border-radius:8px;user-select:all}'
            f'</style></head><body><h1>{e(name)}</h1><table>{table}</table>'
            f'<p>Copy and paste:</p><pre>{e(message)}</pre></body></html>').encode()


# ---------------------------------------------------------------- picture.py's routes
SHARE = re.compile(r"/finds/(\d{1,5})/share")
EXPORT = re.compile(r"/export\.(kml|gpx)")


def http_get(picture, path, now, fetch=tak_search.fetch, cockpits=None, log=SEARCH_LOG):
    """picture.py's GET /export.kml, /export.gpx and /finds/<n>/share: (status, type, body, extra headers), or None
    when the path is not one of these. cockpits: each drone's cockpit address (default: every drone flown)."""
    url = urllib.parse.urlsplit(path)
    share, export = SHARE.fullmatch(url.path), EXPORT.fullmatch(url.path)
    if share:
        found = [f for f in live_finds(picture.finds.listing(now)) if f["n"] == int(share.group(1))]
        if not found:
            return 404, "text/plain", b"no such find", {}
        return 200, "text/html; charset=utf-8", share_page(found[0]), {
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"}
    if not export:
        return None
    try:
        since = float((urllib.parse.parse_qs(url.query).get("since") or ["0"])[0])
    except ValueError:
        return 400, "text/plain", b"since: seconds since 1970", {}
    if cockpits is None:
        cockpits = [drones.cockpit(d["n"]) for d in drones.enabled()]
    answers = [fetch(base) for base in cockpits]
    args = (picture.tracks.segments(since), searches(read_log(log), answers, since),
            live_finds(picture.finds.listing(now), since), now)
    kind = export.group(1)
    body = kml(*args) if kind == "kml" else gpx(*args)
    name = f"drone-search-{datetime.fromtimestamp(now, timezone.utc).strftime('%Y%m%d-%H%M')}.{kind}"
    return 200, "application/vnd.google-earth.kml+xml" if kind == "kml" else "application/gpx+xml", body, {
        "Content-Disposition": f'attachment; filename="{name}"'}     # no CORS: a link downloads it, no page reads it


# ---------------------------------------------------------------- CalTopo live tracking
# CalTopo's position report API for custom trackers (Teams > Trackable Devices > Add Other Device), as documented at
# https://training.caltopo.com/all_users/team-accounts/team-tracking (read 27 Dec 2026):
#   GET https://caltopo.com/api/v1/position/report/<CONNECT KEY>?id=<DEVICE ID>&lat=<lat>&lng=<lng>
# The device then shows in CalTopo as "<CONNECT KEY>-<DEVICE ID>". Only lat and lng are taken (no height or speed).
CALTOPO_URL = "https://caltopo.com/api/v1/position/report/"
CALTOPO_EVERY = 10.0


def caltopo_key(path=CALTOPO_FILE):
    """The CalTopo connect key in caltopo.txt (first line), or None: live tracking stays off."""
    try:
        key = path.read_text().strip().splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    return key if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key) else None


def device_id(callsign):
    """A drone's callsign as a CalTopo device id: 'X500-2 (sim)' -> 'X500-2-sim'."""
    return re.sub(r"[^A-Za-z0-9]+", "-", callsign).strip("-") or "drone"


class CalTopo:
    """Sends each drone's position to CalTopo every `every` seconds. Only drones' positions: no finds, no team.
    The key is never printed: an error says only what went wrong, never the address asked."""

    def __init__(self, key, opener=urllib.request.urlopen, every=CALTOPO_EVERY, say=print):
        self.key, self.opener, self.every, self.say = key, opener, every, say
        self.last = {}            # device id -> when its position was last sent
        self.said = None

    def url(self, callsign, lat, lon):
        query = urllib.parse.urlencode({"id": device_id(callsign), "lat": f"{lat:.6f}", "lng": f"{lon:.6f}"})
        return f"{CALTOPO_URL}{urllib.parse.quote(self.key, safe='')}?{query}"

    def send(self, positions, now):
        """positions: [(callsign, tel)] with tel steer.py's reading (lat, lon). Returns how many were sent."""
        sent = 0
        for callsign, tel in positions:
            if not tel or tel.get("lat") is None or tel.get("lon") is None:
                continue
            dev = device_id(callsign)
            if now - self.last.get(dev, -math.inf) < self.every:
                continue
            self.last[dev] = now
            try:
                with self.opener(self.url(callsign, tel["lat"], tel["lon"]), timeout=5) as r:
                    r.read()
                sent += 1
                note = "CalTopo tracking: sending"
            except OSError as e:          # HTTPError and URLError: say the code or the kind, never the URL
                note = f"CalTopo tracking: not sent ({getattr(e, 'code', None) or type(e).__name__})"
            if note != self.said:
                self.say("  " + note, flush=True)
                self.said = note
        return sent


async def caltopo_loop(positions, key=None, opener=urllib.request.urlopen):
    """picture.py's CalTopo task: every few seconds, the drones' positions (positions() -> [(callsign, tel)]) to
    CalTopo. Returns at once (tracking off) when caltopo.txt has no key."""
    key = key or caltopo_key()
    if not key:
        return
    print("  CalTopo tracking: on (caltopo.txt); only the drones' positions are sent", flush=True)
    sender = CalTopo(key, opener)
    while True:
        await asyncio.to_thread(sender.send, positions(), time.time())
        await asyncio.sleep(1.0)
