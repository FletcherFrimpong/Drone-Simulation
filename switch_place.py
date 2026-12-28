"""Moves the simulator to another place: builds the place the first time (real ground out to 10 km, solid buildings in
the 1.4 km square, a take-off spot), then restarts everything there. The cockpit's place picker starts it; it runs on
its own, so it carries on while the cockpit's server restarts.

    .venv/bin/python switch_place.py london --name London --country "United Kingdom" --lat 51.5025 --lon -0.1348
    .venv/bin/python switch_place.py aberdeen        # a place that already has places/<name>.json

Progress goes to switch_status.json, which the cockpit shows: {"place", "name", "stage", "done", "failed"}.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import geo

HERE = Path(__file__).parent
STATUS = HERE / "switch_status.json"
WORLDS = HERE / "PX4-Autopilot/Tools/simulation/gz/worlds"
SLUG = re.compile(r"^[a-z0-9_]{1,40}$")


def slug_for(name):
    """A place's folder name from its display name: "São Paulo" -> "sao_paulo"."""
    import unicodedata
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_")[:40] or "place"


def say(place, name, stage, done=False, failed=None):
    STATUS.write_text(json.dumps({"place": place, "name": name, "stage": stage, "done": done, "failed": failed, "at": time.time()}))
    print(stage if not failed else f"failed: {failed}", flush=True)


def built(place):
    return all(p.exists() for p in (WORLDS / f"{place}.sdf", HERE / "maps" / f"{place}_ground.npz",
                                     HERE / f"{place}_start_pose.txt"))


def geoid_at(lat, lon):
    """How far mean sea level is above the WGS84 ellipsoid there (for TAK apps' heights), from PROJ's EGM96 grid,
    downloaded the first time. 0 if it can't be had: positions are still right, heights off by that much."""
    try:
        import pyproj
        pyproj.network.set_network_enabled(True)
        t = pyproj.Transformer.from_crs("EPSG:4326+5773", "EPSG:4979", always_xy=True)
        return round(float(t.transform(lon, lat, 0.0)[2]), 1)
    except Exception:
        return 0.0


def write_place(place, name, country, lat, lon):
    path = geo.PLACES / f"{place}.json"
    if path.exists():
        return json.loads(path.read_text())
    info = {"about": f"Made by the cockpit's place picker for {name}, {country}.", "name": name, "country": country,
            "centre": {"lat": lat, "lon": lon}, "geoid_height": geoid_at(lat, lon)}
    path.write_text(json.dumps(info, indent=1, ensure_ascii=False) + "\n")
    return info


def main():
    p = argparse.ArgumentParser(description="Move the simulator to another place.")
    p.add_argument("place", help="the place's folder name: small letters, digits and _")
    p.add_argument("--name", help="its display name, e.g. London")
    p.add_argument("--country", default="")
    p.add_argument("--lat", type=float)
    p.add_argument("--lon", type=float)
    a = p.parse_args()
    if not SLUG.match(a.place):
        p.error("PLACE may only have small letters, digits and _")
    name = a.name or a.place.replace("_", " ").title()
    if not (geo.PLACES / f"{a.place}.json").exists():
        if a.lat is None or a.lon is None or not (-85 <= a.lat <= 85 and -180 <= a.lon <= 180):
            say(a.place, name, "", failed="a new place needs a latitude and longitude")
            return 1
        write_place(a.place, name, a.country, a.lat, a.lon)
    if not built(a.place):
        say(a.place, name, f"Building {name}: real ground out to 10 km and the buildings near the centre (a minute or two)")
        quick = [] if a.place == geo.DEFAULT_PLACE else ["--quick"]
        run = subprocess.run([sys.executable, str(HERE / "build_real_world.py"), a.place, *quick],
                             cwd=HERE, capture_output=True, text=True, timeout=1800)
        (HERE / "switch_build.log").write_text(run.stdout + run.stderr)
        if run.returncode != 0 or not built(a.place):
            last = (run.stderr.strip() or run.stdout.strip() or "the build stopped").splitlines()[-1][:200]
            say(a.place, name, "", failed=f"could not build {name}: {last}")
            return 1
    say(a.place, name, f"Restarting the simulator at {name} (about half a minute)")
    before = geo.current_place()
    geo.CURRENT.write_text(a.place + "\n")
    run = subprocess.run([str(HERE / "start_all.sh")], cwd=HERE, capture_output=True, text=True, timeout=600)
    if run.returncode != 0:
        why = (run.stdout.strip().splitlines() or ["the simulator did not start"])[-1][:200]
        geo.CURRENT.write_text(before + "\n")          # back to where it was, so the cockpit works again
        subprocess.run([str(HERE / "start_all.sh")], cwd=HERE, capture_output=True, text=True, timeout=600)
        say(a.place, name, "", failed=f"{name} did not start ({why}); back at the previous place")
        return 1
    say(a.place, name, f"Ready at {name}", done=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
