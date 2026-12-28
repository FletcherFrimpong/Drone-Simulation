"""One-scan sign-up for iTAK: a phone scans a QR code, gets its own certificate from the team CA, and joins on 8089.

    .venv/bin/python tak_enroll.py invite Ama                    # a one-time password and certs/invites/Ama.png
    .venv/bin/python tak_enroll.py invite Ama --host 192.168.0.32 --hours 4
    .venv/bin/python tak_enroll.py serve                         # the sign-up port, 8446, until Ctrl-C

In iTAK: Settings > Network > Servers > + > Scan QR, and point the camera at the invite. iTAK then asks this Mac,
over HTTPS on 8446 (TAK Server's certificate enrollment port), for:
    GET  /Marti/api/tls/config                        which O/OU to put in its certificate request (XML)
    POST /Marti/api/tls/signClient/v2?clientUid=...   its certificate request (CSR), with the invited name and the
                                                      one-time password as HTTP Basic auth; the answer is its signed
                                                      certificate and the team CA, as JSON (or XML if asked for)
and then connects to picture.py on 8089 with the new certificate. The routes and answers copy TAK Server's
CertManagerApi.java and OpenTAKServer's certificate_enrollment_api.py; ENROLL.md has the sources.

Rules: the certificate's name (CN) is always the invited name, whatever the phone asked for, so picture.py's
phone_name() and certs/revoked.txt keep working; each password works once and expires (24 hours unless --hours);
names in certs/revoked.txt are refused; an address that keeps getting the password wrong is shut out for a while.
Only a salted hash of each password is kept (certs/enroll.json). Each request's path goes to enroll.log, never a
body or password.

picture.py can run this in-process: tak_enroll.start("0.0.0.0") returns the server, already serving in a thread.
"""
import argparse
import base64
import binascii
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import ssl
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID

import qr_png
import tak_certs

HERE = Path(__file__).parent
CERTS = tak_certs.CERTS
LOG = HERE / "enroll.log"
ENROLL_PORT = 8446
CERT_DAYS = 365            # how long a phone's certificate lasts (tak_certs.py gives the same)
INVITE_HOURS = 24
MAX_FAILS, FAIL_WINDOW = 5, 15 * 60     # 5 wrong passwords from one address (or for one name) in 15 min shuts it out
MAX_BODY = 64 * 1024
ORG, ORG_UNIT = "Drone sim team", "Phones"
V1_P12_PASSWORD = "atakatak"            # TAK Server's DEFAULT_PASSWORD for the old /signClient keystore


# ---------- one-time invites ----------

def hash_password(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def revoked(folder=None):
    """Names in certs/revoked.txt (one per line), as picture.py reads them."""
    folder = Path(folder or CERTS)
    path = folder / "revoked.txt"
    return {line.strip() for line in path.read_text().splitlines() if line.strip()} if path.exists() else set()


class Invites:
    """certs/enroll.json: for each invited name, a salted hash of its one-time password, when it expires, and
    whether it has been used. The password itself is never stored."""

    def __init__(self, folder=None):
        folder = Path(folder or CERTS)
        self.path = folder / "enroll.json"
        self.lock = threading.Lock()

    def load(self):
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def save(self, data):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.chmod(0o600)
        os.replace(tmp, self.path)

    def create(self, name, hours=INVITE_HOURS, now=None):
        """A new one-time password for name (replacing any earlier invite); returns it, to show once."""
        password = secrets.token_urlsafe(15)
        salt = secrets.token_bytes(16)
        with self.lock:
            data = self.load()
            data[name] = {"salt": salt.hex(), "hash": hash_password(password, salt).hex(),
                          "expires": (now or time.time()) + hours * 3600, "used": False}
            self.save(data)
        return password

    def claim(self, name, password, now=None):
        """Checks the password and marks it used, in one step. Returns None if it is good, else why not."""
        with self.lock:
            data = self.load()
            entry = data.get(name)
            if not entry:
                return "no invite for this name"
            good = hmac.compare_digest(hash_password(password, bytes.fromhex(entry["salt"])).hex(), entry["hash"])
            if not good:
                return "wrong password"
            if entry["used"]:
                return "password already used"
            if (now or time.time()) > entry["expires"]:
                return "invite expired"
            entry["used"] = True
            entry["used_at"] = now or time.time()
            self.save(data)
        return None

    def unclaim(self, name):
        """Gives the password back if signing failed on this Mac's side after the claim."""
        with self.lock:
            data = self.load()
            if name in data:
                data[name]["used"] = False
                data[name].pop("used_at", None)
                self.save(data)


class Limiter:
    """Counts failed sign-ins per address and per name; too many in FAIL_WINDOW shuts that one out."""

    def __init__(self, max_fails=MAX_FAILS, window=FAIL_WINDOW):
        self.max_fails, self.window = max_fails, window
        self.fails = defaultdict(deque)
        self.lock = threading.Lock()

    def blocked(self, *keys, now=None):
        now = now or time.time()
        with self.lock:
            for k in keys:
                q = self.fails.get(k)
                while q and q[0] < now - self.window:
                    q.popleft()
                if q is not None and not q:
                    del self.fails[k]     # forget old failures, so made-up names do not pile up
                elif q and len(q) >= self.max_fails:
                    return True
        return False

    def failed(self, *keys, now=None):
        with self.lock:
            for k in keys:
                self.fails[k].append(now or time.time())


# ---------- the QR code ----------

def qr_text(host, name, password, registration_id=None):
    """The 'TAK Registration' QR JSON that iTAK 2.12.3 reads ("QR Code enrollment using predefined JSON string
    format"). Layout from TAKTracker issue #66 and its QRCodeParser.swift, which call it the ATAK TAK Registration
    plugin's format. The enrollment port is not in this format: TAK clients use 8446 for it unless told otherwise."""
    return json.dumps({"passphrase": "false", "type": "registration",
                       "serverCredentials": {"connectionString": f"{host}:{tak_certs.SSL_PORT}:ssl"},
                       "userCredentials": {"username": name, "password": password,
                                           "registrationId": registration_id or str(uuid.uuid4())}},
                      separators=(",", ":"))


def server_names(folder=None):
    """The addresses this Mac's server certificate is good for."""
    folder = Path(folder or CERTS)
    cert = tak_certs.load_cert(folder / "server.pem")
    try:
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return [str(v) for v in sans.get_values_for_type(x509.IPAddress)] + sans.get_values_for_type(x509.DNSName)


def invite(name, host, hours=INVITE_HOURS, folder=None):
    """Makes the invite; returns (password, path to the QR picture)."""
    folder = Path(folder or CERTS)
    if not tak_certs.NAME_OK.match(name):
        raise ValueError("use letters, numbers, spaces, - _ or . (up to 32 characters)")
    if name in revoked(folder):
        raise ValueError(f"{name} is in certs/revoked.txt: take them off it first if they are to come back")
    password = Invites(folder).create(name, hours)
    out_dir = folder / "invites"
    out_dir.mkdir(exist_ok=True)
    out_dir.chmod(0o700)
    out = out_dir / f"{name}.png"
    out.write_bytes(qr_png.png(qr_text(host, name, password)))
    out.chmod(0o600)
    return password, out


# ---------- signing ----------

def load_csr(body):
    """The phone's certificate request: PEM, or (as TAK clients send it) base64 DER with no PEM lines."""
    text = body.decode("ascii", "replace").strip()
    if "BEGIN" in text:
        return x509.load_pem_x509_csr(text.encode())
    return x509.load_der_x509_csr(base64.b64decode("".join(text.split()), validate=True))


def check_csr(csr):
    if not csr.is_signature_valid:
        raise ValueError("the request's signature does not match its key")
    key = csr.public_key()
    if isinstance(key, rsa.RSAPublicKey) and key.key_size >= 2048:
        return
    if isinstance(key, ec.EllipticCurvePublicKey) and key.curve.key_size >= 256:
        return
    raise ValueError("the request's key is too weak (RSA 2048+ or EC P-256+ needed)")


def sign(csr, name, folder=None):
    """A client certificate for the CSR's key, from the team CA, named name (the CSR's own name is ignored).
    The CA must already exist (tak_certs.py makes it); this never makes one."""
    folder = Path(folder or CERTS)
    ca_key = tak_certs.load_key(folder / "ca.key")
    ca_cert = tak_certs.load_cert(folder / "ca.pem")
    # issue() only calls .public_key() on its key argument, which a CSR also has
    cert = tak_certs.issue(ca_key, ca_cert, csr, name, CERT_DAYS, ExtendedKeyUsageOID.CLIENT_AUTH)
    people = folder / "people"
    people.mkdir(exist_ok=True)
    tak_certs.save_cert(cert, people / f"{name}.pem")
    return cert, ca_cert


def bare_pem(cert):
    """PEM without its BEGIN/END lines, as TAK Server's certToPEM(cert, false) and OpenTAKServer send it."""
    lines = cert.public_bytes(serialization.Encoding.PEM).decode().strip().splitlines()
    return "\n".join(lines[1:-1])


def tls_config_xml():
    """TAK Server's CertificateConfig (CoreConfig.xsd allows only nameEntries; validity is the server's choice)."""
    return ('<ns2:certificateConfig xmlns="http://bbn.com/marti/xml/config" xmlns:ns2="com.bbn.marti.config">'
            f'<nameEntries><nameEntry name="O" value="{ORG}"/><nameEntry name="OU" value="{ORG_UNIT}"/></nameEntries>'
            '</ns2:certificateConfig>')


def enrollment_answer(cert, ca_cert, accept):
    """(body, content type) in the form the client asked for, as TAK Server and OpenTAKServer answer."""
    accept = (accept or "").lower()
    signed, ca = bare_pem(cert), bare_pem(ca_cert)
    as_json = json.dumps({"signedCert": signed, "ca0": ca}, indent=2)
    if not accept or "*/*" in accept or "application/json" in accept:
        return as_json, "application/json"
    if "text/plain" in accept:
        # OpenTAKServer: "iTAK expects a JSON response but with the Content-Type header set to text/plain"
        return as_json, "text/plain; charset=UTF-8"
    if "application/xml" in accept:
        return (f'<?xml version="1.0" encoding="UTF-8"?><enrollment><signedCert>{signed}</signedCert>'
                f'<ca>{ca}</ca></enrollment>', "application/xml")
    return as_json, "application/json"


def v1_keystore(cert, ca_cert):
    """The old /signClient answer: a PKCS#12 holding signedCert and ca0, password atakatak (TAK Server's
    DEFAULT_PASSWORD), in the legacy 3DES encryption iOS reads."""
    cas = [pkcs12.PKCS12Certificate(cert, b"signedCert"), pkcs12.PKCS12Certificate(ca_cert, b"ca0")]
    return pkcs12.serialize_key_and_certificates(None, None, None, cas, tak_certs.legacy(V1_P12_PASSWORD))


# ---------- the HTTPS server ----------

def basic_auth(header):
    """(name, password) from an HTTP Basic Authorization header, or None. The name is trimmed: OpenTAKServer
    users hit a stray-space bug there."""
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        name, _, password = base64.b64decode(header.split(" ", 1)[1].strip(), validate=True).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return name.strip(), password


class Handler(BaseHTTPRequestHandler):
    server_version = "DroneSimEnroll/1"
    timeout = 20

    def setup(self):
        self.note = ""
        self.request.settimeout(self.timeout)
        self.request.do_handshake()     # here, in this request's own thread, so a slow phone holds up no one else
        super().setup()

    def log_request(self, code="-", size="-"):
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"{stamp} {self.client_address[0]} {self.command} {self.path} {code}{' ' + self.note if self.note else ''}\n"
        with self.server.log_lock, open(self.server.log_path, "a") as f:
            f.write(line)

    def log_message(self, *args):
        pass

    def answer(self, code, body=b"", ctype="text/plain; charset=UTF-8", headers=()):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path.rstrip("/")
        if path == "/Marti/api/tls/config":
            return self.answer(200, tls_config_xml())
        if path == "/Marti/api/tls/profile/enrollment":
            # an optional settings package after enrolling; we have none to give
            return self.answer(204)
        self.answer(404, "not found")

    def do_POST(self):
        path = urlsplit(self.path).path.rstrip("/")
        if path not in ("/Marti/api/tls/signClient/v2", "/Marti/api/tls/signClient"):
            return self.answer(404, "not found")
        ip = self.client_address[0]
        creds = basic_auth(self.headers.get("Authorization"))
        keys = ("ip:" + ip,) + (("name:" + creds[0],) if creds else ())
        if self.server.limiter.blocked(*keys):
            self.note = "refused: too many failed tries, wait 15 minutes"
            return self.answer(429, "too many failed tries; wait 15 minutes")
        if not creds:
            self.note = "refused: no username and password"
            return self.answer(401, "username and password needed", headers=[("WWW-Authenticate", 'Basic realm="TAK"')])
        name, password = creds
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            self.note = "refused: no certificate request"
            return self.answer(400, "certificate request missing or too big")
        body = self.rfile.read(length)
        if name in revoked(self.server.folder):
            self.server.limiter.failed(*keys)
            self.note = f"refused {name}: revoked"
            return self.answer(403, "this name is revoked")
        try:
            csr = load_csr(body)
            check_csr(csr)
        except ValueError as e:
            self.note = f"refused {name}: bad certificate request ({e})"
            return self.answer(400, "bad certificate request")
        why = self.server.invites.claim(name, password)
        if why:
            self.server.limiter.failed(*keys)
            self.note = f"refused {name}: {why}"
            return self.answer(401, "wrong, used or expired password", headers=[("WWW-Authenticate", 'Basic realm="TAK"')])
        try:
            cert, ca_cert = sign(csr, name, self.server.folder)
        except Exception as e:
            self.server.invites.unclaim(name)
            self.note = f"failed {name}: could not sign ({type(e).__name__})"
            return self.answer(500, "could not sign")
        (self.server.folder / "invites" / f"{name}.png").unlink(missing_ok=True)   # the QR's password is spent
        self.note = f"signed a certificate for {name}"
        if path.endswith("/v2"):
            body, ctype = enrollment_answer(cert, ca_cert, self.headers.get("Accept"))
            return self.answer(200, body, ctype)
        self.answer(200, v1_keystore(cert, ca_cert), "application/octet-stream")


class EnrollServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.log_lock, open(self.log_path, "a") as f:
            f.write(f"{stamp} {client_address[0]} connection failed: {type(e).__name__} {getattr(e, 'reason', '') or ''}\n")


def tls_context(folder=None):
    """Server-only TLS (no client certificate asked for: the phone has none yet). Uses this Mac's 8089 certificate,
    or, if certs/enroll_public.pem and .key exist, that one instead: a publicly trusted (e.g. Let's Encrypt)
    certificate for a hostname, which iTAK's QR sign-up may need (ENROLL.md). Port 8089 keeps the team CA either way."""
    folder = Path(folder or CERTS)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    public = folder / "enroll_public.pem", folder / "enroll_public.key"
    ctx.load_cert_chain(*(public if all(p.exists() for p in public) else (folder / "server.pem", folder / "server.key")))
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def make_server(host, port=ENROLL_PORT, folder=None, log_path=None):
    folder, log_path = Path(folder or CERTS), Path(log_path or LOG)
    server = EnrollServer((host, port), Handler)
    server.socket = tls_context(folder).wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.folder, server.log_path, server.log_lock = folder, log_path, threading.Lock()
    server.invites, server.limiter = Invites(folder), Limiter()
    return server


def start(host, port=ENROLL_PORT, folder=None, log_path=None):
    """Serves enrollment in a background thread, for picture.py to call. Returns the server
    (server.shutdown() stops it)."""
    server = make_server(host, port, folder, log_path)
    threading.Thread(target=server.serve_forever, name="tak_enroll", daemon=True).start()
    return server


def main(argv=None):
    p = argparse.ArgumentParser(description="One-scan iTAK sign-up: invites and the enrollment port.")
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("invite", help="make a one-time QR code for one person")
    i.add_argument("name", help="their name or callsign: letters, numbers, spaces, - _ . (up to 32)")
    i.add_argument("--host", help="the address phones use to reach this Mac (default: its Wi-Fi address)")
    i.add_argument("--hours", type=float, default=INVITE_HOURS, help=f"how long the invite lasts (default {INVITE_HOURS})")
    s = sub.add_parser("serve", help=f"run the sign-up port ({ENROLL_PORT}) until Ctrl-C")
    s.add_argument("--host", default="0.0.0.0", help="address to listen on (default: every one, for the Wi-Fi)")
    s.add_argument("--port", type=int, default=ENROLL_PORT)
    a = p.parse_args(argv)
    for need in ("ca.pem", "ca.key", "server.pem", "server.key"):
        if not (CERTS / need).exists():
            p.error(f"certs/{need} is missing: run tak_certs.py once first to make the team CA and this Mac's certificate")
    if a.cmd == "invite":
        host = a.host or tak_certs.this_macs_address()
        if host not in server_names():
            print(f"  warning: certs/server.pem is not made out to {host}; iTAK will distrust it.\n"
                  f"  Run: .venv/bin/python tak_certs.py <someone> --host {host}  (it remakes the server certificate)")
        try:
            password, out = invite(a.name, host, a.hours)
        except ValueError as e:
            p.error(str(e))
        print(f"invite for {a.name}: {out}\n"
              f"  one-time password (shown only now; the QR code already holds it): {password}\n"
              f"  good for {a.hours:g} hours or one sign-up. In iTAK: Settings > Network > Servers > + > Scan QR.\n"
              f"  The phone signs up on {host}:{ENROLL_PORT} (tak_enroll.py serve must be running) and joins on {host}:{tak_certs.SSL_PORT}.\n"
              f"  The picture is deleted once used; it is a password until then, so send it only to {a.name}.")
    else:
        server = make_server(a.host, a.port)
        print(f"sign-up port open on {a.host}:{a.port}; requests go to {LOG.name}. Ctrl-C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()


if __name__ == "__main__":
    main()
