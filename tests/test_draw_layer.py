"""draw_layer.js: the CoT it writes for markers, circles, areas, lines and range & bearing lines (each must pass
map_objects.check, the hub's gate), MGRS and UTM, distance and bearing. Run with node (skipped without it)."""
import json
import math
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import map_objects  # noqa: E402

JS = Path(__file__).resolve().parent.parent / "draw_layer.js"
NODE = shutil.which("node")
NOW = 1798300000


def run(expr):
    code = f"const D = require({json.dumps(str(JS))}); process.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", code], capture_output=True, text=True, check=True, timeout=20).stdout)


SAMPLES = f"""{{
  marker: D.markerCot({{uid: 'cmd.mk.a1', lat: 57.15, lon: -2.09, name: 'Clue <bag> & "boot"', kind: 'clue', colour: '#ff0000',
                        remarks: 'red rucksack', now: {NOW}}}),
  person: D.markerCot({{uid: 'cmd.mk.a2', lat: 57.15, lon: -2.09, name: 'Missing walker', kind: 'person', now: {NOW}}}),
  hazard: D.markerCot({{uid: 'cmd.mk.a3', lat: 57.15, lon: -2.09, name: 'Cliff', kind: 'hazard', now: {NOW}}}),
  circle: D.circleCot({{uid: 'cmd.ci.b1', lat: 57.15, lon: -2.09, radius: 150, name: 'Last seen', colour: '#ff9d3b', now: {NOW}}}),
  area: D.polyCot({{uid: 'cmd.ar.c1', pts: [{{lat: 57.15, lng: -2.09}}, {{lat: 57.151, lng: -2.09}}, {{lat: 57.151, lng: -2.088}}],
                    closed: true, name: 'Sector A', now: {NOW}}}),
  line: D.polyCot({{uid: 'cmd.ln.d1', pts: [{{lat: 57.15, lng: -2.09}}, {{lat: 57.151, lng: -2.09}}], closed: false, name: 'Path', now: {NOW}}}),
  rb: D.rangeBearingCot({{uid: 'cmd.rb.e1', a: {{lat: 57.15, lng: -2.09}}, b: {{lat: 57.16, lng: -2.09}}, name: 'R&B', now: {NOW}}}),
}}"""


@unittest.skipUnless(NODE, "node is not installed")
class Cot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.xml = run(SAMPLES)

    def ev(self, name):
        return ET.fromstring(self.xml[name])

    def test_every_object_passes_the_hubs_check(self):
        want = {"marker": "b-m-p-s-m", "person": "a-n-G", "hazard": "a-h-G", "circle": "u-d-c-c", "area": "u-d-f",
                "line": "u-d-f", "rb": "u-rb-a"}
        for name, kind in want.items():
            uid, got, _ = map_objects.check(self.xml[name])
            self.assertEqual(got, kind, name)
            self.assertTrue(uid.startswith("cmd."))

    def test_marker_names_colours_and_escapes(self):
        ev = self.ev("marker")
        d = ev.find("detail")
        self.assertEqual(d.find("contact").get("callsign"), 'Clue <bag> & "boot"')
        self.assertEqual(d.find("color").get("argb"), "-65536")
        self.assertEqual(d.find("usericon").get("iconsetpath"), "COT_MAPPING_SPOTMAP/b-m-p-s-m/-65536")
        self.assertEqual(d.find("remarks").text, "red rucksack")
        self.assertIsNotNone(d.find("archive"))
        self.assertEqual(ev.get("time"), "2026-12-26T15:46:40.000Z")
        self.assertEqual(ev.get("stale"), "2026-12-27T15:46:40.000Z")

    def test_circle_radius_in_metres(self):
        d = self.ev("circle").find("detail")
        e = d.find("shape/ellipse")
        self.assertEqual((float(e.get("major")), float(e.get("minor")), e.get("angle")), (150.0, 150.0, "360"))
        self.assertEqual(d.find("shape/link/Style/LineStyle/color").text, "ff3b9dff")   # KML aabbggrr
        self.assertIsNotNone(d.find("fillColor"))

    def test_area_closes_and_line_does_not(self):
        area = [link.get("point") for link in self.ev("area").iter("link")]
        self.assertEqual(len(area), 4)
        self.assertEqual(area[0], area[-1])
        line = [link.get("point") for link in self.ev("line").iter("link")]
        self.assertEqual(len(line), 2)
        self.assertNotEqual(line[0], line[-1])
        self.assertIsNone(self.ev("line").find("detail/fillColor"))

    def test_range_and_bearing(self):
        ev = self.ev("rb")
        d = ev.find("detail")
        self.assertAlmostEqual(float(d.find("range").get("value")), 1111.95, delta=1)    # 0.01 degree of latitude
        self.assertAlmostEqual(float(d.find("bearing").get("value")) % 360, 0, delta=0.01)
        self.assertEqual((d.find("rangeUnits").get("value"), d.find("bearingUnits").get("value"), d.find("northRef").get("value")),
                         ("1", "0", "1"))
        self.assertEqual(ev.find("point").get("lat"), "57.1500000")

    def test_uids_are_the_command_views(self):
        uids = run("[D.uid('mk'), D.uid('mk'), D.uid('ci')]")
        self.assertEqual(len(set(uids)), 3)
        for u in uids:
            self.assertRegex(u, r"^cmd\.(mk|ci)\.[a-z0-9]{10}$")

    def test_colours_round_trip(self):
        self.assertEqual(run("D.argb('#ff0000')"), -65536)
        self.assertEqual(run("D.argb('#00c8ff', 255)"), -16725761)        # tak_shapes.argb(255, 0, 200, 255)
        self.assertEqual(run("D.argb('#ffffff', 0)"), 16777215)
        self.assertEqual(run("D.fromArgb(-16725761)"), {"hex": "#00c8ff", "alpha": 1})


@unittest.skipUnless(NODE, "node is not installed")
class Mgrs(unittest.TestCase):
    KNOWN = [          # Veness' geodesy test suite (Eiffel Tower, the origin), and pyproj-checked UTM for the rest
        (48.8582, 2.2945, "31U DQ 48251 11932"),
        (0, 0, "31N AA 66021 00000"),
        (-33.8568, 151.2153, "56H LH 34900 52288"),
        (57.1497, -2.0943, "30V WJ 54797 34413"),
        (60.39, 5.32, "32V KN 97230 00510"),               # Norway's wide zone 32
        (78.2232, 15.6267, "33X WG 14278 83355"),          # Svalbard's zone 33
    ]

    def test_known_points(self):
        got = run(json.dumps([[a, b] for a, b, _ in self.KNOWN]) + ".map(([a, b]) => D.mgrs(a, b))")
        self.assertEqual(got, [m for _, _, m in self.KNOWN])

    def test_back_to_lat_lon(self):
        for lat, lon, m in self.KNOWN:
            p = run(f"D.fromMgrs({json.dumps(m)})")
            self.assertAlmostEqual(p["lat"], lat, delta=2e-5, msg=m)
            self.assertAlmostEqual(p["lng"], lon, delta=2e-5, msg=m)
        p = run("D.fromMgrs('31udq4825111932')")                  # no spaces, lower case
        self.assertAlmostEqual(p["lat"], 48.8582, delta=2e-5)
        p = run("D.fromMgrs('31U DQ 482 119')")                   # 100 m: the middle of the square
        self.assertAlmostEqual(p["lat"], 48.8582, delta=1e-3)

    def test_round_trip_across_the_world(self):
        pts = [[lat, lon] for lat in (-79.5, -45.3, -8.1, -0.5, 0.5, 7.9, 33.3, 55.9, 63.9, 71.9, 83.5)
               for lon in (-179.5, -120.2, -3.1, 0.1, 4.5, 10.9, 20.5, 39.9, 179.9)]
        back = run(json.dumps(pts) + ".map(([a, b]) => D.fromMgrs(D.mgrs(a, b)))")
        for (lat, lon), p in zip(pts, back):
            self.assertLess(math.hypot(p["lat"] - lat, (p["lng"] - lon) * math.cos(math.radians(lat))), 3e-5, (lat, lon))

    def test_poles_and_nonsense(self):
        self.assertIsNone(run("D.mgrs(85, 0)"))
        self.assertIsNone(run("D.fromMgrs('hello')"))
        self.assertIsNone(run("D.fromMgrs('31UDQ123')"))          # odd digits

    def test_utm_matches_pyproj(self):
        try:
            from pyproj import Proj
        except ImportError:
            self.skipTest("pyproj is not installed")
        pts = [(48.8582, 2.2945), (-33.8568, 151.2153), (57.1497, -2.0943), (-54.8, -68.3), (35.68, 139.76)]
        got = run(json.dumps(pts) + ".map(([a, b]) => D.toUtm(a, b))")
        for (lat, lon), u in zip(pts, got):
            e, n = Proj(proj="utm", zone=u["zone"], ellps="WGS84", south=lat < 0)(lon, lat)
            self.assertAlmostEqual(u["easting"], e, delta=0.001)
            self.assertAlmostEqual(u["northing"], n, delta=0.001)


@unittest.skipUnless(NODE, "node is not installed")
class Measure(unittest.TestCase):
    def test_distance_and_bearing(self):
        self.assertAlmostEqual(run("D.distance({lat: 0, lng: 0}, {lat: 0, lng: 1})"), 111195, delta=5)
        self.assertAlmostEqual(run("D.bearing({lat: 0, lng: 0}, {lat: 0, lng: 1})"), 90, places=6)
        self.assertAlmostEqual(run("D.bearing({lat: 0, lng: 0}, {lat: -1, lng: 0})"), 180, places=6)
        self.assertAlmostEqual(run("D.bearing({lat: 57, lng: -2}, {lat: 57.001, lng: -2.001})"), 331.5, delta=0.3)
        p = run("D.destination({lat: 57.15, lng: -2.09}, 45, 500)")
        self.assertAlmostEqual(run(f"D.distance({{lat: 57.15, lng: -2.09}}, {json.dumps(p)})"), 500, delta=0.01)

    def test_words(self):
        self.assertEqual(run("[D.say(12.4), D.say(999), D.say(1234), D.say(23456)]"), ["12 m", "999 m", "1.23 km", "23.5 km"])

    def test_go_to_text(self):
        self.assertEqual(run("D.parseWhere(' 57.15, -2.09 ')"), {"lat": 57.15, "lng": -2.09})
        self.assertEqual(run("D.parseWhere('57.15 -2.09')"), {"lat": 57.15, "lng": -2.09})
        self.assertIsNone(run("D.parseWhere('95, 0')"))
        self.assertAlmostEqual(run("D.parseWhere('30V WJ 54797 34413')")["lat"], 57.1497, delta=2e-5)

    def test_circle_as_polygon(self):
        pts = run("D.circlePts({lat: 57.15, lng: -2.09}, 200, 12)")
        self.assertEqual(len(pts), 12)
        for p in pts:
            self.assertAlmostEqual(run(f"D.distance({{lat: 57.15, lng: -2.09}}, {json.dumps(p)})"), 200, delta=0.01)


class Served(unittest.TestCase):
    def test_steer_serves_the_layer_and_the_page_loads_it(self):
        root = Path(__file__).resolve().parent.parent
        self.assertIn('"/draw_layer.js": ("draw_layer.js"', (root / "steer.py").read_text())
        html = (root / "command.html").read_text()
        self.assertLess(html.index('src="/command.js"'), html.index('src="/draw_layer.js"'))


if __name__ == "__main__":
    unittest.main()
