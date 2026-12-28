"""People in the simulated world, for the drone's camera (and a person detector) to find.

    .venv/bin/python people.py [place] [-n 6]     chooses and prints where they are, and saves people_<place>.json
    people.positions("tokyo")                       the same list, for other programs (finding them, scoring a search)

Each place gets its own people, the same ones every time (the choice is seeded with the place's name): between 60 and
250 m from the take-off spot, on open, level ground: not in a building, the sea or mapped water, and not under mapped
trees (Google draws them; a person under one could never be seen from above). The buildings, water and trees are those
build_real_world.py used to choose the take-off spot, read from cache/ (nothing is downloaded here).
people_spawn.py puts them into the running simulator. Their models are in sim_models/people (see its SOURCES.md).

A person's record: id, kind (the model), pose (standing, sitting or lying), lat, lon, east and north (metres from the
place's centre), ground (the ground's height above sea level there, as ground.Ground gives it), z (the simulator's
height of the ground there, from the built ground itself, which is finer than ground.Ground's 50 m grid), yaw (degrees
anticlockwise from east, the simulator's way), distance (metres from the take-off spot).
"""
import argparse
import json
import math
import random
from pathlib import Path

import numpy as np
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union
from shapely.prepared import prep

import build_real_world
import geo
import ground

HERE = Path(__file__).parent
NEAREST, FARTHEST = 60.0, 250.0    # metres from the take-off spot
APART = 25.0                       # no two people closer than this, so each is its own find
CLEAR = {"building": 4.0, "water": 6.0, "tree": 8.0}     # metres kept from each
LEVEL = 0.3                        # the ground may rise or fall this much under a person (a lying one is 2 m long)
TRIES = 20000

# the models in turn: the first is a casualty lying down, so every place has one; then a sitting one and the others
KINDS = [("standing_person", "lying"), ("casual_female", "standing"), ("male_visitor_on_phone", "standing"),
         ("rescue_randy_sitting", "sitting"), ("standing_person", "standing"), ("casual_female", "standing")]


def saved_file(place, scenario=None):
    return HERE / (f"people_{place}.json" if scenario is None else f"people_{place}_{scenario}.json")


class MeshGround:
    """The simulator's own ground: the triangles of the built world's ground (its collision mesh, solid.stl), so a
    person stands exactly on what Gazebo draws. Heights are the simulator's z: 0 is the ground at the centre."""

    def __init__(self, triangles):
        self.tri = np.asarray(triangles, dtype=float)          # (count, 3 corners, xyz)

    @classmethod
    def load(cls, place):
        path = build_real_world.GZ / "models" / f"{place}_place" / "ground" / "solid.stl"
        if not path.exists():
            return None
        raw = path.read_bytes()
        count = int(np.frombuffer(raw, "<u4", 1, 80)[0])
        rows = np.frombuffer(raw, np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("extra", "<u2")]), count, 84)
        return cls(rows["v"])

    def z(self, east, north):
        """The height of the triangle under (east, north), or None outside the mesh."""
        a, b, c = self.tri[:, 0], self.tri[:, 1], self.tri[:, 2]
        d = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
        with np.errstate(divide="ignore", invalid="ignore"):
            wa = ((b[:, 1] - c[:, 1]) * (east - c[:, 0]) + (c[:, 0] - b[:, 0]) * (north - c[:, 1])) / d
            wb = ((c[:, 1] - a[:, 1]) * (east - c[:, 0]) + (a[:, 0] - c[:, 0]) * (north - c[:, 1])) / d
        wc = 1 - wa - wb
        inside = np.flatnonzero((wa >= -1e-9) & (wb >= -1e-9) & (wc >= -1e-9) & (d != 0))
        if not len(inside):
            return None
        i = inside[0]
        return float(wa[i] * a[i, 2] + wb[i] * b[i, 2] + wc[i] * c[i, 2])


def blocked_area(outlines, water, trees):
    """Everywhere a person may not be, as one shape: near buildings, water or trees."""
    parts = [Polygon(o) for o in outlines if len(o) >= 4]
    parts = [unary_union(parts).buffer(CLEAR["building"])] if parts else []
    if water:
        parts.append(unary_union([w if hasattr(w, "buffer") else Polygon(w) for w in water]).buffer(CLEAR["water"]))
    if trees:
        parts.append(unary_union([t if hasattr(t, "buffer") else Point(t) for t in trees]).buffer(CLEAR["tree"]))
    return unary_union(parts) if parts else None


def choose(seed, takeoff, z, amsl, blocked=None, n=6, edge=build_real_world.HALF - 5):
    """Picks n spots, the same ones for the same seed. takeoff: (east, north). z(e, n): the simulator's ground height,
    None where unknown; amsl(e, n): the ground above sea level (the sea counts as 0). blocked: a shape kept out of.
    Returns (east, north, z, ground, yaw) tuples; fewer than n if the ground has no more room."""
    rng = random.Random(f"people:{seed}")
    keep_out = prep(blocked) if blocked is not None and not blocked.is_empty else None
    found = []
    for _ in range(TRIES):
        if len(found) == n:
            break
        r = math.sqrt(rng.uniform(NEAREST ** 2, FARTHEST ** 2))        # even over the ring, not bunched near the start
        bearing = rng.uniform(0, 2 * math.pi)
        yaw = rng.uniform(-180.0, 180.0)
        e, nn = takeoff[0] + r * math.cos(bearing), takeoff[1] + r * math.sin(bearing)
        if max(abs(e), abs(nn)) > edge or any(math.hypot(e - f[0], nn - f[1]) < APART for f in found):
            continue
        here, sea = z(e, nn), amsl(e, nn)
        if here is None or sea is None or sea < 0.5:                 # past the built ground, or in the sea
            continue
        around = [z(e + de, nn + dn) for de, dn in ((2.5, 0), (-2.5, 0), (0, 2.5), (0, -2.5))]
        if None in around or max(around + [here]) - min(around + [here]) > LEVEL:
            continue
        if keep_out is not None and keep_out.intersects(Point(e, nn).buffer(1.2)):
            continue
        found.append((e, nn, here, sea, yaw))
    return found


def takeoff_of(place):
    """The take-off spot (east, north), from <place>_start_pose.txt; the centre if there is none."""
    path = HERE / f"{place}_start_pose.txt"
    try:
        e, n = (float(v) for v in path.read_text().split(",")[:2])
        return e, n
    except (OSError, ValueError):
        return 0.0, 0.0


def map_data(place, flat):
    """The place's building outlines, water and trees, as build_real_world.py left them in cache/ (none if missing)."""
    kept = build_real_world.CACHE / f"{place}_outlines.json"
    outlines = [o["ring"] for o in json.loads(kept.read_text())] if kept.exists() else []
    half = build_real_world.HALF - 5
    water, trees = build_real_world.water_and_trees(build_real_world.world_bounds(flat), flat, box(-half, -half, half, half),
                                                    ask=build_real_world.kept_map_answer)
    return outlines, [w["poly"] for w in water], trees


def make(place, n=6, seed=None, within=None, spots=None, scenario=None):
    """Chooses the place's people and saves them as people_<place>.json. Returns what was saved.
    The optional arguments are for training exercises (exercise.py); left out, nothing changes:
    seed: chooses other spots, the same ones for the same seed (default: the place's name);
    within: a [[lat, lon], ...] outline the chosen people are kept inside (still 60-250 m from the take-off spot);
    spots: [{lat, lon, kind?, pose?, yaw?}, ...] puts people exactly there instead of choosing (n is then ignored);
    scenario: saves them as people_<place>_<scenario>.json instead, so the place's everyday people are left alone."""
    flat = geo.centre_of(place)
    heights = ground.Ground.load(place)
    if heights is None:
        raise SystemExit(f"{place} has no saved ground heights (maps/{place}_ground.npz): build it first")
    zero = heights.height(0.0, 0.0)                                  # the simulator's z 0: the ground at the centre
    mesh = MeshGround.load(place)
    z = mesh.z if mesh else (lambda e, n: None if heights.height(e, n) is None else heights.height(e, n) - zero)
    takeoff = takeoff_of(place)
    if spots is not None:
        found, n = given(spots, flat, z, heights.height), len(spots)
    else:
        blocked = blocked_area(*map_data(place, flat))
        if within:
            blocked = keep_inside(blocked, [flat.metres(lat, lon) for lat, lon in within])
        found = choose(place if seed is None else seed, takeoff, z, heights.height, blocked, n)
    people = []
    for k, (e, nn, here, sea, yaw) in enumerate(found):
        model, pose = KINDS[k % len(KINDS)]
        if spots is not None:                                        # a trainer may name the model and pose
            model, pose = spots[k].get("kind", model), spots[k].get("pose", pose)
        lat, lon = flat.latlon(e, nn)
        people.append({"id": f"person_{k + 1}", "kind": model, "pose": pose, "lat": round(lat, 7), "lon": round(lon, 7),
                       "east": round(e, 2), "north": round(nn, 2), "ground": round(sea, 2), "z": round(here, 2),
                       "yaw": round(yaw, 1), "distance": round(math.hypot(e - takeoff[0], nn - takeoff[1]), 1)})
    saved = {"place": place, "takeoff": {"east": takeoff[0], "north": takeoff[1]}, "n": n, "people": people}
    if scenario is not None:
        saved["scenario"] = scenario
    saved_file(place, scenario).write_text(json.dumps(saved, indent=1) + "\n")
    return saved


def keep_inside(blocked, outline):
    """blocked, plus everywhere outside outline ((east, north) corners): so choose() only picks inside it."""
    big = build_real_world.HALF * 4
    outside = box(-big, -big, big, big).difference(Polygon(outline).buffer(0))
    return outside if blocked is None else unary_union([blocked, outside])


def given(spots, flat, z, amsl):
    """Spots a trainer chose ({lat, lon, yaw?}), as choose() returns them: (east, north, z, ground, yaw). A spot past
    the built ground raises ValueError: a person there would float or be left out, and the exercise be unfair."""
    out = []
    for k, spot in enumerate(spots, 1):
        e, nn = flat.metres(spot["lat"], spot["lon"])
        here, sea = z(e, nn), amsl(e, nn)
        if here is None or sea is None:
            raise ValueError(f"spot {k} ({spot['lat']}, {spot['lon']}) is outside the built ground")
        out.append((e, nn, here, sea, float(spot.get("yaw", 0.0))))
    return out


def positions(place=None, n=6):
    """The people of a place (the current one if None): a list of records, as described at the top. Read from
    people_<place>.json if it was made for this many people, else chosen (the same ones) and saved."""
    place = place or geo.current_place()
    try:
        saved = json.loads(saved_file(place).read_text())
        if saved.get("n") == n and saved.get("place") == place:
            return saved["people"]
    except (OSError, ValueError):
        pass
    return make(place, n)["people"]


def main():
    p = argparse.ArgumentParser(description="Choose where the people are in a place (saved as people_<place>.json).")
    p.add_argument("place", nargs="?", help="default: the place being flown now")
    p.add_argument("-n", type=int, default=6, help="how many people (default 6)")
    a = p.parse_args()
    saved = make(a.place or geo.current_place(), a.n)
    for person in saved["people"]:
        print(f'{person["id"]}: {person["kind"]} {person["pose"]} at {person["lat"]}, {person["lon"]} '
              f'({person["distance"]:.0f} m from take-off, ground {person["ground"]:.1f} m above sea level)')
    if len(saved["people"]) < a.n:
        print(f"only {len(saved['people'])} of {a.n}: not enough open ground near the take-off spot")


if __name__ == "__main__":
    main()
