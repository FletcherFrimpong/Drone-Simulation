"""Quick checks that the pieces still work after a change. No simulator and no internet needed.

    .venv/bin/python -m unittest discover tests
"""
import functools
import hashlib
import json
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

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
        self.assertAlmostEqual(f, 0.0)                                       # forward (further south): stopped
        self.assertAlmostEqual(r, 0.0)
        f, r = steer.keep_inside(-1.0, 0.0, out)
        self.assertAlmostEqual(f, -1.0)                                       # back (north, inwards): allowed
        self.assertAlmostEqual(r, 0.0)
        f, r = steer.keep_inside(0.0, 1.0, out)
        self.assertAlmostEqual(f, 0.0)                                        # sideways along the edge: allowed
        self.assertAlmostEqual(r, 1.0)
        f, r = steer.keep_inside(1.0, 0.0, dict(east=0.0, north=0.0, heading=180.0))
        self.assertAlmostEqual(f, 1.0)                                            # in the middle: untouched


class Survey(dict):
    """A survey record seen standing, with a wall colour: one buildings.py uses."""
    def __init__(self, **more):
        super().__init__(id=1, seen=True, standing="yes", confidence="high", wall=[150, 84, 62], **more)


class WallHeight(unittest.TestCase):
    """front_wall_size() (the size a painted wall picture must be) agrees with the wall the builder puts up."""
    CASES = [  # (tags, area in square metres, survey record)
        ({"building": "house"}, 80, Survey(storeys=3, height_m=9.0, roof="flat")),
        ({"building": "house"}, 80, Survey(storeys=2, roof="gabled")),
        ({"building": "house"}, 80, Survey(storeys=2)),                      # roof not seen: the map's guess stands
        ({"building": "yes"}, 120, Survey()),                                # no storeys: the map's default
        ({"building": "apartments", "building:levels": "5"}, 400, Survey(roof="hipped")),
        ({"building": "yes"}, 1500, Survey(roof="gabled", storeys=1)),      # too big for a pitched roof
        ({"building": "retail"}, 900, Survey(storeys=1, height_m=6.0)),      # a shop keeps the map's size
        ({"name": "Asda", "building": "retail"}, 7000, Survey(roof="flat")),  # a painted shop front
        ({"building": "house"}, 80, Survey(storeys="three", height_m=None)),
        ({"building": "house"}, 80, {"id": 1, "seen": False, "storeys": 4}),  # not usable: the map alone
    ]

    def test_the_wall_size_agrees_with_the_builder(self):
        place = buildings.load_place(None)
        for tags, area, rec in self.CASES:
            poly = box(0, 0, area / 10, 10)
            builder = buildings.Builder(lambda e, n: np.zeros(np.shape(e)), 0.0, None, {}, place)
            p = builder.plan({"id": 1}, tags, buildings.tidy_record(rec), poly, zlib.crc32(b"1"), -1.0, 0.0)
            made = (buildings.wall_top(p.height, p.pitched), not p.pitched)
            self.assertEqual(buildings.front_wall_size(1, tags, rec, poly.area, place), made, (tags, area, rec))

    def test_a_flat_roof_adds_the_parapet(self):
        tall, flat = buildings.front_wall_size(1, {"building": "house"}, Survey(height_m=9.0, roof="flat"), 80, buildings.load_place(None))
        self.assertTrue(flat)
        self.assertAlmostEqual(tall, 9.0 + buildings.PARAPET)


class PaintedWalls(unittest.TestCase):
    def test_a_picture_without_its_notes_is_left_out(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(buildings, "AI_WALLS", Path(folder)):
            (Path(folder) / "1.jpg").write_bytes(b"")
            poly = box(0, 0, 10, 8)
            ring = np.asarray(poly.exterior.coords)
            outline = {"id": 1, "tags": {"building": "house"}, "e": ring[:, 0], "n": ring[:, 1], "poly": poly}
            photo = lambda e, n: np.column_stack([np.asarray(e) / 100 + 0.5, np.asarray(n) / 100 + 0.5])
            with mock.patch("builtins.print"):
                _, _, solids, counts = buildings.make([outline], lambda e, n: np.zeros(np.shape(e)), 0.0, photo,
                                                      {"buildings": {"1": Survey(roof="flat")}}, buildings.load_place(None))
        self.assertNotIn("painted walls", counts)
        self.assertEqual(len(solids), 1)


class MapCache(unittest.TestCase):
    """A map answer is kept under the question alone, so it is found again whichever server gave it."""

    def test_both_servers_file_it_alike(self):
        import build_real_world as brw
        keys = []

        def get(url, data, key=None, **_):
            keys.append(key)
            if len(keys) == 1:
                raise OSError("busy")                 # the first server is busy: the second answers
            return json.dumps({"elements": [1]}).encode()
        with mock.patch.object(brw, "get", get), mock.patch.object(brw.time, "sleep"), mock.patch("builtins.print"):
            self.assertEqual(brw.ask_map("[out:json];way(1);"), [1])
        self.assertEqual(len(keys), 2)
        self.assertEqual(keys[0], keys[1])

    def test_an_older_copy_is_still_read(self):
        import build_real_world as brw
        query = "[out:json];way(2);"
        data = brw.urllib.parse.urlencode({"data": query}).encode()
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(brw, "CACHE", Path(folder)), \
                mock.patch.object(brw.urllib.request, "urlopen", side_effect=AssertionError("no downloads in tests")):
            (Path(folder) / hashlib.sha1(brw.MAP_SERVERS[0].encode() + data).hexdigest()).write_text(json.dumps({"elements": [7]}))
            self.assertEqual(brw.ask_map(query), [7])


class Message:
    """A stand-in for a pymavlink message."""
    def __init__(self, kind, system=1, component=1, **fields):
        self.kind, self.src = kind, (system, component)
        self.__dict__.update(fields)

    def get_type(self):
        return self.kind

    def get_srcSystem(self):
        return self.src[0]

    def get_srcComponent(self):
        return self.src[1]


class Link:
    """A stand-in for a MAVLink connection that hands out the given messages, then nothing."""
    def __init__(self, messages):
        self.messages, self.target_system, self.target_component = list(messages), 1, 1

    def recv_match(self, type=None, blocking=True, timeout=None):
        while self.messages:
            m = self.messages.pop(0)
            if type is None or m.get_type() == type:
                return m
        return None


class Heartbeats(unittest.TestCase):
    """drone.py reads the autopilot's own heartbeat, not steer.py's ground station's or another component's."""

    def setUp(self):
        import drone
        from pymavlink import mavutil
        self.drone, self.mav = drone, mavutil.mavlink
        armed = self.mav.MAV_MODE_FLAG_SAFETY_ARMED | self.mav.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED
        self.flying = Message("HEARTBEAT", type=self.mav.MAV_TYPE_QUADROTOR, autopilot=self.mav.MAV_AUTOPILOT_PX4, base_mode=armed,
                              custom_mode=4 << 16 | 3 << 24, system_status=4)
        self.ground_station = Message("HEARTBEAT", 255, 0, type=self.mav.MAV_TYPE_GCS, autopilot=self.mav.MAV_AUTOPILOT_INVALID,
                                      base_mode=0, custom_mode=0, system_status=0)
        self.camera = Message("HEARTBEAT", 1, 100, type=self.mav.MAV_TYPE_CAMERA, autopilot=self.mav.MAV_AUTOPILOT_INVALID,
                              base_mode=0, custom_mode=0, system_status=0)

    def test_read_keeps_the_autopilots(self):
        seen = self.drone.read(Link([self.flying, self.ground_station, self.camera]), seconds=0.05)
        self.assertIs(seen["HEARTBEAT"], self.flying)

    def test_status_says_flying(self):
        quick = functools.partial(self.drone.read, seconds=0.05)
        with mock.patch.object(self.drone, "read", quick):
            self.assertIn("motors running", self.drone.describe(Link([self.flying, self.ground_station, self.camera])))

    def test_connect_waits_for_the_autopilot(self):
        link = Link([self.ground_station, self.camera, Message("HEARTBEAT", 1, 1, type=self.mav.MAV_TYPE_QUADROTOR,
                                                               autopilot=self.mav.MAV_AUTOPILOT_PX4, base_mode=0, custom_mode=0, system_status=3)])
        link.target_system = link.target_component = 0
        with mock.patch.object(self.drone.mavutil, "mavlink_connection", return_value=link):
            self.assertIs(self.drone.connect(), link)
        self.assertEqual((link.target_system, link.target_component), (1, 1))

    def test_a_position_from_another_system_is_ignored(self):
        other = Message("GLOBAL_POSITION_INT", 2, 1, lat=0, lon=0, relative_alt=0, alt=0)
        mine = Message("GLOBAL_POSITION_INT", 1, 1, lat=int(57.1553e7), lon=int(-2.078e7), relative_alt=30000, alt=40000)
        with mock.patch.object(self.drone, "HERE_MAP", self.drone.geo.centre_of("aberdeen")):   # whatever place is flown now
            east, north, rel, _ = self.drone.place(Link([other, mine]))
        self.assertAlmostEqual(rel, 30.0)
        self.assertLess(abs(east) + abs(north), 1.0)


if __name__ == "__main__":
    unittest.main()
