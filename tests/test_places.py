"""Checks for the place picker (places.py, switch_place.py) and the take-off spot finder. No simulator or internet.

    .venv/bin/python -m unittest discover tests
"""
import math
import sys
import unittest
from pathlib import Path

import numpy as np
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).parent.parent))
import build_real_world  # noqa: E402
import geo  # noqa: E402
import places  # noqa: E402
from switch_place import slug_for  # noqa: E402


class Names(unittest.TestCase):
    def test_folder_names(self):
        self.assertEqual(slug_for("São Paulo"), "sao_paulo")
        self.assertEqual(slug_for("New York United States"), "new_york_united_states")
        self.assertEqual(slug_for("Köln, Deutschland!"), "koln_deutschland")
        self.assertEqual(slug_for("東京"), "place")                   # nothing left in plain letters: still a safe name
        self.assertTrue(len(slug_for("a" * 200)) <= 40)


class ReadyList(unittest.TestCase):
    def test_every_city_is_a_real_position_and_aberdeen_is_there(self):
        cities = [c for g in places.ready() for c in g["cities"]]
        self.assertTrue(any(c.get("place") == "aberdeen" for c in cities))
        for c in cities:
            self.assertTrue(-85 <= c["lat"] <= 85 and -180 <= c["lon"] <= 180, c["name"])
            self.assertTrue(c["spot"], c["name"])
        names = [c.get("place") or slug_for(c["name"]) for c in cities]
        self.assertEqual(len(names), len(set(names)))                  # no two cities share a folder


class Search(unittest.TestCase):
    def test_answers_become_places(self):
        found = places.parse([
            {"lat": "48.8584", "lon": "2.2945", "name": "Eiffel Tower", "type": "attraction",
             "address": {"city": "Paris", "country": "France"}},
            {"lat": "not a number", "lon": "0", "name": "Broken"},
            {"lat": "95", "lon": "0", "name": "Off the map"},
            {"lat": "51.5", "lon": "-0.12", "display_name": "London, Greater London, England, United Kingdom",
             "address": {"city": "London", "country": "United Kingdom"}},
        ])
        self.assertEqual([f["name"] for f in found], ["Eiffel Tower", "London"])
        self.assertEqual(found[0]["near"], "Paris")
        self.assertEqual(found[0]["place"], "eiffel_tower_france")
        self.assertEqual(found[1]["near"], "")                          # the city is the place itself
        self.assertEqual(places.parse({"error": "no"}), [])


class Choosing(unittest.TestCase):
    def test_a_new_place_needs_a_position(self):
        with self.assertRaises(places.Refused):
            places.checked({"name": "Nowhere Special", "country": "Atlantis"})
        with self.assertRaises(places.Refused):
            places.checked({"name": "Nowhere Special", "lat": 100, "lon": 0})
        with self.assertRaises(places.Refused):
            places.checked({"name": "Bad", "place": "../etc", "lat": 1, "lon": 1})
        self.assertEqual(places.checked({"name": "Lagos", "country": "Nigeria", "lat": "6.45", "lon": 3.39}),
                         ("lagos_nigeria", "Lagos", "Nigeria", 6.45, 3.39))

    def test_a_known_place_needs_none(self):
        self.assertEqual(places.checked({"name": "Aberdeen", "place": "aberdeen"})[0], "aberdeen")

    def test_no_switch_in_the_air_or_to_here(self):
        with self.assertRaises(places.Refused) as e:
            places.start_switch({"name": "Aberdeen", "place": "aberdeen"}, "london", airborne=True)
        self.assertIn("land first", str(e.exception))
        with self.assertRaises(places.Refused):
            places.start_switch({"name": "Aberdeen", "place": "aberdeen"}, "aberdeen", airborne=False)

    def test_current_place_falls_back_to_aberdeen(self):
        self.assertTrue((geo.PLACES / f"{geo.current_place()}.json").exists())


class Ground(unittest.TestCase):
    def test_building_tops_go_and_hills_stay(self):
        dot = 10.0                                            # metres between points
        x = np.arange(100) * dot
        hill = 40.0 * np.exp(-((x - 500) / 400) ** 2)          # a hill about 800 m across
        heights = np.tile(hill, (100, 1))
        heights[40:46, 20:26] += 35.0                          # a 60 m wide building, 35 m tall, read as ground
        flat = build_real_world.without_roofs(heights, dot)
        self.assertLess(abs(flat[43, 23] - hill[23]), 1.0)     # the building is gone
        self.assertGreater(flat[50, 50], 35.0)                 # the hill's top is still there

class TakeOffSpot(unittest.TestCase):
    def test_finds_open_level_land_away_from_buildings_and_sea(self):
        def ground(e, n):                        # sea west of -50 m east, level land elsewhere
            return np.where(np.asarray(e) < -50, 0.0, 12.0)
        block = {"poly": box(-30, -30, 30, 30)}  # a building over the centre
        start = build_real_world.find_start([block], ground, zero=12.0)
        e, n, h = (float(x) for x in start.split(",")[:3])
        self.assertGreaterEqual(e, -50)
        self.assertFalse(box(-50, -50, 50, 50).contains(box(e - 1, n - 1, e + 1, n + 1)))   # 20 m clear of it
        self.assertAlmostEqual(h, 0.4)

    def test_keeps_off_lakes_above_sea_level(self):
        lake = {"poly": box(-60, -60, 60, 60)}  # a park lake over the centre, 2 m above sea level
        start = build_real_world.find_start([], lambda e, n: 2.0, zero=2.0, water=[lake])
        e, n = (float(x) for x in start.split(",")[:2])
        self.assertGreaterEqual(max(abs(e), abs(n)), 68)            # 8 m clear of the water

    def test_keeps_out_from_under_trees(self):
        start = build_real_world.find_start([], lambda e, n: 5.0, zero=5.0, trees=[(0.0, 0.0), (10.0, 0.0)])
        e, n = (float(x) for x in start.split(",")[:2])
        self.assertGreaterEqual(min(math.hypot(e, n), math.hypot(e - 10, n)), 12)

    def test_none_when_all_is_sea(self):
        self.assertIsNone(build_real_world.find_start([], lambda e, n: 0.0, zero=0.0, reach=50))


if __name__ == "__main__":
    unittest.main()
