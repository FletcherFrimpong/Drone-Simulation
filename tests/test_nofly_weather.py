"""nofly.py (zones no task may enter) and weather.py (Go / Hold). No network: weather uses a fake opener."""
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import map_objects  # noqa: E402
import nofly  # noqa: E402
import weather  # noqa: E402

ZONE = {"id": "z1", "name": "Helipad", "polygon": [[35.6800, 139.7580], [35.6800, 139.7590], [35.6790, 139.7590], [35.6790, 139.7580]]}


class Zones(unittest.TestCase):
    def test_a_leg_into_or_across_a_zone_is_refused(self):
        self.assertEqual(nofly.crossing((35.6810, 139.7585), (35.6795, 139.7585), [ZONE])["id"], "z1")    # ends inside
        self.assertEqual(nofly.crossing((35.6810, 139.7585), (35.6780, 139.7585), [ZONE])["id"], "z1")    # passes through
        self.assertIn("Helipad", nofly.refusal((35.6810, 139.7585), (35.6780, 139.7585), [ZONE]))

    def test_a_leg_clear_of_it_or_leaving_it_is_allowed(self):
        self.assertIsNone(nofly.crossing((35.6810, 139.7570), (35.6780, 139.7570), [ZONE]))
        self.assertIsNone(nofly.crossing((35.6795, 139.7585), (35.6810, 139.7585), [ZONE]))     # the way out
        self.assertIsNone(nofly.crossing((35.6810, 139.7570), (35.6780, 139.7570), []))

    def test_too_close_to_the_edge_counts(self):
        just_outside = 35.6800 + 2 / 111320                                 # 2 m north of the edge
        self.assertIsNotNone(nofly.crossing((35.6810, 139.7585), (just_outside, 139.7585), [ZONE]))

    def test_zones_are_kept_and_removed(self):
        f = Path(tempfile.mkdtemp()) / "z.json"
        ok, z = nofly.add("School", ZONE["polygon"], "Kwaw", path=f)
        self.assertTrue(ok)
        self.assertEqual([x["name"] for x in nofly.load(f)], ["School"])
        self.assertFalse(nofly.add("x", ZONE["polygon"][:2], "Kwaw", path=f)[0])
        self.assertTrue(nofly.remove(z["id"], path=f))
        self.assertEqual(nofly.load(f), [])

    def test_the_phones_get_a_closed_red_shape(self):
        xml = nofly.cot(ZONE, 1798300000.0)
        uid, kind, _ = map_objects.check(xml)
        self.assertEqual((uid, kind), ("cmd.nofly.z1", "u-d-f"))
        links = ET.fromstring(xml).findall("detail/link")
        self.assertEqual(links[0].get("point"), links[-1].get("point"))


def opener(current):
    return lambda req, timeout=None: io.BytesIO(json.dumps({"current": current}).encode())


class Weather(unittest.TestCase):
    def setUp(self):
        weather._cache.clear()

    def test_calm_is_go(self):
        w = weather.fetch(35.68, 139.76, opener=opener({"temperature_2m": 12, "wind_speed_10m": 3, "wind_gusts_10m": 5,
                                                         "precipitation": 0, "visibility": 20000, "weather_code": 1}))
        self.assertEqual(weather.go_hold(w)[0], weather.GO)
        self.assertEqual(w["sky"], "mostly clear")

    def test_strong_gusts_or_rain_or_fog_hold(self):
        for current in ({"wind_gusts_10m": 15}, {"precipitation": 2.0}, {"visibility": 400}, {"weather_code": 95}):
            self.assertEqual(weather.go_hold({k: None for k in ("wind", "gust", "rain", "visibility", "temp")} |
                                             {"wind": None, **{"gust": current.get("wind_gusts_10m"), "rain": current.get("precipitation"),
                                                               "visibility": current.get("visibility"), "code": current.get("weather_code")}})[0],
                             weather.HOLD, current)

    def test_breezy_is_caution(self):
        self.assertEqual(weather.go_hold({"wind": 8, "gust": 9})[0], weather.CAUTION)

    def test_no_reading_is_caution_not_go(self):
        w = weather.fetch(1.0, 2.0, opener=lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
        self.assertIn("error", w)
        self.assertEqual(weather.go_hold(w)[0], weather.CAUTION)


if __name__ == "__main__":
    unittest.main()
