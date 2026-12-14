"""Builds a Gazebo 3D world of a real place from free data, for PX4 to fly in.

    .venv/bin/python build_real_world.py aberdeen 57.1553 -2.0780
    ./run_gazebo_world.sh aberdeen          then          ./open_gazebo_window.sh

What goes in:
- ground shape:  Mapzen/AWS "terrarium" elevation tiles
- ground colour: Esri World Imagery satellite photo, laid over the ground shape
- buildings:     OpenStreetMap outlines (Overpass API) made into buildings by buildings.py: storeys, windows,
                 doors and wall materials by building type, pitched slate roofs, satellite photo on flat roofs
The ground and buildings are solid: the drone can land on them and crash into them.
The sea is flat ground painted with the satellite photo; there is no moving water.
The files are written into PX4's own simulation folders (models/<name>_place and worlds/<name>.sdf).
"""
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

import buildings
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

if len(sys.argv) != 4:
    sys.exit("usage: build_real_world.py NAME LATITUDE LONGITUDE     e.g.  build_real_world.py aberdeen 57.1553 -2.0780")
NAME, LAT0, LON0 = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
if not re.fullmatch(r"[a-z0-9_]+", NAME):             # the name becomes a folder that is deleted and rewritten
    sys.exit("NAME may only have small letters, digits and _")
HALF = 700.0        # the world reaches this far from the centre in each direction, metres
CELLS = 140         # ground grid: one point every 10 m
GZ = Path(__file__).parent / "PX4-Autopilot/Tools/simulation/gz"
MODEL = GZ / "models" / f"{NAME}_place"
AGENT = {"User-Agent": "drone-sim-viewer"}
M_PER_DEG = 111320.0


CACHE = Path(__file__).parent / "cache"


def get(url, data=None, timeout=60, good=None):
    """Downloads once and keeps a copy in cache/, so building again is quick and does not load the free servers.
    good(body) says whether an answer is usable: a bad one (an error page, a busy notice) raises and is never kept."""
    CACHE.mkdir(exist_ok=True)
    kept = CACHE / hashlib.sha1(url.encode() + (data or b"")).hexdigest()
    if kept.exists():
        return kept.read_bytes()
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=AGENT), timeout=timeout) as r:
        body = r.read()
    if not body or (good and not good(body)):
        raise ValueError("unusable answer from " + url.split("/")[2])
    part = kept.with_suffix(".part")                  # written whole, then renamed: a stopped download leaves no half file
    part.write_bytes(body)
    part.replace(kept)
    return body


def buildings_answer(body):
    """True if the map server really answered, rather than sending its 'too busy' notice with an empty list."""
    answer = json.loads(body)
    return "elements" in answer and "remark" not in answer


def latlon(east, north):
    return LAT0 + np.asarray(north) / M_PER_DEG, LON0 + np.asarray(east) / (M_PER_DEG * math.cos(math.radians(LAT0)))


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


def save(mesh, folder):
    folder.mkdir(parents=True, exist_ok=True)
    mesh.export(folder / "mesh.obj", include_normals=True)   # the renderer needs normals, or it draws plain white


(lat_s, lat_n), (lon_w, lon_e) = latlon(0, np.array([-HALF, HALF]))[0], latlon(np.array([-HALF, HALF]), 0)[1]

# ---- ground shape
print("ground heights ...", flush=True)
heights_img, height_px = mosaic("https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png", 14, (lat_s, lat_n), (lon_w, lon_e))
rgb = np.asarray(heights_img, dtype=float)
metres = rgb[..., 0] * 256.0 + rgb[..., 1] + rgb[..., 2] / 256.0 - 32768.0


def ground(east, north):
    """Ground height above sea level; the sea counts as 0."""
    px, py = height_px(*latlon(east, north))
    px, py = np.clip(px - 0.5, 0, metres.shape[1] - 1.001), np.clip(py - 0.5, 0, metres.shape[0] - 1.001)
    ix, iy = px.astype(int), py.astype(int)
    tx, ty = px - ix, py - iy
    h = (metres[iy, ix] * (1 - tx) * (1 - ty) + metres[iy, ix + 1] * tx * (1 - ty)
         + metres[iy + 1, ix] * (1 - tx) * ty + metres[iy + 1, ix + 1] * tx * ty)
    return np.maximum(h, 0.0)


zero = float(ground(np.array(0.0), np.array(0.0)))   # the simulator's height zero: the ground at the centre

# ---- ground colour
print("satellite photo ...", flush=True)
photo, photo_px = mosaic("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", 19, (lat_s, lat_n), (lon_w, lon_e))   # 16 cm to the dot: road markings and parking bays show
left, top = photo_px(lat_n, lon_w)
right, bottom = photo_px(lat_s, lon_e)
photo = photo.crop((int(left), int(top), int(right), int(bottom))).resize((8192, 8192), Image.LANCZOS)
photo.format = "JPEG"


def uv(east, north):
    return np.column_stack([(np.asarray(east) + HALF) / (2 * HALF), (np.asarray(north) + HALF) / (2 * HALF)])


line = np.linspace(-HALF, HALF, CELLS + 1)
east, north = np.meshgrid(line, line)
vertices = np.column_stack([east.ravel(), north.ravel(), ground(east, north).ravel() - zero])
i = (np.arange(CELLS)[:, None] * (CELLS + 1) + np.arange(CELLS)[None, :]).ravel()
faces = np.concatenate([np.column_stack([i, i + 1, i + CELLS + 2]), np.column_stack([i, i + CELLS + 2, i + CELLS + 1])])
land = trimesh.Trimesh(vertices, faces, process=False)
land.visual = trimesh.visual.TextureVisuals(uv=uv(vertices[:, 0], vertices[:, 1]), image=photo)
save(land, MODEL / "ground")
trimesh.Trimesh(vertices, faces, process=False).export(MODEL / "ground" / "solid.stl")   # plain shape for collisions

# ---- buildings
print("buildings ...", flush=True)
query = (f'[out:json][timeout:90];(way["building"]({lat_s},{lon_w},{lat_n},{lon_e});'
         f'relation["building"]({lat_s},{lon_w},{lat_n},{lon_e}););out tags geom;')      # relations: big buildings drawn in several parts
found = None
for attempt in range(6):   # the free servers are often busy: try each in turn
    try:
        server = ["https://overpass-api.de/api/interpreter", "https://overpass.openstreetmap.fr/api/interpreter"][attempt % 2]
        found = json.loads(get(server, urllib.parse.urlencode({"data": query}).encode(), timeout=120, good=buildings_answer))["elements"]
        break
    except Exception as e:
        print("  building server busy, trying again:", repr(e)[:80], flush=True)
        time.sleep(4)


def in_metres(points):
    return [((p["lon"] - LON0) * M_PER_DEG * math.cos(math.radians(LAT0)), (p["lat"] - LAT0) * M_PER_DEG) for p in points]


def shape_of(b):
    """The outline of a map building as a shape in metres; a relation's outer parts joined, its courtyards cut out."""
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


if found is None:
    sys.exit("No building data: the map servers did not answer. Nothing was changed; try again in a few minutes.")
if not found:
    print("  the map has no buildings here", flush=True)
edge = box(-HALF + 5, -HALF + 5, HALF - 5, HALF - 5)
outlines = []
for b in found or []:
    try:
        shape = shape_of(b)
        shape = shape.buffer(0).intersection(edge) if shape is not None else None    # a building over the edge keeps the part inside
    except Exception:
        continue
    for k, part in enumerate(getattr(shape, "geoms", [shape]) if shape is not None else []):
        if part.geom_type == "Polygon" and part.area >= 6:
            ring = np.asarray(part.exterior.coords)
            outlines.append({"id": f'{b["id"]}.{k}' if k else b["id"], "tags": b.get("tags", {}), "e": ring[:, 0], "n": ring[:, 1], "poly": part})
# ---- buildings OpenStreetMap lacks: machine-traced outlines from Overture Maps (cache/overture_buildings.geojson), where
#      they do not overlap a mapped one. Each borrows the street and kind of its nearest mapped neighbour so it is drawn alike.
extra = CACHE / "overture_buildings.geojson"
if NAME.startswith("aberdeen") and extra.exists():
    mapped = unary_union([o["poly"] for o in outlines])
    for k, f in enumerate(json.loads(extra.read_text())["features"]):
        if not any(src.get("dataset") == "Microsoft ML Buildings" for src in f["properties"].get("sources") or []):
            continue
        rings = f["geometry"]["coordinates"] if f["geometry"]["type"] == "Polygon" else max(f["geometry"]["coordinates"], key=lambda r: len(r[0]))
        part = Polygon(in_metres([{"lat": y, "lon": x} for x, y in rings[0]])).buffer(0).intersection(edge)
        if part.geom_type != "Polygon" or part.area < 25 or part.intersection(mapped).area > 0.2 * part.area:
            continue
        part = part.difference(mapped.buffer(0.3))
        part = max(getattr(part, "geoms", [part]), key=lambda g: g.area)
        near = min(outlines, key=lambda o: o["poly"].distance(part) if o["poly"].area > 60 else 1e9)
        tags = {"building": "yes", "source": "traced"}
        if part.area >= 70 and near["poly"].distance(part) < 40:
            tags.update({kk: v for kk, v in near["tags"].items() if kk in ("building", "addr:street", "building:levels")})
        ring = np.asarray(part.exterior.coords)
        outlines.append({"id": f"ml{k}", "tags": tags, "e": ring[:, 0], "n": ring[:, 1], "poly": part})
    print(f"  traced buildings added: {sum(1 for o in outlines if str(o['id']).startswith('ml'))}", flush=True)
(CACHE / f"{NAME}_outlines.json").write_text(json.dumps([{"id": o["id"], "tags": o["tags"], "ring": np.round(np.column_stack([o["e"], o["n"]]), 2).tolist()} for o in outlines]))

# ---- the map for the steering page: the same photo from above, with street and place names on it
names = {}
try:
    q = f'[out:json][timeout:60];way["highway"]["name"]({lat_s},{lon_w},{lat_n},{lon_e});out tags geom;'
    for w in json.loads(get("https://overpass-api.de/api/interpreter", urllib.parse.urlencode({"data": q}).encode(), timeout=90))["elements"]:
        pts = w.get("geometry", [])
        if w["tags"].get("highway") in ("footway", "path", "steps", "cycleway", "service") or len(pts) < 2:
            continue
        e = [(p["lon"] - LON0) * M_PER_DEG * math.cos(math.radians(LAT0)) for p in pts]
        n = [(p["lat"] - LAT0) * M_PER_DEG for p in pts]
        length = sum(math.hypot(e[i + 1] - e[i], n[i + 1] - n[i]) for i in range(len(e) - 1))
        m = len(e) // 2
        if max(abs(e[m]), abs(n[m])) < HALF - 30 and length > names.get(w["tags"]["name"], (0,))[0]:
            a, b = max(m - 1, 0), min(m + 1, len(e) - 1)
            turn = math.degrees(math.atan2(n[b] - n[a], e[b] - e[a]))
            names[w["tags"]["name"]] = (length, {"t": w["tags"]["name"], "e": round(e[m]), "n": round(n[m]), "turn": round((turn + 90) % 180 - 90), "road": True})
except Exception as e:
    print("  street names not available:", repr(e)[:80], flush=True)
places = [v[1] for v in names.values() if v[0] > 60]
places += [{"t": o["tags"]["name"], "e": round(float(o["e"].mean())), "n": round(float(o["n"].mean()))} for o in outlines if o["tags"].get("name") and "Substation" not in o["tags"]["name"]]
maps = Path(__file__).parent / "maps"
maps.mkdir(exist_ok=True)
photo.resize((2048, 2048), Image.LANCZOS).save(maps / f"{NAME}.jpg", quality=88)
(maps / f"{NAME}.json").write_text(json.dumps({"half": HALF, "places": places}))

# ---- what the Street View survey recorded for each building (survey/out/zone_*.json), if this place has been surveyed
survey = {"buildings": {}, "missing": [], "street": []}
to_en = lambda p: [(float(p[1]) - LON0) * M_PER_DEG * math.cos(math.radians(LAT0)), (float(p[0]) - LAT0) * M_PER_DEG]
for file in sorted((Path(__file__).parent / "survey" / "out").glob("zone_*.json")) if NAME.startswith("aberdeen") else []:
    try:
        zone = json.loads(file.read_text())
    except Exception as e:
        print("  survey file unreadable:", file.name, repr(e)[:60], flush=True)
        continue
    for rec in zone.get("buildings", []):
        if isinstance(rec, dict) and "id" in rec:
            survey["buildings"][str(rec["id"])] = rec
    for m in zone.get("missing_from_map") or []:
        try:
            survey["missing"].append({**m, "e": to_en([m["lat"], m["lon"]])[0], "n": to_en([m["lat"], m["lon"]])[1]})
        except Exception:
            pass
    for st in zone.get("street_level") or []:
        try:
            survey["street"].append({**st, "from_en": to_en(st["from"]), "to_en": to_en(st["to"]) if st.get("to") else None})
        except Exception:
            pass
if survey["buildings"]:
    print(f"  survey: {len(survey['buildings'])} buildings, {len(survey['missing'])} unmapped, {len(survey['street'])} street items", flush=True)
soups, pictures, solids, counts = buildings.make(outlines, ground, zero, uv, HALF, survey)
shutil.rmtree(MODEL / "buildings", ignore_errors=True)
(MODEL / "buildings").mkdir(parents=True)
visuals = []                                                       # (mesh file, picture file) for every wall and roof material
for name, soup in soups.items():
    soup.write(MODEL / "buildings" / f"{name}.obj")
    if name == "roof_photo":
        visuals.append((f"buildings/{name}.obj", "ground/material_0.jpeg"))
    else:
        pictures[name].save(MODEL / "buildings" / f"{name}.jpg", quality=92)
        visuals.append((f"buildings/{name}.obj", f"buildings/{name}.jpg"))
if solids:
    trimesh.util.concatenate(solids).export(MODEL / "buildings" / "solid.stl")

# ---- the Gazebo model and world
def visual(name, mesh, picture):
    return f"""
      <visual name="{name}"><geometry><mesh><uri>{mesh}</uri></mesh></geometry>
        <material><ambient>1 1 1 1</ambient><diffuse>1 1 1 1</diffuse><specular>0 0 0 1</specular>
          <pbr><metal><albedo_map>model://{NAME}_place/{picture}</albedo_map><metalness>0</metalness><roughness>1</roughness></metal></pbr>
        </material></visual>"""


links = '\n      <collision name="ground_collision"><geometry><mesh><uri>ground/solid.stl</uri></mesh></geometry></collision>'
links += visual("ground_visual", "ground/mesh.obj", "ground/material_0.jpeg")
if solids:
    links += '\n      <collision name="buildings_collision"><geometry><mesh><uri>buildings/solid.stl</uri></mesh></geometry></collision>'
links += "".join(visual(Path(mesh).stem, mesh, picture) for mesh, picture in visuals)
(MODEL / "model.sdf").write_text(f"""<?xml version="1.0"?>
<sdf version="1.9">
  <model name="{NAME}_place">
    <static>true</static>
    <link name="link">{links}
    </link>
  </model>
</sdf>
""")
(MODEL / "model.config").write_text(f"""<?xml version="1.0"?>
<model><name>{NAME}_place</name><version>1.0</version><sdf version="1.9">model.sdf</sdf>
<description>Real terrain, satellite photo and buildings around {LAT0}, {LON0}. Data: Mapzen/AWS elevation, Esri World Imagery, OpenStreetMap (ODbL).</description></model>
""")
(GZ / "worlds" / f"{NAME}.sdf").write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<sdf version="1.9">
  <world name="{NAME}">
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
    <include><uri>model://{NAME}_place</uri><pose>0 0 0 0 0 0</pose></include>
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
      <latitude_deg>{LAT0}</latitude_deg>
      <longitude_deg>{LON0}</longitude_deg>
      <elevation>{zero:.1f}</elevation>
    </spherical_coordinates>
  </world>
</sdf>
""")
print(f"built '{NAME}': {2 * HALF:.0f} m square, ground from {vertices[:, 2].min():+.1f} to {vertices[:, 2].max():+.1f} m around the centre, "
      f"{sum(counts.values())} buildings ({', '.join(f'{v} {k}' for k, v in sorted(counts.items()))}). Centre ground is {zero:.1f} m above sea level.")
