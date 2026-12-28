"""Builds a Gazebo 3D world of a real place from free data, for PX4 to fly in.

    .venv/bin/python build_real_world.py aberdeen
    ./run_gazebo_world.sh aberdeen          then          ./open_gazebo_window.sh

The place's centre and what is known about its streets and shops come from places/<name>.json. A place with no such
file can still be built from the map alone:   build_real_world.py somewhere 51.5007 -0.1246
A trial copy that leaves the real one untouched:  build_real_world.py aberdeen_preview   (uses places/aberdeen.json)

What goes in:
- ground shape:  Mapzen/AWS "terrarium" elevation tiles
- ground colour: Esri World Imagery aerial photo, laid over the ground shape and over every roof
- buildings:     OpenStreetMap outlines (Overpass API), plus machine-traced outlines from Overture Maps where the map has
                 none, made into buildings by buildings.py and coloured from the map's tags and places/<name>.json
The ground and buildings are solid: the drone can land on them and crash into them.
The sea is flat ground painted with the aerial photo; there is no moving water.
The files are written into PX4's own simulation folders (models/<name>_place and worlds/<name>.sdf).
"""
import argparse
import hashlib
import io
import json
import math
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

import buildings
import geo

HERE = Path(__file__).parent
HALF = 700.0        # the built world (real ground, buildings, aerial photo) reaches this far from the centre, metres
OUTER = 10000.0     # past it, coarser real ground (no buildings) reaches this far, so the drone can fly over Google's 3D city
NO_ROOFS = 220.0    # ground narrower than this is taken for buildings in the height data and smoothed away (see ground_heights)
OUTER_STEP = 50.0   # that outer ground: one point every 50 m (HALF and OUTER are whole multiples of it)
CELLS = 140         # ground grid: one point every 10 m
PHOTO_SIDE = 8192   # the aerial photo laid on the ground, dots along each side
GZ = HERE / "PX4-Autopilot/Tools/simulation/gz"
CACHE = HERE / "cache"
AGENT = {"User-Agent": "drone-sim-viewer"}
MAP_SERVERS = ["https://overpass-api.de/api/interpreter", "https://overpass.openstreetmap.fr/api/interpreter"]
CREDITS = ("Ground heights: Mapzen/AWS terrain tiles. Aerial photo: Esri World Imagery (private use only, not for redistribution). "
           "Buildings and street names: (c) OpenStreetMap contributors, ODbL. Extra outlines: Overture Maps / Microsoft ML Buildings, ODbL.")


# ------------------------------------------------------------------ downloading

def get(url, data=None, timeout=60, good=None, key=None, old_keys=()):
    """Downloads once and keeps a copy in cache/, so building again is quick and does not load the free servers.
    good(body) says whether an answer is usable: a bad one (an error page, a busy notice) raises and is never kept.
    key: what the copy is filed under, if not the address and data. old_keys: where an older copy may be, read only."""
    CACHE.mkdir(exist_ok=True)
    kept = CACHE / hashlib.sha1(key or url.encode() + (data or b"")).hexdigest()
    for copy in [kept] + [CACHE / hashlib.sha1(k).hexdigest() for k in old_keys]:
        if copy.exists():
            return copy.read_bytes()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=AGENT), timeout=timeout) as r:
        body = r.read()
    if not body or (good and not good(body)):
        raise ValueError("unusable answer from " + url.split("/")[2])
    part = kept.with_suffix(".part")                  # written whole, then renamed: a stopped download leaves no half file
    part.write_bytes(body)
    part.replace(kept)
    return body


def map_answer(body):
    """True if the map server really answered, rather than sending its 'too busy' notice with an empty list."""
    answer = json.loads(body)
    return "elements" in answer and "remark" not in answer


def map_key(query):
    return b"overpass " + query.encode()


def ask_map(query, timeout=120):
    """Asks OpenStreetMap's Overpass servers, each in turn as they are often busy. Returns the list found, or None.
    The answer is kept under the question alone, so the next build reuses it whichever server gave it."""
    data = urllib.parse.urlencode({"data": query}).encode()
    for attempt in range(6):
        try:
            server = MAP_SERVERS[attempt % len(MAP_SERVERS)]
            return json.loads(get(server, data, timeout=timeout, good=map_answer, key=map_key(query),
                                  old_keys=[s.encode() + data for s in MAP_SERVERS]))["elements"]   # copies kept before 26 Dec 2026
        except Exception as e:                        # any failure here means the same thing: try the next server
            print("  map server busy, trying again:", repr(e)[:80], flush=True)
            time.sleep(4)
    return None


def tile_xy(lat, lon, zoom):
    n = 2 ** zoom
    return (np.asarray(lon) + 180.0) / 360.0 * n, (1.0 - np.arcsinh(np.tan(np.radians(lat))) / np.pi) / 2.0 * n


def mosaic(url, zoom, lat_range, lon_range):
    """Downloads and joins map tiles covering an area. Returns the picture and a function (lat, lon) -> pixel."""
    (x0, y1), (x1, y0) = tile_xy(lat_range[0], lon_range[0], zoom), tile_xy(lat_range[1], lon_range[1], zoom)
    xs, ys = range(int(x0), int(x1) + 1), range(int(y0), int(y1) + 1)
    cells = [(x, y) for x in xs for y in ys]
    with ThreadPoolExecutor(8) as pool:
        tiles = list(pool.map(lambda c: Image.open(io.BytesIO(get(url.format(z=zoom, x=c[0], y=c[1]), timeout=30))).convert("RGB"), cells))
    picture = Image.new("RGB", (256 * len(xs), 256 * len(ys)))
    for (x, y), tile in zip(cells, tiles):
        picture.paste(tile, (256 * (x - xs[0]), 256 * (y - ys[0])))

    def pixel(lat, lon):
        tx, ty = tile_xy(lat, lon, zoom)
        return (tx - xs[0]) * 256.0, (ty - ys[0]) * 256.0
    return picture, pixel


# ------------------------------------------------------------------ the ground

def uv(east, north):
    """Where a point lies on the aerial photo: 0 to 1 across and up."""
    return np.column_stack([(np.asarray(east) + HALF) / (2 * HALF), (np.asarray(north) + HALF) / (2 * HALF)])


def ground_heights(flat, bounds, zoom=14, raw=False):
    """Returns ground(east, north): the height above sea level there, with the sea counting as 0.
    Zoom 14 is a point about every 5 m here; zoom 12, about every 20 m, for the wide outer ground.
    The height data is partly a radar survey of the surface, so in a city it records the tops of big buildings as
    ground: in Tokyo it put the street between two buildings 35 m up, an invisible mound the drone flew into and
    tumbled over (27 Dec 2026). Anything narrower than NO_ROOFS is taken down to the ground around it (a grey
    opening; NO_ROOFS was chosen so it puts that street near its real 15-20 m and trims Aberdeen's hilltop 2 km
    south of the beach by 4 m only); hills, much wider, are kept. The buildings themselves are built as solids from the map."""
    picture, pixel = mosaic("https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png", zoom, *bounds)
    rgb = np.asarray(picture, dtype=float)
    metres = rgb[..., 0] * 256.0 + rgb[..., 1] + rgb[..., 2] / 256.0 - 32768.0
    if not raw:
        metres = without_roofs(metres, 40075016.686 * math.cos(math.radians(flat.lat0)) / (256 * 2 ** zoom))

    def ground(east, north):
        px, py = pixel(*flat.latlon(np.asarray(east), np.asarray(north)))
        px, py = np.clip(px - 0.5, 0, metres.shape[1] - 1.001), np.clip(py - 0.5, 0, metres.shape[0] - 1.001)
        ix, iy = px.astype(int), py.astype(int)
        tx, ty = px - ix, py - iy
        h = (metres[iy, ix] * (1 - tx) * (1 - ty) + metres[iy, ix + 1] * tx * (1 - ty)
             + metres[iy + 1, ix] * (1 - tx) * ty + metres[iy + 1, ix + 1] * tx * ty)
        return np.maximum(h, 0.0)
    return ground


def without_roofs(metres, dot, wide=None):
    """Heights with every mound narrower than `wide` metres (NO_ROOFS) taken down to the ground around it: buildings
    in the height data. dot: metres between the points. Wider ground, hills and slopes, is kept as it is."""
    from scipy.ndimage import grey_opening
    size = max(3, int(round((wide or NO_ROOFS) / dot)) | 1)
    return grey_opening(metres, size=(size, size))


def aerial_photo(bounds):
    """The aerial photo of exactly the world's square. At zoom 19 a dot is 16 cm: road markings and parking bays show."""
    (lat_s, lat_n), (lon_w, lon_e) = bounds
    photo, pixel = mosaic("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", 19, *bounds)
    left, top = pixel(lat_n, lon_w)
    right, bottom = pixel(lat_s, lon_e)
    photo = photo.crop((int(left), int(top), int(right), int(bottom))).resize((PHOTO_SIDE, PHOTO_SIDE), Image.LANCZOS)
    photo.format = "JPEG"                             # so the mesh exporter writes it as ground/material_0.jpeg
    return photo


def write_ground(model, ground, zero, photo):
    """Writes the ground as a grid of triangles with the photo on it, and a plain copy for collisions. Returns its lowest and highest points."""
    line = np.linspace(-HALF, HALF, CELLS + 1)
    east, north = np.meshgrid(line, line)
    vertices = np.column_stack([east.ravel(), north.ravel(), ground(east, north).ravel() - zero])
    i = (np.arange(CELLS)[:, None] * (CELLS + 1) + np.arange(CELLS)[None, :]).ravel()
    faces = np.concatenate([np.column_stack([i, i + 1, i + CELLS + 2]), np.column_stack([i, i + CELLS + 2, i + CELLS + 1])])
    land = trimesh.Trimesh(vertices, faces, process=False)
    land.visual = trimesh.visual.TextureVisuals(uv=uv(vertices[:, 0], vertices[:, 1]), image=photo)
    (model / "ground").mkdir(parents=True, exist_ok=True)
    land.export(model / "ground" / "mesh.obj", include_normals=True)   # the renderer needs normals, or it draws plain white
    if not (model / "ground" / "material_0.jpeg").exists():
        sys.exit("The mesh exporter did not write ground/material_0.jpeg (a trimesh change?): the ground and roofs would be white.")
    trimesh.Trimesh(vertices, faces, process=False).export(model / "ground" / "solid.stl")
    return vertices[:, 2].min(), vertices[:, 2].max()


def write_outer_ground(model, name, flat, ground, zero):
    """The real ground from the built square out to OUTER, a point every OUTER_STEP, as a collision mesh and a plain
    visual: hills there are solid, as they are on Google's 3D map, instead of flat ground at sea level. A hole is left
    for the built square; the ring just inside its edge sits a metre under the square's own ground, so the two meet
    with no gap and the square's ground is the one touched. Also saves the heights (above sea level) for the cockpit's
    "clear of the ground" reading, as maps/<name>_ground.npz."""
    lats = [flat.latlon(0.0, n)[0] for n in (-OUTER - 200, OUTER + 200)]
    lons = [flat.latlon(e, 0.0)[1] for e in (-OUTER - 200, OUTER + 200)]
    wide = ground_heights(flat, (tuple(lats), tuple(lons)), zoom=12)
    line = np.arange(-OUTER, OUTER + OUTER_STEP / 2, OUTER_STEP)
    east, north = np.meshgrid(line, line)
    inside = np.maximum(abs(east), abs(north)) <= HALF
    heights = wide(east, north)
    heights[inside] = ground(east[inside], north[inside])           # the fine ground where it exists, so the edges agree
    z = heights - zero
    z[np.maximum(abs(east), abs(north)) < HALF] -= 1.0              # tucked just under the built square's own ground
    n = len(line)
    i = np.arange(n - 1)[:, None] * n + np.arange(n - 1)[None, :]
    centre_e, centre_n = east[:-1, :-1] + OUTER_STEP / 2, north[:-1, :-1] + OUTER_STEP / 2
    keep = (np.maximum(abs(centre_e), abs(centre_n)) > HALF - OUTER_STEP).ravel()    # the cells under the square, but its edge ring, are left out
    i = i.ravel()[keep]
    faces = np.concatenate([np.column_stack([i, i + 1, i + n + 1]), np.column_stack([i, i + n + 1, i + n])])
    mesh = trimesh.Trimesh(np.column_stack([east.ravel(), north.ravel(), z.ravel()]), faces, process=False)
    mesh.remove_unreferenced_vertices()
    (model / "outer").mkdir(parents=True, exist_ok=True)
    mesh.export(model / "outer" / "solid.stl")
    mesh.export(model / "outer" / "mesh.obj", include_normals=True)
    np.savez_compressed(HERE / "maps" / f"{name}_ground.npz", step=OUTER_STEP, outer=OUTER, heights=heights.astype(np.float32))
    return float(heights.max())


def find_start(outlines, ground, zero, clear=20.0, reach=350.0, water=(), trees=()):
    """A take-off spot near the centre on open, level land: at least `clear` metres from any building, not in the sea
    or any mapped water (lakes and ponds sit above sea level, so the heights alone miss them: St James's Park's lake,
    found by the first London build), 12 m from mapped trees and woods (Google draws them; parked in one, the cockpit
    looked out from inside the leaves), and level to within 0.6 m across 10 m. trees: shapes or (east, north) points. Returns the simulator's start pose "east,north,height,0,0,0" (the drone's
    body 0.4 m above the ground), or None if there is no such spot within `reach` of the centre."""
    blocked = unary_union([o["poly"] for o in outlines]).buffer(clear) if outlines else None
    if water:
        wet = unary_union([w["poly"] for w in water]).buffer(8.0)
        blocked = wet if blocked is None else blocked.union(wet)
    if len(trees):
        leafy = unary_union([t if hasattr(t, "buffer") else Point(t) for t in trees]).buffer(12.0)
        blocked = leafy if blocked is None else blocked.union(leafy)
    spots = sorted(((e, n) for e in np.arange(-reach, reach + 1, 10.0) for n in np.arange(-reach, reach + 1, 10.0)),
                   key=lambda p: math.hypot(*p))
    for e, n in spots:
        here = float(ground(e, n))
        if here < 0.5:                                # the sea (or a dock) counts as 0
            continue
        around = [float(ground(e + de, n + dn)) for de, dn in ((5, 0), (-5, 0), (0, 5), (0, -5))]
        if max(around) - min(around + [here]) > 0.6:
            continue
        if blocked is not None and blocked.contains(Polygon([(e - 1, n - 1), (e + 1, n - 1), (e + 1, n + 1), (e - 1, n + 1)])):
            continue
        return f"{e:.1f},{n:.1f},{here - zero + 0.4:.2f},0,0,0"
    return None


def kept_map_answer(query):
    """What ask_map kept in cache/ for this question, without going online: None if it was never asked.
    people.py uses it, at every start, to keep its people out of the same water and trees as the take-off spot."""
    data = urllib.parse.urlencode({"data": query}).encode()
    for key in [map_key(query)] + [s.encode() + data for s in MAP_SERVERS]:
        copy = CACHE / hashlib.sha1(key).hexdigest()
        if copy.exists():
            return json.loads(copy.read_bytes())["elements"]
    return None


def water_and_trees(bounds, flat, edge, ask=ask_map):
    """The mapped water (outlines) and trees (points, wood outlines and tree rows) in the world's square, in metres.
    ask: how to put the question to the map, ask_map or kept_map_answer."""
    (lat_s, lat_n), (lon_w, lon_e) = bounds
    wet = ask(f'[out:json][timeout:60];(way["natural"="water"]({lat_s},{lon_w},{lat_n},{lon_e});'
              f'relation["natural"="water"]({lat_s},{lon_w},{lat_n},{lon_e});'
              f'way["waterway"="riverbank"]({lat_s},{lon_w},{lat_n},{lon_e}););out body geom;')   # body: with a lake's parts
    leafy = ask(f'[out:json][timeout:60];(node["natural"="tree"]({lat_s},{lon_w},{lat_n},{lon_e});'
                f'way["natural"~"^(wood|tree_row|scrub)$"]({lat_s},{lon_w},{lat_n},{lon_e});'
                f'way["landuse"="forest"]({lat_s},{lon_w},{lat_n},{lon_e}););out body geom;') or []
    trees = [flat.metres(t["lat"], t["lon"]) for t in leafy if t["type"] == "node"]
    trees += [o["poly"] for o in mapped_outlines([t for t in leafy if t["type"] != "node"], flat, edge)]
    trees += [LineString([flat.metres(p["lat"], p["lon"]) for p in t["geometry"]]) for t in leafy
              if t["type"] == "way" and t.get("tags", {}).get("natural") == "tree_row" and len(t.get("geometry", [])) >= 2]
    return mapped_outlines(wet or [], flat, edge), trees


def world_bounds(flat):
    """((south, north), (west, east)): the latitudes and longitudes of the built square's edges."""
    (lat_s, _), (lat_n, _) = flat.latlon(0.0, -HALF), flat.latlon(0.0, HALF)
    (_, lon_w), (_, lon_e) = flat.latlon(-HALF, 0.0), flat.latlon(HALF, 0.0)
    return (lat_s, lat_n), (lon_w, lon_e)


# ------------------------------------------------------------------ building outlines

def shape_of(b, flat):
    """The outline of a map building as a shape in metres; a relation's outer parts joined, its courtyards cut out."""
    in_metres = lambda points: [flat.metres(p["lat"], p["lon"]) for p in points]
    if b["type"] == "way":
        return Polygon(in_metres(b["geometry"])) if len(b.get("geometry", [])) >= 4 else None
    lines = {"outer": [], "inner": []}
    for m in b.get("members", []):
        if m.get("type") == "way" and len(m.get("geometry", [])) >= 2:
            lines.setdefault(m.get("role") or "outer", []).append(LineString(in_metres(m["geometry"])))
    outer = unary_union(list(polygonize(unary_union(lines["outer"])))) if lines["outer"] else None
    if outer is None or outer.is_empty:
        return None
    inner = list(polygonize(unary_union(lines["inner"]))) if lines["inner"] else []
    return outer.difference(unary_union(inner)) if inner else outer


def outline(ident, tags, part):
    ring = np.asarray(part.exterior.coords)
    return {"id": ident, "tags": tags, "e": ring[:, 0], "n": ring[:, 1], "poly": part}


def mapped_outlines(found, flat, edge):
    """OpenStreetMap's buildings as outlines in metres. A building over the world's edge keeps the part inside."""
    outlines = []
    for b in found:
        try:
            shape = shape_of(b, flat)
            shape = shape.buffer(0).intersection(edge) if shape is not None else None
        except Exception:                             # a broken outline in the map: leave it out
            continue
        for k, part in enumerate(getattr(shape, "geoms", [shape]) if shape is not None else []):
            if part.geom_type == "Polygon" and part.area >= 6:
                outlines.append(outline(f'{b["id"]}.{k}' if k else b["id"], b.get("tags", {}), part))
    return outlines


def traced_outlines(file, outlines, flat, edge):
    """Buildings OpenStreetMap lacks: machine-traced outlines from Overture Maps, where they do not overlap a mapped one.
    Each borrows the street and kind of its nearest mapped neighbour so it is drawn alike. Its id is 'ml' and its number in the file."""
    if not outlines:
        return []
    mapped = unary_union([o["poly"] for o in outlines])
    clearance = mapped.buffer(0.3)
    added, skipped = [], 0
    for k, f in enumerate(json.loads(file.read_text())["features"]):
        try:
            if not any(src.get("dataset") == "Microsoft ML Buildings" for src in f["properties"].get("sources") or []):
                continue
            rings = f["geometry"]["coordinates"] if f["geometry"]["type"] == "Polygon" else max(f["geometry"]["coordinates"], key=lambda r: len(r[0]))
            part = Polygon([flat.metres(p[1], p[0]) for p in rings[0]]).buffer(0).intersection(edge)
        except (KeyError, TypeError, ValueError, IndexError):
            skipped += 1
            continue
        if part.geom_type != "Polygon" or part.area < 25 or part.intersection(mapped).area > 0.2 * part.area:
            continue
        part = part.difference(clearance)
        part = max(getattr(part, "geoms", [part]), key=lambda g: g.area)
        near = min(outlines + added, key=lambda o: o["poly"].distance(part) if o["poly"].area > 60 else 1e9)   # a traced neighbour counts too
        tags = {"building": "yes", "source": "traced"}
        if part.area >= 70 and near["poly"].distance(part) < 40:
            tags.update({kk: v for kk, v in near["tags"].items() if kk in ("building", "addr:street", "building:levels")})
        added.append(outline(f"ml{k}", tags, part))
    print(f"  traced buildings added: {len(added)}" + (f" ({skipped} unreadable ones left out)" if skipped else ""), flush=True)
    return added


# ------------------------------------------------------------------ the survey

def load_survey(folder, flat):
    """What the Street View survey recorded (zone_*.json): each building's real look, buildings the map lacks, and
    the walls, hedges and trees between. A file or entry that cannot be read is left out and counted."""
    survey = {"buildings": {}, "missing": [], "street": []}
    to_en = lambda p: list(flat.metres(float(p[0]), float(p[1])))
    dropped = 0
    for file in sorted(folder.glob("zone_*.json")):
        try:
            zone = json.loads(file.read_text())
            if not isinstance(zone, dict):
                raise ValueError("not a zone record")
        except ValueError as e:
            print("  survey file unreadable:", file.name, repr(e)[:60], flush=True)
            continue
        for rec in zone.get("buildings") or []:
            if isinstance(rec, dict) and "id" in rec:
                try:                          # where the surveyor stood for the first photo: the street side of the building
                    lat, lon = (float(x) for x in str((rec.get("shots") or [])[0]).split("_")[:2])
                    rec = {**rec, "viewer_en": list(flat.metres(lat, lon))}
                except (IndexError, ValueError):
                    pass
                survey["buildings"][str(rec["id"])] = rec
        for m in zone.get("missing_from_map") or []:
            try:
                e, n = to_en([m["lat"], m["lon"]])
                survey["missing"].append({**m, "e": e, "n": n})
            except (KeyError, TypeError, ValueError):
                dropped += 1
        for st in zone.get("street_level") or []:
            try:
                survey["street"].append({**st, "from_en": to_en(st["from"]), "to_en": to_en(st["to"]) if st.get("to") else None})
            except (KeyError, TypeError, ValueError, IndexError):
                dropped += 1
    if survey["buildings"]:
        print(f"  survey: {len(survey['buildings'])} buildings, {len(survey['missing'])} unmapped, {len(survey['street'])} street items"
              + (f" ({dropped} unreadable entries left out)" if dropped else ""), flush=True)
    return survey


# ------------------------------------------------------------------ the steering page's map

def street_names(bounds, flat):
    """The named streets, each with where its name goes (the middle of its longest stretch) and which way it runs."""
    (lat_s, lat_n), (lon_w, lon_e) = bounds
    found = ask_map(f'[out:json][timeout:60];way["highway"]["name"]({lat_s},{lon_w},{lat_n},{lon_e});out tags geom;', timeout=90)
    if found is None:
        print("  street names not available", flush=True)
        return []
    names = {}
    for w in found:
        pts = w.get("geometry", [])
        if w["tags"].get("highway") in ("footway", "path", "steps", "cycleway", "service") or len(pts) < 2:
            continue
        e, n = zip(*(flat.metres(p["lat"], p["lon"]) for p in pts))
        length = sum(math.hypot(e[i + 1] - e[i], n[i + 1] - n[i]) for i in range(len(e) - 1))
        m = len(e) // 2
        if max(abs(e[m]), abs(n[m])) < HALF - 30 and length > names.get(w["tags"]["name"], (0,))[0]:
            a, b = max(m - 1, 0), min(m + 1, len(e) - 1)
            turn = math.degrees(math.atan2(n[b] - n[a], e[b] - e[a]))
            names[w["tags"]["name"]] = (length, {"t": w["tags"]["name"], "e": round(e[m]), "n": round(n[m]), "turn": round((turn + 90) % 180 - 90), "road": True})
    return [v[1] for v in names.values() if v[0] > 60]


def write_page_map(name, photo, places, flat, sea_east=None):
    """The same photo from above, smaller, with street and place names: the steering page's mini-map.
    sea_east: how far east of the centre the sea begins, if the place has a shore there (the page plays surf near it)."""
    maps = HERE / "maps"
    maps.mkdir(exist_ok=True)
    photo.resize((2048, 2048), Image.LANCZOS).save(maps / f"{name}.jpg", quality=88)
    (maps / f"{name}.json").write_text(json.dumps({"half": HALF, "lat0": flat.lat0, "lon0": flat.lon0, "north_m": flat.north_m, "east_m": flat.east_m,
                                                    "places": places, "credits": CREDITS, "sea_east": sea_east}))


# ------------------------------------------------------------------ the Gazebo model and world

def write_buildings(model, soups, pictures, solids):
    """One mesh file and one picture per wall or roof material. Returns (mesh, picture) pairs for the model file."""
    shutil.rmtree(model / "buildings", ignore_errors=True)
    (model / "buildings").mkdir(parents=True, exist_ok=True)
    visuals = []
    for name, soup in soups.items():
        soup.write(model / "buildings" / f"{name}.obj")
        if name == "roof_photo":
            visuals.append((f"buildings/{name}.obj", "ground/material_0.jpeg"))
        else:
            pictures[name].save(model / "buildings" / f"{name}.jpg", quality=92)
            visuals.append((f"buildings/{name}.obj", f"buildings/{name}.jpg"))
    if solids:
        trimesh.util.concatenate(solids).export(model / "buildings" / "solid.stl")
    return visuals


def write_model(model, name, visuals, has_buildings, flat):
    def visual(label, mesh, picture):
        return f"""
      <visual name="{label}"><geometry><mesh><uri>{mesh}</uri></mesh></geometry>
        <material><ambient>1 1 1 1</ambient><diffuse>1 1 1 1</diffuse><specular>0 0 0 1</specular>
          <pbr><metal><albedo_map>model://{name}_place/{picture}</albedo_map><metalness>0</metalness><roughness>1</roughness></metal></pbr>
        </material></visual>"""

    links = '\n      <collision name="ground_collision"><geometry><mesh><uri>ground/solid.stl</uri></mesh></geometry></collision>'
    links += visual("ground_visual", "ground/mesh.obj", "ground/material_0.jpeg")
    if has_buildings:
        links += '\n      <collision name="buildings_collision"><geometry><mesh><uri>buildings/solid.stl</uri></mesh></geometry></collision>'
    links += "".join(visual(Path(mesh).stem, mesh, picture) for mesh, picture in visuals)
    (model / "model.sdf").write_text(f"""<?xml version="1.0"?>
<sdf version="1.9">
  <model name="{name}_place">
    <static>true</static>
    <link name="link">{links}
    </link>
  </model>
</sdf>
""")
    (model / "model.config").write_text(f"""<?xml version="1.0"?>
<model><name>{name}_place</name><version>1.0</version><sdf version="1.9">model.sdf</sdf>
<description>Real terrain, aerial photo and buildings around {flat.lat0}, {flat.lon0}. {CREDITS}</description></model>
""")


def write_world(name, flat, zero):
    (GZ / "worlds" / f"{name}.sdf").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<sdf version="1.9">
  <world name="{name}">
    <physics type="ode">
      <max_step_size>0.004</max_step_size>
      <real_time_factor>1.0</real_time_factor>
      <real_time_update_rate>250</real_time_update_rate>
    </physics>
    <gravity>0 0 -9.8</gravity>
    <magnetic_field>6e-06 2.3e-05 -4.2e-05</magnetic_field>
    <atmosphere type="adiabatic"/>
    <scene>
      <grid>false</grid>
      <ambient>0.6 0.6 0.6 1</ambient>
      <background>0.62 0.76 0.92 1</background>
      <shadows>true</shadows>
      <sky></sky>
    </scene>
    <include><uri>model://{name}_place</uri><pose>0 0 0 0 0 0</pose></include>
    <!-- the real ground out to {OUTER / 1000:.0f} km (hills are solid, as on Google's map), and under it a solid box at
         sea level as a last floor: a box, not a plane, as the drone fell through a plane collision here (26 Dec 2026) -->
    <model name="outer_ground">
      <static>true</static>
      <link name="link">
        <collision name="collision"><geometry><mesh><uri>model://{name}_place/outer/solid.stl</uri></mesh></geometry></collision>
        <visual name="visual"><cast_shadows>false</cast_shadows><geometry><mesh><uri>model://{name}_place/outer/mesh.obj</uri></mesh></geometry>
          <material><ambient>0.36 0.42 0.33 1</ambient><diffuse>0.36 0.42 0.33 1</diffuse><specular>0 0 0 1</specular></material></visual>
        <collision name="floor"><pose>0 0 {-zero - 2.05:.2f} 0 0 0</pose><geometry><box><size>{2 * OUTER:.0f} {2 * OUTER:.0f} 2</size></box></geometry></collision>
      </link>
    </model>
    <light name="sunUTC" type="directional">
      <pose>0 0 500 0 -0 0</pose>
      <cast_shadows>true</cast_shadows>
      <intensity>1</intensity>
      <direction>0.3 0.45 -0.84</direction>
      <diffuse>0.95 0.95 0.92 1</diffuse>
      <specular>0.2 0.2 0.2 1</specular>
      <attenuation><range>4000</range><linear>0</linear><constant>1</constant><quadratic>0</quadratic></attenuation>
      <spot><inner_angle>0</inner_angle><outer_angle>0</outer_angle><falloff>0</falloff></spot>
    </light>
    <spherical_coordinates>
      <surface_model>EARTH_WGS84</surface_model>
      <world_frame_orientation>ENU</world_frame_orientation>
      <latitude_deg>{flat.lat0}</latitude_deg>
      <longitude_deg>{flat.lon0}</longitude_deg>
      <elevation>{zero:.1f}</elevation>
    </spherical_coordinates>
  </world>
</sdf>
""")


# ------------------------------------------------------------------ putting it together

def arguments():
    p = argparse.ArgumentParser(description="Build a Gazebo world of a real place.", epilog="e.g.  build_real_world.py aberdeen")
    p.add_argument("name", help="the world's name: small letters, digits and _ (it becomes a folder that is rewritten)")
    p.add_argument("lat", nargs="?", type=float, help="centre latitude, if the place has no file in places/")
    p.add_argument("lon", nargs="?", type=float, help="centre longitude")
    p.add_argument("--place", help="which places/<place>.json to use (default: the name, without a trailing _preview)")
    p.add_argument("--no-traced", action="store_true", help="build without the place's machine-traced outlines (Overture Maps)")
    p.add_argument("--quick", action="store_true", help="for the cockpit's place picker: open data only (no aerial photo, "
                   "survey or traced outlines, none of which the cockpit shows), and a take-off spot found automatically")
    a = p.parse_args()
    if not re.fullmatch(r"[a-z0-9_]+", a.name):
        p.error("NAME may only have small letters, digits and _")
    return a


def main():
    a = arguments()
    place_file = geo.PLACES / f"{a.place or a.name.removesuffix('_preview')}.json"
    place = buildings.load_place(place_file)
    centre = place.get("centre") or {}
    lat0, lon0 = (a.lat, a.lon) if a.lat is not None and a.lon is not None else (centre.get("lat"), centre.get("lon"))
    if lat0 is None or lon0 is None:
        sys.exit(f"Where is it? Give a latitude and longitude, or add a centre to {place_file}.")
    flat = geo.Flat(lat0, lon0)
    model = GZ / "models" / f"{a.name}_place"
    bounds = world_bounds(flat)
    (lat_s, lat_n), (lon_w, lon_e) = bounds
    traced = HERE / place["traced_outlines"] if place.get("traced_outlines") and not a.no_traced else None
    if traced and not traced.exists():                # checked first: without them the world would quietly lack buildings
        sys.exit(f"{place_file.name} uses traced outlines from {place['traced_outlines']}, which is not here. Get it with:\n"
                 f"  .venv/bin/overturemaps download --bbox {lon_w:.5f},{lat_s:.5f},{lon_e:.5f},{lat_n:.5f} -f geojson -t building"
                 f" -o {place['traced_outlines']}\nor build without them: add --no-traced")

    print("ground heights ...", flush=True)
    ground = ground_heights(flat, bounds)
    zero = float(ground(0.0, 0.0))                    # the simulator's height zero: the ground at the centre
    if a.quick:                                       # nothing shows Gazebo's ground any more: a plain colour will do
        photo = Image.new("RGB", (64, 64), (92, 107, 84))
        photo.format = "JPEG"
        traced = None
    else:
        print("aerial photo ...", flush=True)
        photo = aerial_photo(bounds)

    print("buildings ...", flush=True)                # asked for before anything is written, so a failure changes nothing
    found = ask_map(f'[out:json][timeout:90];(way["building"]({lat_s},{lon_w},{lat_n},{lon_e});'
                    f'relation["building"]({lat_s},{lon_w},{lat_n},{lon_e}););out tags geom;')   # relations: big buildings drawn in several parts
    if found is None:
        sys.exit("No building data: the map servers did not answer. Nothing was changed; try again in a few minutes.")
    if not found:
        print("  the map has no buildings here", flush=True)
    edge = box(-HALF + 5, -HALF + 5, HALF - 5, HALF - 5)
    outlines = mapped_outlines(found, flat, edge)
    if traced:
        outlines += traced_outlines(traced, outlines, flat, edge)
    (CACHE / f"{a.name}_outlines.json").write_text(json.dumps(
        [{"id": o["id"], "tags": o["tags"], "ring": np.round(np.column_stack([o["e"], o["n"]]), 2).tolist()} for o in outlines]))
    survey = load_survey(HERE / place["survey"], flat) if place.get("survey") and not a.quick else {}
    start_file = HERE / f"{a.name}_start_pose.txt"
    if a.quick or not start_file.exists():
        print("take-off spot ...", flush=True)
        water, trees = water_and_trees(bounds, flat, edge)
        start = find_start(outlines, ground, zero, water=water, trees=trees)
        if start is None:
            sys.exit("No open, level spot within 350 m of the centre to take off from: try a centre in a park or square.")
        start_file.write_text(start + "\n")
        print(f"  take-off spot: {start}", flush=True)

    low, high = write_ground(model, ground, zero, photo)
    named = [{"t": o["tags"]["name"], "e": round(float(o["e"].mean())), "n": round(float(o["n"].mean()))}
             for o in outlines if o["tags"].get("name") and "Substation" not in o["tags"]["name"]]
    write_page_map(a.name, photo, [] if a.quick else street_names(bounds, flat) + named, flat, place.get("sea_east"))
    soups, pictures, solids, counts = buildings.make(outlines, ground, zero, uv, survey, place)
    visuals = write_buildings(model, soups, pictures, solids)
    write_model(model, a.name, visuals, bool(solids), flat)
    print("outer ground ...", flush=True)
    top = write_outer_ground(model, a.name, flat, ground, zero)
    write_world(a.name, flat, zero)
    print(f"real ground out to {OUTER / 1000:.0f} km, highest point {top:.0f} m above sea level", flush=True)
    print(f"built '{a.name}': {2 * HALF:.0f} m square, ground from {low:+.1f} to {high:+.1f} m around the centre, "
          f"{sum(counts.values())} buildings ({', '.join(f'{v} {k}' for k, v in sorted(counts.items()))}). Centre ground is {zero:.1f} m above sea level.")


if __name__ == "__main__":
    main()
