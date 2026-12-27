"""Checks for picture.py, the team picture shared with TAK apps. No simulator, phone or network needed.

    .venv/bin/python -m unittest discover tests
"""
import asyncio
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import picture  # noqa: E402

NOW = 1798300000.0          # a fixed moment, so the tests do not depend on the clock
TEL = {"lat": 57.1553, "lon": -2.078, "amsl": 37.6, "height": 30.0, "heading": 370.0, "speed": 4.25,
       "mode": "Position", "in_air": True, "battery": 81}


def phone(uid="phone-1", callsign="Kwaw", lat=57.156, lon=-2.08, stale=NOW + 30, kind="a-f-G-U-C"):
    return (f'<event version="2.0" uid="{uid}" type="{kind}" how="h-e" time="{picture.stamp(NOW)}" '
            f'start="{picture.stamp(NOW)}" stale="{picture.stamp(stale)}">'
            f'<point lat="{lat}" lon="{lon}" hae="60.1" ce="9999999" le="9999999"/>'
            f'<detail><contact callsign="{callsign}"/><__group name="Cyan" role="Team Member"/></detail></event>')


class DroneEvent(unittest.TestCase):
    def test_the_drone_is_one_well_formed_event_at_ellipsoid_height(self):
        xml = picture.drone_event(TEL, NOW, geoid=50.3)
        ev = ET.fromstring(xml)
        self.assertEqual(ev.get("uid"), picture.DRONE_UID)
        self.assertEqual(ev.get("type"), "a-f-A-M-H-Q")
        point = ev.find("point")
        self.assertAlmostEqual(float(point.get("hae")), 37.6 + 50.3, places=1)    # sea level + geoid
        self.assertAlmostEqual(float(point.get("lat")), 57.1553, places=6)
        track = ev.find("detail/track")
        self.assertAlmostEqual(float(track.get("course")), 10.0)                    # 370° written as 10°
        self.assertAlmostEqual(float(track.get("speed")), 4.25)
        self.assertEqual(ev.find("detail/contact").get("callsign"), "X500 (sim)")

    def test_it_goes_stale_soon_so_a_lost_drone_does_not_linger(self):
        ev = ET.fromstring(picture.drone_event(TEL, NOW, geoid=50.3))
        self.assertAlmostEqual(picture.parse_time(ev.get("stale")) - picture.parse_time(ev.get("time")),
                               picture.DRONE_STALE, places=1)

    def test_no_position_means_no_event(self):
        self.assertIsNone(picture.drone_event(None, NOW, 50.3))
        self.assertIsNone(picture.drone_event({"lat": 57.1}, NOW, 50.3))

    def test_the_place_file_gives_aberdeens_geoid(self):
        self.assertAlmostEqual(picture.geoid_height("aberdeen"), 50.3, places=1)


class FromPhones(unittest.TestCase):
    def test_a_phone_report_becomes_a_person_on_the_map(self):
        e = picture.entity_from(phone(), NOW)
        self.assertEqual((e["uid"], e["callsign"], e["team"]), ("phone-1", "Kwaw", "Cyan"))
        self.assertTrue(e["person"])
        self.assertAlmostEqual(e["stale"], NOW + 30, places=1)

    def test_pings_rubbish_and_doctypes_are_ignored(self):
        self.assertIsNone(picture.entity_from(phone(kind="t-x-c-t"), NOW))
        self.assertIsNone(picture.entity_from("<event><point", NOW))
        self.assertIsNone(picture.entity_from('<!DOCTYPE x [<!ENTITY a "aaaa">]>' + phone(), NOW))
        self.assertIsNone(picture.entity_from(phone(lat=0, lon=0), NOW))
        self.assertIsNone(picture.entity_from(phone(lat=123), NOW))

    def test_a_phone_cannot_speak_for_our_drone(self):
        p = picture.Picture(50.3)
        self.assertFalse(p.keep(picture.entity_from(phone(uid=picture.DRONE_UID), NOW)))
        self.assertEqual(p.entities, {})

    def test_stale_entries_drop_off_the_map(self):
        p = picture.Picture(50.3)
        p.keep(picture.entity_from(phone(uid="a", stale=NOW + 5), NOW))
        p.keep(picture.entity_from(phone(uid="b", callsign="Ama", stale=NOW + 50), NOW))
        self.assertEqual([e["uid"] for e in p.listing(NOW + 10)], ["b"])


class Stream(unittest.TestCase):
    def test_events_are_cut_from_a_stream_that_arrives_in_pieces(self):
        two = (phone(uid="a") + phone(uid="b")).encode()
        events, rest = picture.split_events(two[:-20])
        self.assertEqual(len(events), 1)
        events, rest = picture.split_events(rest + two[-20:])
        self.assertEqual(len(events), 1)
        self.assertEqual(rest, b"")

    def test_the_hub_passes_a_phone_report_to_the_others_but_not_back(self):
        async def run():
            p = picture.Picture(50.3)
            server = await asyncio.start_server(p.client, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            r1, w1 = await asyncio.open_connection("127.0.0.1", port)
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            await asyncio.sleep(0.1)
            w1.write(phone(uid="phone-1").encode())
            await w1.drain()
            got = await asyncio.wait_for(r2.read(4096), 2)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(r1.read(4096), 0.3)
            for w in (w1, w2):
                w.close()
            server.close()
            return got, p
        got, p = asyncio.run(run())
        self.assertIn(b'uid="phone-1"', got)
        self.assertIn("phone-1", p.entities)


if __name__ == "__main__":
    unittest.main()
