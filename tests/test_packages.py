"""tak_packages.py: a find and its picture as a TAK data package, offered with a file share, served over HTTPS to
phones with our certificates only. Uses a throwaway CA in a temp folder, never certs/."""
import datetime
import hashlib
import io
import ssl
import sys
import tempfile
import unittest
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).parent.parent))
import tak_packages  # noqa: E402

MARKER = '<event version="2.0" uid="drone0.find.1" type="b-m-p-s-m"><point lat="1" lon="2" hae="0" ce="1" le="1"/></event>'
JPG = b"\xff\xd8\xff\xe0fakejpeg\xff\xd9"


def cert(name, key, issuer=None, issuer_key=None, ca=False, san=None):
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer or subject).public_key(key.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=1))
         .not_valid_after(now + datetime.timedelta(days=1))
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if san:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
    return b.sign(issuer_key or key, hashes.SHA256())


class Package(unittest.TestCase):
    def test_the_zip_ties_the_picture_to_the_marker(self):
        data = tak_packages.package("drone0.find.1", MARKER, JPG, "Person? #1")
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        self.assertIn("MANIFEST/manifest.xml", names)
        self.assertIn("drone0.find.1/drone0.find.1.cot", names)
        jpg = [n for n in names if n.endswith(".jpg")]
        self.assertEqual(z.read(jpg[0]), JPG)
        m = ET.fromstring(z.read("MANIFEST/manifest.xml"))
        for content in m.iter("Content"):
            self.assertEqual(content.find("Parameter").get("value"), "drone0.find.1")
        self.assertEqual(data, tak_packages.package("drone0.find.1", MARKER, JPG, "Person? #1"))   # same bytes each time

    def test_the_offer_carries_all_seven_fileshare_attributes(self):
        data = tak_packages.package("drone0.find.1", MARKER, JPG, "Person? #1")
        ev = ET.fromstring(tak_packages.offer(data, "find_1.zip", "Person? #1", "192.168.0.32", "drone0", "X500", 1798300000.0))
        self.assertEqual(ev.get("type"), "b-f-t-r")
        share = ev.find("detail/fileshare")
        for k in ("filename", "senderUrl", "sizeInBytes", "sha256", "senderUid", "senderCallsign", "name"):
            self.assertTrue(share.get(k), k)
        self.assertEqual(share.get("sha256"), hashlib.sha256(data).hexdigest())
        self.assertEqual(share.get("senderUrl"),
                         f"https://192.168.0.32:8443/Marti/sync/content?hash={hashlib.sha256(data).hexdigest()}")


class Serving(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = Path(tempfile.mkdtemp())
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca = cert("test CA", ca_key, ca=True)
        server_key, phone_key, other_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
        server = cert("localhost", server_key, ca.subject, ca_key, san="localhost")
        phone = cert("Kwaw", phone_key, ca.subject, ca_key)
        stranger = cert("Stranger", other_key)                      # not from our CA
        pem = lambda c: c.public_bytes(serialization.Encoding.PEM)  # noqa: E731
        key = lambda k: k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,   # noqa: E731
                                        serialization.NoEncryption())
        for name, data in (("ca.pem", pem(ca)), ("server.pem", pem(server)), ("server.key", key(server_key)),
                           ("phone.pem", pem(phone)), ("phone.key", key(phone_key)),
                           ("stranger.pem", pem(stranger)), ("stranger.key", key(other_key))):
            (cls.dir / name).write_bytes(data)
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(cls.dir / "server.pem", cls.dir / "server.key")
        ctx.load_verify_locations(cls.dir / "ca.pem")
        ctx.verify_mode = ssl.CERT_REQUIRED
        cls.packages = tak_packages.Packages(log=cls.dir / "packages.log")
        cls.data = tak_packages.package("drone0.find.1", MARKER, JPG, "Person? #1")
        cls.sha = hashlib.sha256(cls.data).hexdigest()
        cls.packages.store[cls.sha] = (cls.data, "find_1.zip", 0)
        cls.server = tak_packages.serve(cls.packages, ctx, port=0, host="127.0.0.1",
                                        name_of=lambda c: dict(x[0] for x in c["subject"])["commonName"] if c else None)
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def fetch(self, path, who="phone"):
        ctx = ssl.create_default_context(cafile=self.dir / "ca.pem")
        ctx.load_cert_chain(self.dir / f"{who}.pem", self.dir / f"{who}.key")
        with urllib.request.urlopen(f"https://localhost:{self.port}{path}", context=ctx, timeout=5) as r:
            return r.status, r.read()

    def test_a_phone_with_our_certificate_gets_the_package(self):
        status, body = self.fetch(f"/Marti/sync/content?hash={self.sha}&receiver=x")
        self.assertEqual((status, body), (200, self.data))
        self.assertIn('"who": "Kwaw"', (self.dir / "packages.log").read_text())

    def test_unknown_hashes_and_other_paths_are_404(self):
        for path in ("/Marti/sync/content?hash=" + "0" * 64, "/Marti/sync/content?hash=../../etc", "/Marti/api/version"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.fetch(path)
            self.assertEqual(e.exception.code, 404)

    def test_a_certificate_from_elsewhere_is_turned_away(self):
        with self.assertRaises((urllib.error.URLError, ssl.SSLError, ConnectionError)):
            self.fetch(f"/Marti/sync/content?hash={self.sha}", who="stranger")


if __name__ == "__main__":
    unittest.main()
