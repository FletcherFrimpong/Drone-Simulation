"""map_objects.py: what the command view may send to the phones, and what both sides list."""
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import map_objects  # noqa: E402


def marker(uid="cmd.m1", kind="b-m-p-s-m", lat=35.68, lon=139.76):
    return (f'<event version="2.0" uid="{uid}" type="{kind}" how="h-g-i-g-o" time="2026-12-27T00:00:00Z" '
            f'start="2026-12-27T00:00:00Z" stale="2026-12-28T00:00:00Z"><point lat="{lat}" lon="{lon}" hae="0" ce="9" le="9"/>'
            f'<detail><contact callsign="LZ"/></detail></event>')


class Check(unittest.TestCase):
    def test_a_marker_shape_and_route_are_accepted(self):
        for kind in ("b-m-p-s-m", "u-d-c-c", "u-d-f", "b-m-r", "a-u-G"):
            self.assertEqual(map_objects.check(marker(kind=kind))[1], kind)

    def test_only_our_own_uids_and_map_types(self):
        for bad in (marker(uid="aberdeen-sim-x500"), marker(uid="phone-1"), marker(kind="b-t-f"), marker(kind="t-x-d-d"),
                    marker(kind="b-a-o-tbl"), marker(lat=95), '<!DOCTYPE x>' + marker(), "<event", "", None):
            with self.assertRaises(map_objects.Refused):
                map_objects.check(bad)

    def test_the_delete_names_the_object(self):
        ev = ET.fromstring(map_objects.delete_event("cmd.m1", 1798300000.0))
        self.assertEqual((ev.get("type"), ev.find("detail/link").get("uid")), ("t-x-d-d", "cmd.m1"))


class Listing(unittest.TestCase):
    def test_both_sides_without_phone_positions_or_chat(self):
        raw = {"phone-1": marker(uid="phone-1", kind="a-f-G-U-C"), "pm": marker(uid="pm"),
               "chat": marker(uid="chat", kind="b-t-f")}
        mine = {"cmd.m1": (marker(), "Kwaw", 1.0)}
        got = {o["uid"]: o["by"] for o in map_objects.listing(raw, mine)}
        self.assertEqual(got, {"pm": "phone", "cmd.m1": "Kwaw"})


if __name__ == "__main__":
    unittest.main()
