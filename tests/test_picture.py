"""Checks for picture.py, the team picture shared with TAK apps. No simulator, phone or network needed.

    .venv/bin/python -m unittest discover tests
"""
import asyncio
import sys
import unittest
import unittest.mock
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

    def test_times_carry_milliseconds_as_tak_apps_expect(self):
        self.assertEqual(picture.stamp(1798300000.1239), "2026-12-26T15:46:40.123Z")

    def test_no_position_means_no_event(self):
        self.assertIsNone(picture.drone_event(None, NOW, 50.3))
        self.assertIsNone(picture.drone_event({"lat": 57.1}, NOW, 50.3))

    def test_the_place_file_gives_aberdeens_geoid(self):
        self.assertAlmostEqual(picture.geoid_height("aberdeen"), 50.3, places=1)


class Video(unittest.TestCase):
    def test_the_marker_carries_the_feed(self):
        detail = picture.video_detail("192.168.0.32")
        tel = {"lat": 57.15, "lon": -2.08, "amsl": 40.0, "heading": 90, "speed": 3.0, "height": 30, "in_air": True}
        ev = ET.fromstring(picture.drone_event(tel, 1000.0, 50.3, extra=detail))
        video = ev.find("detail/__video")
        self.assertEqual(video.get("url"), "rtsp://192.168.0.32:8554/drone")
        entry = video.find("ConnectionEntry")
        self.assertEqual((entry.get("protocol"), entry.get("address"), entry.get("port"), entry.get("path")),
                         ("rtsp", "192.168.0.32", "8554", "/drone"))

    def test_no_stream_server_means_no_link(self):
        with unittest.mock.patch.object(picture.socket, "create_connection", side_effect=OSError):
            self.assertFalse(picture.video_running())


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

    def test_a_ping_gets_a_pong_and_is_not_passed_on(self):
        async def run():
            p = picture.Picture(50.3)
            server = await asyncio.start_server(p.client, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            r1, w1 = await asyncio.open_connection("127.0.0.1", port)
            r2, w2 = await asyncio.open_connection("127.0.0.1", port)
            await asyncio.sleep(0.1)
            w1.write(phone(uid="phone-1-ping", kind="t-x-c-t").encode())
            await w1.drain()
            got = await asyncio.wait_for(r1.read(4096), 2)
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(r2.read(4096), 0.3)
            for w in (w1, w2):
                w.close()
            server.close()
            return got, p
        got, p = asyncio.run(run())
        self.assertEqual(ET.fromstring(got).get("type"), "t-x-c-t-r")
        self.assertEqual(p.entities, {})


class Encrypted(unittest.TestCase):
    """tak_certs.py's connection file, and picture.py's encrypted port, in a throw-away certs folder."""

    def setUp(self):
        import tempfile
        import tak_certs
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "certs"
        self.certs = tak_certs
        self.patch = unittest.mock.patch.object(tak_certs, "CERTS", self.folder)
        self.patch.start()
        self.zip = tak_certs.make_package("Kwaw", "127.0.0.1")

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def unpack(self):
        import re
        import zipfile
        from cryptography.hazmat.primitives.serialization import pkcs12
        with zipfile.ZipFile(self.zip) as z:
            names = sorted(z.namelist())
            pref = z.read("config.pref").decode()
            password = re.search(r'key="clientPassword"[^>]*>([^<]+)<', pref).group(1).encode()
            client = pkcs12.load_key_and_certificates(z.read("Kwaw.p12"), password)
            trust = pkcs12.load_key_and_certificates(z.read("truststore-root.p12"), password)
        return names, pref, client, trust

    def test_the_connection_file_is_what_itak_expects(self):
        names, pref, client, trust = self.unpack()
        self.assertEqual(names, ["Kwaw.p12", "config.pref", "truststore-root.p12"])
        self.assertIn("127.0.0.1:8089:ssl", pref)
        key, cert, chain = client
        self.assertIsNotNone(key)
        self.assertIn("Kwaw", cert.subject.rfc4514_string())
        self.assertEqual(len(trust[2]), 1)                      # the truststore holds only the team CA
        self.assertIsNone(trust[0])                             # and no private key
        self.assertEqual(oct(self.zip.stat().st_mode & 0o777), "0o600")

    def make_client_files(self):
        """The phone's key and certificate as PEM files, as an ssl client needs them."""
        from cryptography.hazmat.primitives import serialization as s
        _, _, (key, cert, _), _ = self.unpack()
        pem = Path(self.tmp.name) / "phone.pem"
        pem.write_bytes(key.private_bytes(s.Encoding.PEM, s.PrivateFormat.TraditionalOpenSSL, s.NoEncryption())
                        + cert.public_bytes(s.Encoding.PEM))
        return pem

    def connect(self, with_cert):
        import ssl
        pem = self.make_client_files()

        async def run():
            p = picture.Picture(50.3)
            p.drone_xml = picture.drone_event(TEL, NOW, 50.3)
            server = await asyncio.start_server(p.secure(picture.tls_context(self.folder)), "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            ctx = ssl.create_default_context(cafile=str(self.folder / "ca.pem"))
            if with_cert:
                ctx.load_cert_chain(pem)
            try:
                r, w = await asyncio.open_connection("127.0.0.1", port, ssl=ctx)
                got = await asyncio.wait_for(r.read(4096), 2)
                w.close()
                return got
            except (ssl.SSLError, ConnectionError, asyncio.TimeoutError, OSError):
                return None
            finally:
                server.close()
        return asyncio.run(run())

    def test_a_phone_with_a_team_certificate_gets_the_drone(self):
        self.assertIn(picture.DRONE_UID.encode(), self.connect(with_cert=True) or b"")

    def test_a_phone_without_one_is_turned_away(self):
        self.assertFalse(self.connect(with_cert=False))


if __name__ == "__main__":
    unittest.main()
