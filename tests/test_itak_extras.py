"""The iTAK extras: the camera's real view cone and where it is looking, a phone's emergency beacon, and a find
confirmed or dismissed by recolouring its marker on the phone."""
import math
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))
import finds  # noqa: E402
import picture  # noqa: E402
import tak_shapes  # noqa: E402
from test_tak_finds import NOW, detections, feet, frame, hub  # noqa: E402

TEL = {"lat": 35.68, "lon": 139.76, "amsl": 40.0, "height": 20.0, "clear": 20.0, "heading": 90.0, "in_air": True}


class Camera(unittest.TestCase):
    def test_the_cone_is_the_real_camera(self):
        s = ET.fromstring(f"<d>{tak_shapes.camera_cone(TEL)}</d>").find("sensor")
        self.assertEqual(int(s.get("azimuth")), 90)
        self.assertAlmostEqual(float(s.get("fov")), 69, delta=1)
        self.assertEqual(int(s.get("elevation")), -45)
        self.assertGreaterEqual(float(s.get("range")), 20 / math.sin(math.radians(45)))

    def test_the_spot_looked_at_is_ahead_by_the_height_and_linked_to_the_drone(self):
        ev = ET.fromstring(tak_shapes.looking_at(TEL, "drone0", "X500", NOW, geoid=36.0))
        self.assertEqual(ev.get("type"), "b-m-p-s-p-i")
        self.assertEqual(ev.find("detail/link").get("uid"), "drone0")
        p = ev.find("point")
        east = (float(p.get("lon")) - TEL["lon"]) * 111_320 * math.cos(math.radians(TEL["lat"]))
        self.assertAlmostEqual(east, 20.0, delta=0.5)                      # 45 degrees down: as far ahead as high
        self.assertAlmostEqual(float(p.get("hae")), 40.0 - 20.0 + 36.0, places=1)

    def test_nothing_on_the_ground(self):
        self.assertIsNone(tak_shapes.looking_at({**TEL, "in_air": False}, "d", "X", NOW, 0))
        self.assertEqual(tak_shapes.camera_cone({}), "")


def beacon(kind="b-a-o-tbl", cancel=False):
    flag = ' cancel="true"' if cancel else ""
    em = f'<emergency type="911 Alert"{flag}>Kwaw</emergency>'
    return (f'<event version="2.0" uid="phone-1-9-1-1" type="{kind}" how="h-e" time="{picture.stamp(NOW)}" '
            f'start="{picture.stamp(NOW)}" stale="{picture.stamp(NOW + 10)}"><point lat="57.1" lon="-2.08" hae="0" '
            f'ce="9" le="9"/><detail><link uid="phone-1" type="a-f-G-U-C" relation="p-p"/>{em}</detail></event>')


class Emergency(unittest.TestCase):
    def test_a_911_beacon_is_read(self):
        a = picture.emergency(beacon())
        self.assertEqual((a["kind"], a["who"], a["phone"], a["cancel"]), ("911 ALERT", "Kwaw", "phone-1", False))

    def test_a_cancel_is_read(self):
        self.assertTrue(picture.emergency(beacon("b-a-o-can", cancel=True))["cancel"])
        self.assertIsNone(picture.emergency(beacon("b-m-p-s-m")))

    def test_the_hub_keeps_it_for_the_cockpit_until_cancelled(self):
        import asyncio
        p = picture.Picture(50.3)
        asyncio.run(p.raise_alarm(picture.emergency(beacon()), "Kwaw"))
        self.assertIn("phone-1", p.alerts)
        asyncio.run(p.raise_alarm(picture.emergency(beacon("b-a-o-can", cancel=True)), "Kwaw"))
        self.assertEqual(p.alerts, {})


def recoloured(marker, argb):
    return re.sub(r'<color argb="-?\d+"/>', f'<color argb="{argb}"/>', marker)


class Recolour(unittest.TestCase):
    def setUp(self):
        self.h = hub()
        out = self.h.update(detections(frame(NOW, [feet(320, 180)]), frame(NOW + 0.5, [feet(321, 180)])), NOW + 1, geoid=40.0)
        self.marker = out[0]

    def test_red_confirms(self):
        out = self.h.edited(recoloured(self.marker, tak_shapes.argb(255, 255, 0, 0)), "Kwaw", NOW + 5)
        self.assertTrue(out)
        self.assertEqual(self.h.book.get(1).state, finds.CONFIRMED)

    def test_white_is_a_false_alarm(self):
        self.h.edited(recoloured(self.marker, tak_shapes.argb(255, 255, 255, 255)), "Kwaw", NOW + 5)
        self.assertEqual(self.h.book.get(1).state, finds.FALSE)

    def test_unchanged_or_not_allowed_does_nothing(self):
        self.assertIsNone(self.h.edited(self.marker, "Kwaw", NOW + 5))                 # still yellow
        self.assertEqual(self.h.edited(recoloured(self.marker, tak_shapes.argb(255, 255, 0, 0)), "Stranger", NOW + 5), [])
        self.assertEqual(self.h.book.get(1).state, finds.POSSIBLE)


if __name__ == "__main__":
    unittest.main()
