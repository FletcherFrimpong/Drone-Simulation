"""Quick checks that the pieces still work after a change. No simulator and no internet needed.

    .venv/bin/python -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path

import numpy as np
from shapely.geometry import box

sys.path.insert(0, str(Path(__file__).parent.parent))
import buildings  # noqa: E402
import geo  # noqa: E402


class Positions(unittest.TestCase):
    def test_there_and_back(self):
        flat = geo.centre_of("aberdeen")
        lat, lon = flat.latlon(-412.5, 633.0)
        east, north = flat.metres(lat, lon)
        self.assertAlmostEqual(east, -412.5, places=6)
        self.assertAlmostEqual(north, 633.0, places=6)

    def test_matches_the_real_earth(self):
        # one degree at Aberdeen on the WGS84 ellipsoid, from standard tables: 111,363 m north, 60,519 m east
        north_m, east_m = geo.metres_per_degree(57.1553)
        self.assertAlmostEqual(north_m, 111363, delta=2)
        self.assertAlmostEqual(east_m, 60519, delta=2)

    def test_equator_is_wider_than_scotland(self):
        self.assertGreater(geo.metres_per_degree(0)[1], geo.metres_per_degree(57)[1] * 1.8)


class Place(unittest.TestCase):
    def setUp(self):
        self.place = buildings.load_place(geo.PLACES / "aberdeen.json")

    def test_colours_are_usable(self):
        board, ink = self.place["signs"]["Asda"]
        self.assertEqual(len(board), 3)
        self.assertIsInstance(self.place["fronts"]["asda"]["wall"], tuple)
        self.assertIsInstance(self.place["not_standing"], set)

    def test_every_rule_names_a_front_that_exists(self):
        for rule in self.place["front_rules"]:
            for key in ("front", "front_if_over"):
                if key in rule:
                    self.assertIn(rule[key], self.place["fronts"])

    def test_every_street_names_a_style_that_exists(self):
        for street, style in self.place["streets"].items():
            self.assertIn(style, buildings.STYLES, street)

    def test_shops_get_their_fronts(self):
        self.assertEqual(buildings.front_spec({"name": "Asda"}, 1, "retail", 7000, self.place), "asda")
        self.assertEqual(buildings.front_spec({"addr:street": "Queens Links Leisure Park"}, 1, "brick", 2000, self.place), "leisure_big")
        self.assertEqual(buildings.front_spec({"addr:street": "Queens Links Leisure Park"}, 1, "brick", 300, self.place), "leisure_unit")
        self.assertIsNone(buildings.front_spec({"name": "A house"}, 1, "granite", 90, self.place))

    def test_a_place_with_no_file_still_works(self):
        self.assertEqual(buildings.load_place(None)["front_rules"], [])


class Building(unittest.TestCase):
    """One 10 m by 8 m house on flat ground, built from the map's tags alone and then from a survey record."""

    def make(self, tags, survey=None):
        poly = box(0, 0, 10, 8)
        ring = np.asarray(poly.exterior.coords)
        outline = {"id": 1, "tags": tags, "e": ring[:, 0], "n": ring[:, 1], "poly": poly}
        flat_ground = lambda e, n: np.zeros(np.shape(e))
        photo = lambda e, n: np.column_stack([np.asarray(e) / 100 + 0.5, np.asarray(n) / 100 + 0.5])
        return buildings.make([outline], flat_ground, 0.0, photo, survey, buildings.load_place(None))

    def test_a_house_has_walls_a_roof_and_a_solid_shape(self):
        soups, pictures, solids, counts = self.make({"building": "house", "building:levels": "2"})
        self.assertEqual(counts, {"harl": 1})
        self.assertIn("roof_photo", soups)
        self.assertTrue(any(name.startswith("harl_") for name in soups))
        self.assertEqual(len(solids), 1)
        for name in soups:
            if name != "roof_photo":
                self.assertIn(name, pictures)                    # every wall material has its picture
        top = max(p[2] for soup in soups.values() for p in soup.p)
        self.assertTrue(5 < top < 12, top)                       # two storeys and a pitched roof

    def test_the_survey_sets_height_colour_and_sign(self):
        seen = {"id": 1, "seen": True, "standing": "yes", "confidence": "high", "storeys": 3, "height_m": 9.0, "wall": [150, 84, 62],
                "wall_material": "brick", "roof": "flat", "windows": "regular", "ground_floor": "shopfront",
                "signs": [{"text": "Corner Shop", "board": [20, 90, 60], "ink": [255, 255, 255], "faces": 180, "where": "above_door", "height_m": 0.8}]}
        soups, pictures, solids, counts = self.make({"building": "house"}, {"buildings": {"1": seen}})
        self.assertTrue(any(name.startswith("look_") for name in soups))
        self.assertTrue(any(name.startswith("sign_") for name in soups))
        top = max(p[2] for soup in soups.values() for p in soup.p)
        self.assertAlmostEqual(top, 9.0 + buildings.Builder.PARAPET, places=3)

    def test_a_building_the_survey_found_gone_is_left_out(self):
        gone = {"id": 1, "seen": True, "standing": "no", "confidence": "high"}
        soups, _, solids, counts = self.make({"building": "house"}, {"buildings": {"1": gone}})
        self.assertEqual(counts, {"not standing": 1})
        self.assertEqual(solids, [])

    def test_bad_survey_numbers_do_not_stop_the_build(self):
        odd = {"id": 1, "seen": True, "standing": "yes", "confidence": "high", "storeys": "three", "height_m": None, "wall": [150, 84, 62],
               "wall_material": ["brick"], "signs": [{"text": "X", "faces": "south"}]}
        soups, _, solids, counts = self.make({"building": "house"}, {"buildings": {"1": odd}})
        self.assertEqual(len(solids), 1)


if __name__ == "__main__":
    unittest.main()


class BatteryLife(unittest.TestCase):
    """The pack drains with flight time and effort, as a 4S 5000 mAh X500 battery would."""

    def minutes_to(self, percent, throttle):
        from battery import Battery
        b, t = Battery(now=0), 0.0
        while b.charge * 100 > percent:
            t += 1
            b.update(True, throttle, now=t)
        return t / 60

    def test_hover_reaches_fly_home_level_in_about_18_minutes(self):
        self.assertAlmostEqual(self.minutes_to(7, 0.74), 18, delta=1.5)

    def test_hard_flying_drains_faster(self):
        self.assertLess(self.minutes_to(50, 0.9), self.minutes_to(50, 0.74))

    def test_no_refill_when_the_motors_stop(self):
        from battery import Battery
        b = Battery(now=0)
        for t in range(1, 301):
            b.update(True, 0.74, now=t)
        before = b.charge
        b.update(False, None, now=302)
        self.assertLessEqual(b.charge, before)


class KeepInside(unittest.TestCase):
    """The edge guard takes away only the part of the sticks that pushes further out past the edge."""
    def test(self):
        import steer
        out = dict(east=0.0, north=-(steer.EDGE_STOP + 5), heading=180.0)       # past the south edge, facing south
        f, r = steer.keep_inside(1.0, 0.0, out)
        self.assertAlmostEqual(f, 0.0); self.assertAlmostEqual(r, 0.0)            # forward (further south): stopped
        f, r = steer.keep_inside(-1.0, 0.0, out)
        self.assertAlmostEqual(f, -1.0); self.assertAlmostEqual(r, 0.0)           # back (north, inwards): allowed
        f, r = steer.keep_inside(0.0, 1.0, out)
        self.assertAlmostEqual(f, 0.0); self.assertAlmostEqual(r, 1.0)            # sideways along the edge: allowed
        f, r = steer.keep_inside(1.0, 0.0, dict(east=0.0, north=0.0, heading=180.0))
        self.assertAlmostEqual(f, 1.0)                                            # in the middle: untouched
