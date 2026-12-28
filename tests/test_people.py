"""Checks for people.py and people_spawn.py: where the people go, on small made-up places. No simulator or internet.

    .venv/bin/python -m unittest discover tests
"""
import hashlib
import json
import math
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import numpy as np
from shapely.geometry import Point, Polygon

sys.path.insert(0, str(Path(__file__).parent.parent))
import geo  # noqa: E402
import ground  # noqa: E402
import people  # noqa: E402
import people_spawn  # noqa: E402

FLAT = lambda e, n: 0.0           # noqa: E731  flat ground at the simulator's 0
LAND = lambda e, n: 5.0           # noqa: E731  5 m above the sea everywhere


def gaps(found, takeoff=(0.0, 0.0)):
    return [math.hypot(f[0] - takeoff[0], f[1] - takeoff[1]) for f in found]


class Choosing(unittest.TestCase):
    def test_six_in_the_ring_apart_and_the_same_every_time(self):
        found = people.choose("somewhere", (30.0, -20.0), FLAT, LAND)
        self.assertEqual(len(found), 6)
        self.assertTrue(all(people.NEAREST <= d <= people.FARTHEST for d in gaps(found, (30.0, -20.0))))
        for i, a in enumerate(found):
            for b in found[i + 1:]:
                self.assertGreaterEqual(math.hypot(a[0] - b[0], a[1] - b[1]), people.APART)
        self.assertEqual(found, people.choose("somewhere", (30.0, -20.0), FLAT, LAND))

    def test_each_place_has_its_own(self):
        self.assertNotEqual(people.choose("tokyo", (0, 0), FLAT, LAND), people.choose("london", (0, 0), FLAT, LAND))

    def test_at_the_ground_height(self):
        slope = lambda e, n: 0.02 * e + 0.01 * n + 3.0          # noqa: E731  gentle enough to stand on
        for e, n, z, sea, _ in people.choose("hill", (0, 0), slope, lambda e, n: slope(e, n) + 10):
            self.assertAlmostEqual(z, slope(e, n))
            self.assertAlmostEqual(sea, z + 10)

    def test_never_in_the_sea(self):
        coast = lambda e, n: 0.0 if e > 0 else 4.0              # noqa: E731  the sea east of the take-off spot
        found = people.choose("coast", (0, 0), FLAT, coast)
        self.assertEqual(len(found), 6)
        self.assertTrue(all(f[0] <= 0 for f in found))

    def test_never_on_steep_ground_or_off_the_built_ground(self):
        cliffs = lambda e, n: None if n > 0 else (e * 0.5 if e > 0 else 0.0)   # noqa: E731
        for e, n, *_ in people.choose("cliffs", (0, 0), cliffs, LAND):
            self.assertLessEqual(n, 0)
            self.assertLessEqual(e, 2.5)

    def test_out_of_buildings_water_and_trees(self):
        block = [(-300, 40), (300, 40), (300, 300), (-300, 300), (-300, 40)]          # everything 40 m north and on
        lake = Polygon([(-300, -300), (-80, -300), (-80, 300), (-300, 300)])           # everything 80 m west and on
        trees = [(x, y) for x in range(-80, 300, 15) for y in range(-300, -60, 15)]   # a wood to the south
        blocked = people.blocked_area([block], [lake], trees)
        found = people.choose("crowded", (0, 0), FLAT, LAND, blocked)
        self.assertGreater(len(found), 0)
        for e, n, *_ in found:
            here = Point(e, n)
            self.assertGreaterEqual(Polygon(block).distance(here), people.CLEAR["building"])
            self.assertGreaterEqual(lake.distance(here), people.CLEAR["water"])
            self.assertGreaterEqual(min(math.hypot(e - x, n - y) for x, y in trees), people.CLEAR["tree"])

    def test_no_room_means_fewer(self):
        everywhere = Polygon([(-1000, -1000), (1000, -1000), (1000, 1000), (-1000, 1000)])
        self.assertEqual(people.choose("full", (0, 0), FLAT, LAND, everywhere), [])


def stl(path, triangles):
    """A binary STL file, as trimesh writes the built ground."""
    with open(path, "wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(triangles)))
        for t in triangles:
            f.write(struct.pack("<12fH", 0, 0, 1, *[c for corner in t for c in corner], 0))


class Mesh(unittest.TestCase):
    def test_height_inside_a_triangle_and_none_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "models" / "fake_place" / "ground"
            folder.mkdir(parents=True)
            # a 10 m square split along its diagonal, rising 1 m per 10 m east
            stl(folder / "solid.stl", [[(0, 0, 0), (10, 0, 1), (10, 10, 1)], [(0, 0, 0), (10, 10, 1), (0, 10, 0)]])
            with mock.patch.object(people.build_real_world, "GZ", Path(tmp)):
                mesh = people.MeshGround.load("fake")
        self.assertAlmostEqual(mesh.z(5.0, 2.0), 0.5, places=5)
        self.assertAlmostEqual(mesh.z(2.0, 8.0), 0.2, places=5)
        self.assertIsNone(mesh.z(11.0, 5.0))
        self.assertIsNone(people.MeshGround.load("no_such_place"))


class KeptMap(unittest.TestCase):
    def test_reads_what_the_build_kept_and_never_goes_online(self):
        brw = people.build_real_world
        flat = geo.Flat(57.0, -2.0)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(brw, "CACHE", Path(tmp)), \
                mock.patch.object(brw.urllib.request, "urlopen", side_effect=AssertionError("went online")):
            self.assertIsNone(brw.kept_map_answer("never asked"))
            asked = []
            brw.water_and_trees(brw.world_bounds(flat), flat, brw.box(-695, -695, 695, 695), ask=lambda q: asked.append(q))
            lat, lon = flat.latlon(0.0, 100.0)
            tree = {"type": "node", "lat": lat, "lon": lon}
            (Path(tmp) / hashlib.sha1(brw.map_key(asked[1])).hexdigest()).write_text(json.dumps({"elements": [tree]}))
            water, trees = brw.water_and_trees(brw.world_bounds(flat), flat, brw.box(-695, -695, 695, 695),
                                               ask=brw.kept_map_answer)
        self.assertEqual(water, [])
        self.assertEqual(len(trees), 1)
        self.assertAlmostEqual(trees[0][1], 100.0, places=3)


class Saving(unittest.TestCase):
    def test_make_saves_and_positions_reads_back(self):
        line = np.arange(-1000.0, 1000.1, 50.0)
        heights = ground.Ground(np.full((len(line), len(line)), 7.0), step=50, outer=1000)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(people, "HERE", Path(tmp)), \
                mock.patch.object(people.geo, "centre_of", lambda place: geo.Flat(57.0, -2.0)), \
                mock.patch.object(people.ground.Ground, "load", lambda name: heights), \
                mock.patch.object(people.MeshGround, "load", lambda place: None), \
                mock.patch.object(people, "map_data", lambda place, flat: ([], [], [])):
            (Path(tmp) / "fake_start_pose.txt").write_text("10.0,-5.0,0.40,0,0,0\n")
            crowd = people.positions("fake")
            saved = json.loads((Path(tmp) / "people_fake.json").read_text())
            self.assertEqual(saved["people"], crowd)
            self.assertEqual(people.positions("fake"), crowd)
        self.assertEqual(len(crowd), 6)
        self.assertEqual((crowd[0]["kind"], crowd[0]["pose"]), ("standing_person", "lying"))   # always a casualty
        flat = geo.Flat(57.0, -2.0)
        for p in crowd:
            self.assertEqual(set(p), {"id", "kind", "pose", "lat", "lon", "east", "north", "ground", "z", "yaw", "distance"})
            e, n = flat.metres(p["lat"], p["lon"])
            self.assertAlmostEqual(e, p["east"], delta=0.05)
            self.assertAlmostEqual(n, p["north"], delta=0.05)
            self.assertEqual((p["ground"], p["z"]), (7.0, 0.0))                # 7 m above the sea; the centre is 0
            self.assertTrue(60 <= math.hypot(p["east"] - 10, p["north"] + 5) <= 250)
            self.assertTrue((people_spawn.MODELS / p["kind"] / "model.sdf").exists())


class Spawning(unittest.TestCase):
    def test_lying_person_is_centred_on_its_spot_and_above_the_ground(self):
        x, y, z, roll, pitch, yaw = map(float, people_spawn.pose_of(
            {"east": 100.0, "north": 50.0, "z": 2.0, "yaw": 90.0, "pose": "lying"}).split())
        self.assertAlmostEqual(roll, -math.pi / 2, places=5)
        self.assertAlmostEqual(z, 2.0 + people_spawn.LYING_LIFT)
        # facing north (yaw 90): its body runs along -east from the feet, so the feet are put half a body east
        self.assertAlmostEqual(x, 100.0 + people_spawn.LYING_HALF, places=3)
        self.assertAlmostEqual(y, 50.0, places=3)

    def test_standing_person_stands_on_its_spot(self):
        self.assertEqual(people_spawn.pose_of({"east": 1.0, "north": 2.0, "z": -0.5, "yaw": 0.0, "pose": "standing"}),
                         "1.000 2.000 -0.500 0.000000 0 0.000000")

    def test_one_static_model_holding_everyone(self):
        crowd = [{"id": f"person_{k}", "kind": kind, "pose": "standing", "east": k, "north": 0.0, "z": 0.0, "yaw": 0.0}
                 for k, kind in enumerate(["standing_person", "casual_female", "rescue_randy_sitting"], 1)]
        model = ET.fromstring(people_spawn.sdf_for(crowd).split("?>", 1)[1]).find("model")
        self.assertEqual(model.get("name"), "people")
        self.assertEqual(model.findtext("static"), "true")
        includes = model.findall("include")
        self.assertEqual([i.findtext("name") for i in includes], ["person_1", "person_2", "person_3"])
        self.assertTrue(all(Path(i.findtext("uri")).is_dir() for i in includes))


if __name__ == "__main__":
    unittest.main()
