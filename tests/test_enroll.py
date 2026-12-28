"""Checks for tak_enroll.py, the one-scan iTAK sign-up on 8446. Uses a throwaway CA in a temp folder, never certs/.

    .venv/bin/python -m unittest tests.test_enroll
"""
import base64
import http.client
import json
import socket
import ssl
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import xml.etree.ElementTree as ET
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).parent.parent))
import picture  # noqa: E402
import qr_png  # noqa: E402
import tak_certs  # noqa: E402
import tak_enroll  # noqa: E402


def make_csr(cn="Mallory"):
    """A CSR as iTAK sends it: base64 DER, no PEM lines. Its CN is deliberately not the invited name."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn),
                                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Someone else")]))
           .sign(key, hashes.SHA256()))
    return key, csr, base64.b64encode(csr.public_bytes(serialization.Encoding.DER))


def auth(name, password):
    return "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()


def pem(bare):
    return x509.load_pem_x509_certificate(f"-----BEGIN CERTIFICATE-----\n{bare}\n-----END CERTIFICATE-----\n".encode())


class Enroll(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.tmp.name)
        with unittest.mock.patch.object(tak_certs, "CERTS", cls.folder), unittest.mock.patch("builtins.print"):
            ca_key, cls.ca = tak_certs.team_ca()
            tak_certs.server_cert(ca_key, cls.ca, "127.0.0.1")
        cls.log = cls.folder / "enroll.log"
        cls.server = tak_enroll.start("127.0.0.1", 0, cls.folder, cls.log)
        cls.port = cls.server.server_address[1]
        cls.client_ctx = ssl.create_default_context(cafile=str(cls.folder / "ca.pem"))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def setUp(self):
        self.server.limiter = tak_enroll.Limiter()
        (self.folder / "revoked.txt").unlink(missing_ok=True)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.client_ctx, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        out = r.status, r.getheader("Content-Type"), r.read()
        conn.close()
        return out

    def sign(self, name, password, csr_body, accept="text/plain", path="/Marti/api/tls/signClient/v2"):
        return self.request("POST", f"{path}?clientUid=ANDROID-abc&version=3", csr_body,
                            {"Authorization": auth(name, password), "Accept": accept, "Content-Type": "text/plain; charset=utf-8"})

    def invite(self, name, **kw):
        return tak_enroll.Invites(self.folder).create(name, **kw)

    def test_config_names_the_organisation(self):
        status, ctype, body = self.request("GET", "/Marti/api/tls/config")
        self.assertEqual(status, 200)
        self.assertTrue(ctype.startswith("text/plain"))
        root = ET.fromstring(body)
        self.assertEqual(root.tag, "{com.bbn.marti.config}certificateConfig")
        entries = {e.get("name"): e.get("value") for e in root.iter("{http://bbn.com/marti/xml/config}nameEntry")}
        self.assertEqual(entries, {"O": tak_enroll.ORG, "OU": tak_enroll.ORG_UNIT})

    def test_sign_gives_a_cert_from_the_team_ca_named_for_the_invite(self):
        password = self.invite("Ama")
        key, csr, body = make_csr("Mallory")
        status, ctype, out = self.sign("Ama", password, body)
        self.assertEqual(status, 200, out)
        self.assertTrue(ctype.startswith("text/plain"))      # OTS's iTAK quirk: JSON sent as text/plain
        answer = json.loads(out)
        self.assertNotIn("BEGIN", answer["signedCert"])
        cert, ca0 = pem(answer["signedCert"]), pem(answer["ca0"])
        self.assertEqual(ca0, self.ca)
        cert.verify_directly_issued_by(self.ca)
        self.assertEqual(cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value, "Ama")   # not Mallory
        self.assertEqual(cert.public_key().public_numbers(), key.public_key().public_numbers())
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        self.assertIn(ExtendedKeyUsageOID.CLIENT_AUTH, list(eku))
        self.assertTrue((self.folder / "people" / "Ama.pem").exists())

        # and picture.py's 8089 port lets that certificate in, and reads the name off it
        cert_file, key_file = self.folder / "phone.pem", self.folder / "phone.key"
        tak_certs.save_cert(cert, cert_file)
        tak_certs.save_key(key, key_file)
        server_ctx = picture.tls_context(self.folder)
        client_ctx = ssl.create_default_context(cafile=str(self.folder / "ca.pem"))
        client_ctx.load_cert_chain(cert_file, key_file)
        listener = socket.create_server(("127.0.0.1", 0))
        seen = {}

        def accept():
            conn, _ = listener.accept()
            with server_ctx.wrap_socket(conn, server_side=True) as s:
                seen["name"] = picture.phone_name(s.getpeercert())
        t = threading.Thread(target=accept)
        t.start()
        with client_ctx.wrap_socket(socket.create_connection(listener.getsockname()), server_hostname="127.0.0.1"):
            pass
        t.join(5)
        listener.close()
        self.assertEqual(seen["name"], "Ama")

    def test_json_and_xml_answers_follow_accept(self):
        for accept, kind in (("application/json", "application/json"), ("*/*", "application/json"),
                             ("application/xml", "application/xml")):
            password = self.invite("Kofi")
            status, ctype, out = self.sign("Kofi", password, make_csr()[2], accept)
            self.assertEqual(status, 200)
            self.assertEqual(ctype, kind)
            if kind == "application/xml":
                root = ET.fromstring(out)
                self.assertEqual(root.tag, "enrollment")
                pem(root.findtext("signedCert")).verify_directly_issued_by(self.ca)
                self.assertEqual(pem(root.findtext("ca")), self.ca)
            else:
                pem(json.loads(out)["signedCert"]).verify_directly_issued_by(self.ca)

    def test_old_sign_route_gives_a_keystore(self):
        password = self.invite("Yaw")
        status, ctype, out = self.sign("Yaw", password, make_csr()[2], path="/Marti/api/tls/signClient")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "application/octet-stream")
        store = pkcs12.load_pkcs12(out, b"atakatak")
        names = {c.friendly_name: c.certificate for c in store.additional_certs}
        self.assertEqual(set(names), {b"signedCert", b"ca0"})
        self.assertEqual(names[b"ca0"], self.ca)

    def test_password_works_once(self):
        password = self.invite("Esi")
        self.assertEqual(self.sign("Esi", password, make_csr()[2])[0], 200)
        self.assertEqual(self.sign("Esi", password, make_csr()[2])[0], 401)

    def test_wrong_password_and_unknown_name_refused(self):
        password = self.invite("Akua")
        self.assertEqual(self.sign("Akua", password + "x", make_csr()[2])[0], 401)
        self.assertEqual(self.sign("Nobody", password, make_csr()[2])[0], 401)
        self.assertEqual(self.request("POST", "/Marti/api/tls/signClient/v2", make_csr()[2])[0], 401)   # no auth
        self.assertEqual(self.sign("Akua", password, make_csr()[2])[0], 200)    # the real one still works

    def test_expired_invite_refused(self):
        password = self.invite("Kwame", hours=1, now=time.time() - 2 * 3600)
        self.assertEqual(self.sign("Kwame", password, make_csr()[2])[0], 401)

    def test_revoked_name_refused(self):
        password = self.invite("Abena")
        (self.folder / "revoked.txt").write_text("Abena\n")
        self.assertEqual(self.sign("Abena", password, make_csr()[2])[0], 403)
        with self.assertRaises(ValueError):
            tak_enroll.invite("Abena", "127.0.0.1", folder=self.folder)

    def test_bad_csr_refused_without_spending_the_password(self):
        password = self.invite("Adwoa")
        self.assertEqual(self.sign("Adwoa", password, b"bm90IGEgY3Ny")[0], 400)
        self.assertEqual(self.sign("Adwoa", password, make_csr()[2])[0], 200)

    def test_repeated_failures_shut_the_address_out(self):
        password = self.invite("Efua")
        for _ in range(tak_enroll.MAX_FAILS):
            self.assertEqual(self.sign("Efua", "guess", make_csr()[2])[0], 401)
        self.assertEqual(self.sign("Efua", password, make_csr()[2])[0], 429)

    def test_only_a_hash_is_kept_and_the_log_has_no_secrets(self):
        password = self.invite("Ekow")
        self.sign("Ekow", password, make_csr()[2])
        self.assertNotIn(password, (self.folder / "enroll.json").read_text())
        log = self.log.read_text()
        self.assertIn("/Marti/api/tls/signClient/v2?clientUid=ANDROID-abc", log)
        self.assertNotIn(password, log)
        self.assertNotIn("BEGIN", log)

    def test_unknown_route_and_empty_profile(self):
        self.assertEqual(self.request("GET", "/Marti/api/nothing")[0], 404)
        self.assertEqual(self.request("GET", "/Marti/api/tls/profile/enrollment?clientUid=x")[0], 204)


class QR(unittest.TestCase):
    def test_qr_json_is_the_tak_registration_format(self):
        data = json.loads(tak_enroll.qr_text("192.168.0.32", "Ama", "s3cret", "92dc5931-e528-45e1-baee-64cc7cd7e053"))
        self.assertEqual(data, {"passphrase": "false", "type": "registration",
                                "serverCredentials": {"connectionString": "192.168.0.32:8089:ssl"},
                                "userCredentials": {"username": "Ama", "password": "s3cret",
                                                    "registrationId": "92dc5931-e528-45e1-baee-64cc7cd7e053"}})

    def test_invite_writes_a_readable_qr_png(self):
        with tempfile.TemporaryDirectory() as d:
            password, out = tak_enroll.invite("Ama Mensah", "192.168.0.32", folder=Path(d))
            self.assertEqual(out, Path(d) / "invites" / "Ama Mensah.png")
            png = out.read_bytes()
            self.assertTrue(png.startswith(b"\x89PNG"))
            try:
                import cv2
                import numpy as np
            except ImportError:
                self.skipTest("OpenCV not in this Python, so the picture is not decoded")
            img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
            text = cv2.QRCodeDetector().detectAndDecode(img)[0] or cv2.QRCodeDetectorAruco().detectAndDecode(img)[0]
            data = json.loads(text)
            self.assertEqual(data["userCredentials"]["username"], "Ama Mensah")
            self.assertEqual(data["userCredentials"]["password"], password)
            self.assertEqual(data["serverCredentials"]["connectionString"], "192.168.0.32:8089:ssl")
            self.assertIsNone(tak_enroll.Invites(Path(d)).claim("Ama Mensah", password))

    def test_qr_encoder_round_trips_many_sizes(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("OpenCV not in this Python")
        detectors = (cv2.QRCodeDetector(), cv2.QRCodeDetectorAruco())
        for n in (1, 17, 60, 150, 300, 600):
            text = "".join(chr(97 + i * 7 % 26) for i in range(n))
            img = cv2.imdecode(np.frombuffer(qr_png.png(text, scale=6), np.uint8), cv2.IMREAD_GRAYSCALE)
            self.assertIn(text, [d.detectAndDecode(img)[0] for d in detectors], n)


if __name__ == "__main__":
    unittest.main()
