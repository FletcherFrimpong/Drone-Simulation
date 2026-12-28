"""Checks for tak_shapes.py, the drone's trail, home, fence, route and sensor cone for TAK maps. No phone or network.

    .venv/bin/python -m unittest discover tests
"""
import sys
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import geo  # noqa: E402
import tak_shapes as ts  # noqa: E402

NOW = 1798300000.0
UID = ts.DRONE_UID


def seconds(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").timestamp() - datetime(1970, 1, 1).timestamp()


def stale_after(ev):
    return seconds(ev.get("stale")) - seconds(ev.get("time"))


def points(ev):
    return [tuple(float(x) for x in link.get("point").split(",")) for link in ev.findall("detail/link") if link.get("point")]


class Colours(unittest.TestCase):
    def test_colours_are_signed_argb_as_android_writes_them(self):
        self.assertEqual(ts.argb(255, 255, 0, 0), -65536)
        self.assertEqual(ts.argb(255, 255, 255, 255), -1)
        self.assertEqual(ts.argb(0x30, 255, 0, 0), 0x30FF0000)
        self.assertEqual(ts.argb(0, 0, 0, 0), 0)


class Home(unittest.TestCase):
    def test_home_is_a_spot_marker_with_a_fixed_id_linked_to_the_drone(self):
        ev = ET.fromstring(ts.home_marker(57.1553, -2.078, 52.0, NOW))
        self.assertEqual((ev.get("uid"), ev.get("type")), (f"{UID}.home", "b-m-p-s-m"))
        self.assertAlmostEqual(float(ev.find("point").get("hae")), 52.0)
        self.assertEqual(ev.find("detail/link").get("uid"), UID)
        self.assertEqual(ev.find("detail/contact").get("callsign"), "X500 home")
        self.assertAlmostEqual(stale_after(ev), ts.HOME_STALE, places=1)
        self.assertIsNone(ev.find("detail/archive"))
        self.assertEqual(ET.fromstring(ts.home_marker(57.0, -2.0, 0, NOW + 5)).get("uid"), ev.get("uid"))


class Fence(unittest.TestCase):
    def test_the_fence_is_a_closed_outline_9900_m_each_way_from_the_centre(self):
        flat = geo.centre_of("aberdeen")
        corners = ts.fence_corners(flat)
        self.assertEqual(len(corners), 4)
        for lat, lon in corners:
            east, north = flat.metres(lat, lon)
            self.assertAlmostEqual(abs(east), 9900, places=3)
            self.assertAlmostEqual(abs(north), 9900, places=3)
        ev = ET.fromstring(ts.fence_polygon(corners, NOW, hae=50.3))
        self.assertEqual((ev.get("uid"), ev.get("type")), (f"{UID}.fence", "u-d-f"))
        pts = points(ev)
        self.assertEqual(len(pts), 5)                            # four corners and the first again, which closes it
        self.assertEqual(pts[0], pts[-1])
        self.assertEqual(int(ev.find("detail/strokeColor").get("value")), ts.FENCE_COLOUR)
        self.assertEqual(int(ev.find("detail/fillColor").get("value")), 0)
        self.assertAlmostEqual(float(ev.find("point").get("lat")), flat.lat0, places=6)   # centred on the place
        self.assertAlmostEqual(stale_after(ev), ts.FENCE_STALE, places=1)


class TrailLine(unittest.TestCase):
    def test_a_trail_is_an_open_line_ending_at_the_newest_point(self):
        line = [(57.15 + i * 0.001, -2.078, 80.0) for i in range(4)]
        ev = ET.fromstring(ts.trail_polyline(line, NOW))
        self.assertEqual((ev.get("uid"), ev.get("type")), (f"{UID}.trail", "u-d-f"))
        self.assertEqual(len(points(ev)), 4)
        self.assertNotEqual(points(ev)[0], points(ev)[-1])
        self.assertAlmostEqual(float(ev.find("point").get("lat")), 57.153, places=6)
        self.assertEqual(int(ev.find("detail/strokeColor").get("value")), ts.TRAIL_COLOUR)
        self.assertIsNone(ev.find("detail/fillColor"))
        self.assertAlmostEqual(stale_after(ev), ts.TRAIL_STALE, places=1)

    def test_too_short_a_trail_is_not_sent(self):
        self.assertIsNone(ts.trail_polyline([], NOW))
        self.assertIsNone(ts.trail_polyline([(57.1, -2.0, 0.0)], NOW))

    def test_a_loop_back_to_the_start_is_not_mistaken_for_a_closed_outline(self):
        loop = [(57.15, -2.078, 80.0), (57.151, -2.078, 80.0), (57.151, -2.077, 80.0), (57.15, -2.078, 80.0)]
        pts = points(ET.fromstring(ts.trail_polyline(loop, NOW)))
        self.assertEqual(len(pts), 3)
        self.assertNotEqual(pts[0][:2], pts[-1][:2])


class TrailKeeping(unittest.TestCase):
    def test_points_closer_than_ten_metres_are_skipped(self):
        trail = ts.Trail()
        for i in range(100):                                    # 1 m steps north: one kept every 10 m or so
            trail.add(57.15 + i / 111_132.0, -2.078, 80.0, NOW + i)
        self.assertEqual(len(trail.points(NOW + 100)), 10)

    def test_old_points_are_forgotten(self):
        trail = ts.Trail(minutes=1)
        trail.add(57.15, -2.078, 80.0, NOW)
        trail.add(57.16, -2.078, 80.0, NOW + 50)
        self.assertEqual(len(trail.points(NOW + 55)), 2)
        self.assertEqual(trail.points(NOW + 70), [(57.16, -2.078, 80.0)])

    def test_it_never_grows_past_its_limit_and_keeps_the_newest(self):
        trail = ts.Trail(minutes=60, most=50)
        for i in range(500):
            trail.add(57.15 + i * 0.001, -2.078, 80.0, NOW + i)
        pts = trail.points(NOW + 500)
        self.assertLessEqual(len(pts), 50)
        self.assertAlmostEqual(pts[-1][0], 57.15 + 499 * 0.001)
        self.assertLess(len(ts.trail_polyline(pts, NOW).encode()), 64 * 1024)

    def test_changed_says_when_there_is_something_new(self):
        trail = ts.Trail()
        trail.add(57.15, -2.078, 80.0, NOW)
        self.assertTrue(trail.changed)
        trail.changed = False
        trail.add(57.15, -2.078, 80.0, NOW + 1)                 # not moved
        self.assertFalse(trail.changed)
        trail.clear()
        self.assertTrue(trail.changed)
        self.assertEqual(trail.points(NOW), [])

    def test_a_full_default_trail_fits_in_one_event(self):
        trail = ts.Trail()
        for i in range(2000):
            trail.add(57.15 + i * 0.0002, -2.078, 80.0, NOW + i * 0.1)
        self.assertLess(len(ts.trail_polyline(trail.points(NOW + 200), NOW).encode()), 64 * 1024)


class Route(unittest.TestCase):
    def test_the_route_is_a_tak_route_with_fixed_waypoint_ids(self):
        wps = [(57.15, -2.078, 80.0), (57.16, -2.07, 80.0)]
        ev = ET.fromstring(ts.route(wps, NOW))
        self.assertEqual((ev.get("uid"), ev.get("type")), (f"{UID}.route", "b-m-r"))
        links = ev.findall("detail/link")
        self.assertEqual([link.get("uid") for link in links], [f"{UID}.route.0", f"{UID}.route.1"])
        self.assertEqual({link.get("type") for link in links}, {"b-m-p-w"})
        self.assertEqual({link.get("relation") for link in links}, {"c"})
        self.assertEqual(links[-1].get("callsign"), "Destination")
        self.assertEqual(int(ev.find("detail/link_attr").get("color")), ts.ROUTE_COLOUR)     # ATAK needs it
        self.assertEqual(len(points(ev)), 2)
        self.assertAlmostEqual(stale_after(ev), ts.ROUTE_STALE, places=1)
        self.assertIsNone(ts.route(wps[:1], NOW))

    def test_the_destination_is_a_waypoint_linked_to_the_drone(self):
        ev = ET.fromstring(ts.destination_marker(57.16, -2.07, 60.0, NOW))
        self.assertEqual((ev.get("uid"), ev.get("type")), (f"{UID}.goto", "b-m-p-w"))
        self.assertEqual(ev.find("detail/link").get("uid"), UID)


class Sensor(unittest.TestCase):
    def test_the_cone_points_the_way_the_drone_faces(self):
        s = ET.fromstring(ts.sensor_detail(370.4, fov=60, range_m=150))
        self.assertEqual(s.tag, "sensor")
        self.assertEqual((s.get("azimuth"), s.get("fov"), s.get("range")), ("10", "60", "150"))
        self.assertEqual(ET.fromstring(ts.sensor_detail(0, range_m=99999)).get("range"), "15000")   # ATAK's cap

    def test_it_fits_inside_a_drone_event(self):
        ev = ET.fromstring(f'<event><detail><contact callsign="X"/>{ts.sensor_detail(90)}</detail></event>')
        self.assertEqual(ev.find("detail/sensor").get("azimuth"), "90")


class Delete(unittest.TestCase):
    def test_delete_names_the_thing_to_remove(self):
        ev = ET.fromstring(ts.delete_event(f"{UID}.trail", NOW))
        self.assertEqual(ev.get("type"), "t-x-d-d")
        self.assertEqual(ev.find("detail/link").get("uid"), f"{UID}.trail")
        self.assertIsNotNone(ev.find("detail/__forcedelete"))
        self.assertNotEqual(ev.get("uid"), f"{UID}.trail")


class Quoting(unittest.TestCase):
    def test_names_with_markup_characters_stay_well_formed(self):
        ev = ET.fromstring(ts.home_marker(57.0, -2.0, 0, NOW, callsign='Tom & "Jerry" <1>'))
        self.assertEqual(ev.find("detail/contact").get("callsign"), 'Tom & "Jerry" <1>')


if __name__ == "__main__":
    unittest.main()
