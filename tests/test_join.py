"""Checks for tak_join.py (Scan to watch: one-time iTAK links on 8097) and its hooks in picture.py and steer.py.
Uses a throwaway CA in a temp folder, never certs/.

    .venv/bin/python -m unittest tests.test_join
"""
import asyncio
import http.client
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.serialization import pkcs12

sys.path.insert(0, str(Path(__file__).parent.parent))
import audit  # noqa: E402
import picture  # noqa: E402
import qr_png  # noqa: E402
import tak_certs  # noqa: E402
import tak_enroll  # noqa: E402
import tak_join  # noqa: E402

REAL_CERTS = Path(__file__).parent.parent / "certs"


class Join(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real_existed = REAL_CERTS.exists()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.tmp.name)
        cls.log = cls.folder / "join.log"
        with mock.patch("builtins.print"):
            ca_key, cls.ca = tak_certs.team_ca(cls.folder)
            tak_certs.server_cert(ca_key, cls.ca, "127.0.0.1", cls.folder)
        cls.server = tak_join.make_server("127.0.0.1", 0, cls.folder, cls.log)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()
        if not cls.real_existed:
            assert not REAL_CERTS.exists(), "the tests wrote into the real certs/"

    def setUp(self):
        self.server.limiter = tak_enroll.Limiter()
        self.server.clock = time.time
        (self.folder / "revoked.txt").unlink(missing_ok=True)

    def invite(self, name, **kw):
        with mock.patch("builtins.print"):
            return tak_join.invite(name, "192.168.0.32", folder=self.folder, **kw)

    def get(self, path, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path)
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, dict(r.getheaders()), body

    def token(self, got):
        return got["url"].rsplit("/", 1)[1]

    # ---------- the invite ----------

    def test_invite_makes_package_pointing_at_8089(self):
        got = self.invite("Ama Mensah")
        self.assertTrue(got["url"].startswith("http://192.168.0.32:8097/join/"))
        self.assertTrue(got["qr_png"].startswith(b"\x89PNG"))
        self.assertEqual(got["qr_png"], qr_png.png(got["url"]))
        self.assertAlmostEqual(got["expires"], time.time() + 15 * 60, delta=5)
        package = self.folder / "packages" / "Ama Mensah_iTAK.zip"
        with zipfile.ZipFile(package) as z:
            self.assertEqual(sorted(z.namelist()), ["Ama Mensah.p12", "config.pref", "truststore-root.p12"])
            pref = z.read("config.pref").decode()
            self.assertIn(">192.168.0.32:8089:ssl<", pref)
            password = pref.split('key="clientPassword" class="class java.lang.String">')[1].split("<")[0]
            key, cert, _ = pkcs12.load_key_and_certificates(z.read("Ama Mensah.p12"), password.encode())
        self.assertEqual(cert.subject.rfc4514_string().split(",")[0], "CN=Ama Mensah")
        stored = json.loads((self.folder / "join.json").read_text())
        self.assertNotIn(self.token(got), json.dumps(stored))     # only its hash is kept
        self.assertIn(tak_join.token_hash(self.token(got)), stored)

    def test_names_checked_and_existing_refused_unless_replace(self):
        for bad in ("", " Ama", "a/b", "x" * 33, "../etc", "Ama\n"):
            with self.assertRaises(ValueError):
                self.invite(bad)
        first = self.invite("Kofi")
        with self.assertRaises(ValueError):
            self.invite("Kofi")
        second = self.invite("Kofi", replace=True)
        self.assertEqual(self.get(f"/join/{self.token(first)}")[0], 404)     # the old link died
        self.assertEqual(self.get(f"/join/{self.token(second)}")[0], 200)

    def test_revoked_refused(self):
        got = self.invite("Esi")
        said = tak_join.revoke("Esi", self.folder)
        self.assertEqual(said, {"name": "Esi", "revoked": True, "links_killed": 1})
        self.assertIn("Esi", tak_enroll.revoked(self.folder))
        self.assertEqual(self.get(f"/join/{self.token(got)}")[0], 404)
        with self.assertRaises(ValueError):
            self.invite("Esi", replace=True)
        self.assertEqual(tak_join.revoke("Esi", self.folder)["revoked"], False)    # not added twice
        self.assertEqual((self.folder / "revoked.txt").read_text().count("Esi"), 1)
        self.assertNotIn("Esi", [p["name"] for p in tak_join.people(self.folder)])

    def test_revoked_after_invite_but_link_kept_is_refused(self):
        got = self.invite("Yaw")
        (self.folder / "revoked.txt").write_text("Yaw\n")       # by hand, without killing the link
        self.assertEqual(self.get(f"/join/{self.token(got)}")[0], 410)
        self.assertEqual(self.get(f"/join/{self.token(got)}/Yaw_iTAK.zip")[0], 410)

    # ---------- the link ----------

    def test_page_does_not_spend_zip_does_with_grace(self):
        got = self.invite("Abena K")
        t = self.token(got)
        for _ in range(3):
            status, headers, body = self.get(f"/join/{t}")
            self.assertEqual(status, 200)
        self.assertIn(b"Open in iTAK", body)
        self.assertIn(b"Tap, then choose iTAK", body)
        self.assertIn(f'href="/join/{t}/Abena%20K_iTAK.zip"'.encode(), body)
        self.assertEqual(self.get(f"/join/{t}/Abena%20K_iTAK.zip", "HEAD")[0], 200)    # a peek spends nothing
        self.assertIsNone(tak_join.Joins(self.folder).find(t)["first"])
        start = time.time()
        status, headers, body = self.get(f"/join/{t}/Abena%20K_iTAK.zip")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/zip")
        self.assertEqual(headers["Content-Disposition"], 'attachment; filename="Abena K_iTAK.zip"')
        self.assertEqual(body, (self.folder / "packages" / "Abena K_iTAK.zip").read_bytes())
        self.assertEqual(tak_join.people(self.folder)[0]["state"], "used")
        self.server.clock = lambda: start + 50                  # iOS fetching it again
        self.assertEqual(self.get(f"/join/{t}/Abena%20K_iTAK.zip")[0], 200)
        self.server.clock = lambda: start + 61
        self.assertEqual(self.get(f"/join/{t}/Abena%20K_iTAK.zip")[0], 410)
        self.assertEqual(self.get(f"/join/{t}")[0], 410)
        self.assertTrue((self.folder / "packages" / "Abena K_iTAK.zip").exists())

    def test_expiry(self):
        got = self.invite("Kwame", minutes=1)
        t = self.token(got)
        self.server.clock = lambda: got["expires"] + 1
        self.assertEqual(self.get(f"/join/{t}")[0], 410)
        self.assertEqual(self.get(f"/join/{t}/Kwame_iTAK.zip")[0], 410)
        self.assertTrue((self.folder / "packages" / "Kwame_iTAK.zip").exists())    # their package stays
        self.assertEqual(tak_join.people(self.folder, got["expires"] + 1)[0]["state"], "expired")

    def test_wrong_file_and_unknown(self):
        got = self.invite("Akua")
        t = self.token(got)
        self.assertEqual(self.get(f"/join/{t}/Someone_iTAK.zip")[0], 404)
        self.assertEqual(self.get(f"/join/{t}/../people/Akua.pem")[0], 404)
        self.assertEqual(self.get("/join/notatoken")[0], 404)
        self.assertEqual(self.get("/")[0], 404)
        self.assertIsNone(tak_join.Joins(self.folder).find(t)["first"])

    def test_bad_tokens_rate_limited_and_log_hides_tokens(self):
        got = self.invite("Efua")
        for i in range(tak_enroll.MAX_FAILS):
            self.assertEqual(self.get(f"/join/bad{i}")[0], 404)
        self.assertEqual(self.get(f"/join/{self.token(got)}")[0], 429)     # even a good one, for a while
        log = self.log.read_text()
        self.assertNotIn(self.token(got), log)
        self.assertIn(f"/join/{self.token(got)[:6]}… 429", log)

    # ---------- picture.py's 8092 API ----------

    def test_http_api(self):
        with mock.patch.object(tak_join, "CERTS", self.folder), mock.patch("builtins.print"):
            status, kind, body = tak_join.http_post("/join/invite", b'{"name": "Nana"}', "192.168.0.32")
            said = json.loads(body)
            self.assertEqual(status, 200)
            self.assertTrue(said["qr"].startswith("data:image/png;base64,"))
            self.assertTrue(said["url"].startswith("http://192.168.0.32:8097/join/"))
            self.assertEqual(json.loads(tak_join.http_post("/join/invite", b'{"name": "Nana"}', "h")[2])["error"][:4], "Nana")
            self.assertEqual(tak_join.http_post("/join/invite", b'{"name": "a/b"}', "h")[0], 400)
            self.assertEqual(tak_join.http_post("/join/invite", b'[1]', "h")[0], 400)
            self.assertIsNone(tak_join.http_post("/join/other", b"{}", "h"))
            people = json.loads(tak_join.http_get("/join/people")[2])["people"]
            self.assertEqual([(p["name"], p["state"]) for p in people if p["name"] == "Nana"], [("Nana", "open")])

    def test_picture_revoke_drops_live_connection(self):
        loop = asyncio.new_event_loop()
        runner = threading.Thread(target=loop.run_forever, daemon=True)
        runner.start()

        def stop():
            loop.call_soon_threadsafe(loop.stop)
            runner.join(5)
            loop.close()
        self.addCleanup(stop)

        class Writer:
            def __init__(self, cn):
                self.cn, self.closed = cn, False

            def get_extra_info(self, what):
                return {"subject": ((("commonName", self.cn),),)} if what == "peercert" else None

            def close(self):
                self.closed = True
        ama, kofi = Writer("Ama"), Writer("Kofi")
        fake = mock.Mock(loop=loop, clients={ama, kofi}, share_host="192.168.0.32")
        with mock.patch.object(tak_join, "CERTS", self.folder):
            status, _, body = picture.join_post(fake, "/join/revoke", "16", io.BytesIO(b'{"name": "Ama"}'))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["dropped"], 1)
        self.assertTrue(ama.closed)
        self.assertFalse(kofi.closed)
        self.assertIn("Ama", tak_enroll.revoked(self.folder))


class SteerRoutes(unittest.TestCase):
    """steer.py's /join routes: the same Host / Origin checks as its other POSTs, passed to picture.py, audited."""

    def setUp(self):
        import steer
        self.steer = steer
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        audit.start(Path(self.tmp.name) / "audit.log")
        self.addCleanup(audit.start, audit.FILE)
        self.asked = []

        def ask_join(path, body=None):
            self.asked.append((path, body))
            return 200, json.dumps({"ok": True, "name": (body or {}).get("name"), "people": []}).encode()
        patcher = mock.patch.object(steer, "ask_join", ask_join)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, method, path, body=None, host=None, origin="http://localhost:{port}"):
        port = self.steer.PORT
        h = self.steer.Handler.__new__(self.steer.Handler)
        data = json.dumps(body or {}).encode()
        h.headers = {"Host": host or f"127.0.0.1:{port}", "Content-Length": str(len(data)),
                     **({"Origin": origin.format(port=port)} if origin else {})}
        h.path, h.rfile, h.wfile, h.code = path, io.BytesIO(data), io.BytesIO(), 200
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = h.end_headers = lambda *a: None
        (h.do_POST if method == "POST" else h.do_GET)()
        return h.code, h.wfile.getvalue()

    def test_host_and_origin_checked(self):
        self.assertEqual(self.call("POST", "/join/invite", {"name": "Ama"}, host="evil.example:8091")[0], 403)
        self.assertEqual(self.call("POST", "/join/invite", {"name": "Ama"}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/join/revoke", {"name": "Ama"}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("GET", "/join/people", host="evil.example:8091")[0], 403)
        self.assertEqual(self.asked, [])

    def test_routes_pass_through_and_audit(self):
        code, body = self.call("POST", "/join/invite", {"name": " Ama ", "by": "Kwaw"})
        self.assertEqual((code, json.loads(body)["name"]), (200, "Ama"))
        self.assertEqual(self.call("POST", "/join/revoke", {"name": "Ama"})[0], 200)
        self.assertEqual(self.call("GET", "/join/people")[0], 200)
        self.assertEqual(self.call("POST", "/join/invite", {"name": ""})[0], 400)
        self.assertEqual(self.asked, [("/invite", {"name": "Ama"}), ("/revoke", {"name": "Ama"}), ("/people", None)])
        lines = [json.loads(x) for x in (Path(self.tmp.name) / "audit.log").read_text().splitlines()]
        self.assertEqual([(x["kind"], x["who"], x["by"]) for x in lines],
                         [("join_invite", "Ama", "Kwaw"), ("join_revoke", "Ama", "cockpit")])

    def test_page_loads_join_layer(self):
        self.assertIn("/join_layer.js", self.steer.FILES)
        html = (Path(self.steer.__file__).parent / "steer_page.html").read_text()
        self.assertLess(html.index("/team_layer.js"), html.index("/join_layer.js"))


if __name__ == "__main__":
    unittest.main()
