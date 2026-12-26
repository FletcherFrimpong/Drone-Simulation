"""Paints each surveyed building's front wall with OpenAI's Astra model, from our own survey notes (survey/out).

    OPENAI_API_KEY=... .venv/bin/python ai_walls.py --ids 815060904,1137691508      # chosen buildings
    OPENAI_API_KEY=... .venv/bin/python ai_walls.py --limit 20                      # the next 20 not yet painted
    .venv/bin/python ai_walls.py --dry-run --limit 3                               # show the descriptions, spend nothing
    OPENAI_API_KEY=... .venv/bin/python ai_walls.py --references references.json  # buildings with free reference photos

references.json maps a building id to freely licensed photos of it (Wikimedia Commons / Geograph, which allow reuse
with credit): {"<id>": [{"file": ..., "title": ..., "author": ..., "license": ..., "page": ...}]}. Those photos are
sent along with the notes, and their credits are saved with the picture. Never list Google images there.

The description sent is built only from the written notes (colours, materials, storeys, windows), never from the
Street View pictures, so nothing of Google's leaves this computer. Each picture is saved as textures/ai/<id>.jpg
with what was asked in <id>.json; buildings.py uses it for that building's longest wall the next time the world
is built. A building already painted is skipped unless --again is given.
"""
import argparse
import base64
import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

from PIL import Image
from shapely.geometry import Polygon

import buildings
import geo

HERE = Path(__file__).parent
OUT = HERE / "textures" / "ai"
MODEL = "gpt-6.3-astra"
SIZE = (1536, 1024)                 # what the image tool makes; the wall shown is 1.5 times as wide as it is tall
OUTLINES = HERE / "cache" / "aberdeen_outlines.json"     # written by build_real_world.py aberdeen
PLACE = buildings.load_place(geo.PLACES / "aberdeen.json")


def records(all_seen=False):
    found = {}
    for f in sorted(glob.glob(str(HERE / "survey" / "out" / "zone_*.json"))):
        for rec in json.loads(Path(f).read_text()).get("buildings") or []:
            if isinstance(rec, dict) and (all_seen or (rec.get("seen") and rec.get("standing") == "yes" and rec.get("confidence") != "low")):
                found[str(rec["id"])] = rec
    return found


def outlines():
    """The map's outlines as the last build of aberdeen kept them: {id: (tags, area in square metres)}."""
    if not OUTLINES.exists():
        sys.exit(f"{OUTLINES.relative_to(HERE)} is missing: build the world first (.venv/bin/python build_real_world.py aberdeen)")
    return {str(o["id"]): (o["tags"], Polygon(o["ring"]).buffer(0).area) for o in json.loads(OUTLINES.read_text())}


def wall_height(rec, mapped=None):
    """(height in metres, flat roof?) of this building's wall picture: buildings.py's own rule, from the map and the survey."""
    tags, area = (mapped or {}).get(str(rec.get("id")), ({}, 0.0))
    return buildings.front_wall_size(rec.get("id"), tags, rec, area, PLACE)


def rgb(c):
    return "#%02x%02x%02x" % tuple(int(v) for v in c) if isinstance(c, (list, tuple)) and len(c) == 3 else None


def describe(rec, mapped=None):
    """What we ask for, in words, from the survey notes alone (and the map's outline, for the wall's height)."""
    tall, flat = wall_height(rec, mapped)
    wide = tall * SIZE[0] / SIZE[1]
    parts = [
        "Generate a photorealistic texture of a building's front wall, for a 3D model.",
        f"It is a flat, perfectly straight-on elevation (orthographic, no perspective) of a {wide:.0f} metre wide stretch of the wall, "
        f"{tall:.1f} metres tall: the bottom edge of the picture is pavement level and the top edge is the top of the wall"
        + (" including the low parapet of the flat roof." if flat else " at the eaves.")
        + " The wall fills the picture edge to edge: no sky, no roof, no ground, no neighbouring buildings.",
        f"The building: {rec.get('what', '').strip()}",
        f"{rec.get('storeys') or 'one'} storeys. Main wall colour {rgb(rec.get('wall'))}, material: {rec.get('wall_material') or 'render'}.",
    ]
    if rgb(rec.get("base")) and rec.get("base_height_m"):
        parts.append(f"A base course {rec['base_height_m']} m high in {rgb(rec['base'])}.")
    if rgb(rec.get("upper")) and rec.get("upper_part"):
        parts.append(f"The top {int(100 * float(rec['upper_part']))}% of the wall is {rgb(rec['upper'])}.")
    if rgb(rec.get("trim")):
        parts.append(f"Window frames, sills and trim are {rgb(rec['trim'])}.")
    parts.append(f"Windows: {rec.get('windows') or 'regular'}. Ground floor: {rec.get('ground_floor') or 'windows'}.")
    if rec.get("features"):
        parts.append("Details seen on the walls (use only those that are part of the wall itself): " + str(rec["features"]).strip()[:700])
    parts.append("Do NOT draw any signs, lettering, numbers or logos: signs are added separately. No people, vehicles, furniture, "
                 "plants, bins or anything standing in front of the wall. Even overcast daylight, no strong shadows. "
                 "The left and right edges must join seamlessly so the picture can repeat along a longer wall.")
    return " ".join(parts), round(wide, 2), round(tall, 2)


def paint(ident, rec, refs=(), mapped=None):
    prompt, wide, tall = describe(rec, mapped)
    content = prompt
    if refs:
        prompt += (" Attached are freely licensed photographs taken near this building. Where a photograph shows this building, "
                   "copy its real wall materials, colours, window pattern and proportions from it; ignore other buildings, "
                   "people, vehicles and sky in the photographs. Still draw no signs or lettering.")
        content = [{"role": "user", "content": [{"type": "input_text", "text": prompt}] + [
            {"type": "input_image", "image_url": "data:image/jpeg;base64," + base64.b64encode(small(r["file"])).decode()} for r in refs]}]
    body = {"model": MODEL, "input": content, "tools": [{"type": "image_generation", "size": f"{SIZE[0]}x{SIZE[1]}"}],
            "tool_choice": {"type": "image_generation"}}
    req = urllib.request.Request("https://api.openai.com/v1/responses", json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"], "Content-Type": "application/json"})
    started = time.time()
    for attempt in range(3):
        try:
            answer = json.load(urllib.request.urlopen(req, timeout=300))
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < 2:
                time.sleep(20 * (attempt + 1))
                continue
            return f"{ident}: refused, HTTP {e.code} {e.read().decode(errors='replace')[:200]}"
        except OSError as e:
            if attempt < 2:
                time.sleep(20)
                continue
            return f"{ident}: no answer ({e})"
        except ValueError as e:                       # the reply was not JSON: report it and go on to the next building
            return f"{ident}: unreadable answer ({e})"
    for item in answer.get("output", []):
        if item.get("type") == "image_generation_call" and item.get("result"):
            Image.open(BytesIO(base64.b64decode(item["result"]))).convert("RGB").save(OUT / f"{ident}.jpg", quality=90)
            (OUT / f"{ident}.json").write_text(json.dumps({"id": ident, "model": answer.get("model"), "made": time.strftime("%Y-%m-%d"),
                                                          "wide_m": wide, "tall_m": tall, "prompt": prompt,
                                                          "reference_photos": [{k: r.get(k) for k in ("title", "author", "license", "page")} for r in refs]}, indent=1))
            return f"{ident}: painted in {time.time() - started:.0f} s ({wide} m x {tall} m)"
    return f"{ident}: no picture came back"


def safely(ident, *args):
    """paint(), but anything that goes wrong with one building is reported and the others carry on."""
    try:
        return paint(ident, *args)
    except Exception as e:
        return f"{ident}: failed ({e!r:.200})"


def small(path):
    """A reference photo cut to 1280 px wide JPEG bytes, so the request stays small."""
    im = Image.open(path).convert("RGB")
    im.thumbnail((1280, 1280))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def stand_in(ident, mapped):
    """A minimal description for a building the survey has no notes on, from the map's tags."""
    if ident not in mapped:
        return None
    tags = mapped[ident][0]
    return {"id": ident, "what": f"{tags.get('name') or 'A building'} ({tags.get('building', 'building')}) on {tags.get('addr:street', 'the Aberdeen beachfront')}",
            "storeys": tags.get("building:levels") or 2, "roof": tags.get("roof:shape"), "wall_material": tags.get("building:material")}


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--ids", help="comma-separated building ids")
    p.add_argument("--limit", type=int, default=0, help="at most this many buildings")
    p.add_argument("--again", action="store_true", help="paint again even if a picture exists")
    p.add_argument("--dry-run", action="store_true", help="print the descriptions only")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--references", help="JSON file of free reference photos per building id (see above)")
    a = p.parse_args()
    refs = json.loads(Path(a.references).read_text()) if a.references else {}
    found, mapped = records(all_seen=bool(refs)), outlines()
    for ident in refs:
        if ident not in found and stand_in(ident, mapped):
            found[ident] = stand_in(ident, mapped)
    if refs and not a.ids:
        a.ids = ",".join(refs)
    ids = a.ids.split(",") if a.ids else sorted(found, key=lambda i: (found[i].get("confidence") != "high", i))
    todo = [i for i in ids if i in found and (a.again or not (OUT / f"{i}.jpg").exists())]
    if a.limit:
        todo = todo[:a.limit]
    missing = [i for i in (a.ids.split(",") if a.ids else []) if i not in found]
    if missing:
        print("not in the survey (or not seen standing):", ", ".join(missing))
    if a.dry_run:
        for i in todo:
            print(f"--- {i}\n{describe(found[i], mapped)[0]}\n")
        print(f"{len(todo)} would be painted")
        return
    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY is not set")
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"painting {len(todo)} walls with {MODEL}, {a.workers} at a time", flush=True)
    with ThreadPoolExecutor(a.workers) as pool:
        for line in pool.map(lambda i: safely(i, found[i], refs.get(i, ()), mapped), todo):
            print(line, flush=True)


if __name__ == "__main__":
    main()
