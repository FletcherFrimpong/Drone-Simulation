"""The drone's eye page server (eye.py): it shows the drone's position and nothing else, and keeps the key to its own page."""
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import eye


class Pose(unittest.TestCase):
    def test_only_position_and_motion_are_passed_on(self):
        status = {"link": True, "text": "secret cockpit words", "tel": {"lat": 35.6, "lon": 139.7, "height": 40, "amsl": 50,
                                                                         "heading": 90, "battery": 80, "mode": "POSITION"}}
        out = eye.pose(status)
        self.assertEqual(out["lat"], 35.6)
        self.assertTrue(out["link"])
        for hidden in ("battery", "mode", "text"):
            self.assertNotIn(hidden, out)

    def test_no_cockpit_means_no_link(self):
        self.assertEqual(eye.pose(None), {"link": False})
        self.assertFalse(eye.pose({"link": True, "tel": None})["link"])


class OwnPage(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(eye, "lan_address", return_value="192.168.0.32")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_page_itself_over_the_wifi(self):
        self.assertTrue(eye.own_page({"Referer": "http://192.168.0.32:8093/"}))

    def test_same_origin_from_a_secure_or_local_address(self):
        self.assertTrue(eye.own_page({"Sec-Fetch-Site": "same-origin"}))

    def test_other_websites_get_nothing(self):
        self.assertFalse(eye.own_page({"Sec-Fetch-Site": "cross-site", "Referer": "http://192.168.0.32:8093/"}))
        self.assertFalse(eye.own_page({"Referer": "http://evil.example/"}))
        self.assertFalse(eye.own_page({"Referer": "http://192.168.0.32:8093.evil.example/"}))
        self.assertFalse(eye.own_page({}))

    def test_hosts_include_the_wifi_address(self):
        self.assertIn("192.168.0.32:8093", eye.hosts())
        self.assertIn("localhost:8093", eye.hosts())


class OpenPage(unittest.TestCase):
    """/open: the same view from open map data (eye_open.html), which may be recorded and streamed."""

    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), eye.Handler)
        port = self.server.server_address[1]
        for name, value in (("PORT", port), ("lan_address", lambda: None)):
            patcher = mock.patch.object(eye, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{port}"

    def test_open_is_served(self):
        with urllib.request.urlopen(self.url + "/open", timeout=5) as r:
            self.assertIn("text/html", r.headers["Content-Type"])
            self.assertEqual(r.read(), (eye.HERE / "eye_open.html").read_bytes())

    def test_other_names_get_nothing(self):
        ask = urllib.request.Request(self.url + "/open", headers={"Host": "evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as no:
            urllib.request.urlopen(ask, timeout=5)
        self.assertEqual(no.exception.code, 403)

    def test_the_open_page_uses_no_google_and_credits_its_sources(self):
        page = (eye.HERE / "eye_open.html").read_text()
        self.assertNotIn("gkey", page.lower())
        self.assertNotIn("googleapis", page)
        # the map library is pinned and checked by hash: a changed file on the CDN is refused
        self.assertIn("maplibre-gl@5.24.2/dist/maplibre-gl.js", page)
        self.assertEqual(page.count('integrity="sha384-'), 2)
        for credit in ("openstreetmap.org/copyright", "openfreemap.org", "AWS Terrain Tiles", "compact: false"):
            self.assertIn(credit, page)


if __name__ == "__main__":
    unittest.main()
