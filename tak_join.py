"""Scan to watch: a newcomer points their iPhone's own camera at a QR code in the cockpit, taps the link, taps
"Open in iTAK", and iTAK imports the server and certificate settings and joins picture.py on 8089 as a viewer.

    .venv/bin/python tak_join.py invite Ama                    # prints the link; certs/invites/Ama_join.png
    .venv/bin/python tak_join.py invite Ama --host 192.168.0.32 --minutes 30 --replace
    .venv/bin/python tak_join.py revoke Ama                    # certs/revoked.txt, and any open link dies
    .venv/bin/python tak_join.py serve                         # the link's port, 8097, until Ctrl-C

It hands out the same package tak_certs.py makes for AirDrop (certs/packages/<name>_iTAK.zip: config.pref, the
person's legacy-3DES .p12 and the team CA), only through a one-time link instead:
    GET /join/<token>                    a small dark page with one "Open in iTAK" button (does not spend the link)
    GET /join/<token>/<name>_iTAK.zip    the package; the first download spends the link. iOS sometimes fetches a
                                         download twice, so the same zip may be fetched again for 60 s, then never.
Unknown links get 404, spent or expired ones 410; an address that keeps trying bad links gets 429 for a while
(tak_enroll.Limiter). Only a SHA-256 of each token is kept (certs/join.json): a token is 24 random bytes, so no salt
or slow hash is needed. join.log records address, path (token cut to its first 6 characters) and status.

Viewers cannot task the drone: tasking, confirming finds and "look" are only for names in certs/taskers.txt (or
roles.txt's requesters), which this never touches (tak_tasking.load_taskers, tak_finds).

The link is plain HTTP on the Wi-Fi (iOS will not download from our self-signed HTTPS without a profile). The token
is single use and short lived, but anyone on the same network who sees the link first gets the package: show the QR
only to the person it is for. picture.py runs the port (tak_join.start()) and makes invites through its 8092 API.
"""
import argparse
import base64
import datetime as dt
import hashlib
import html
import json
import os
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import qr_png
import tak_certs
import tak_enroll

HERE = Path(__file__).parent
CERTS = tak_certs.CERTS
LOG = HERE / "join.log"
JOIN_PORT = 8097
MINUTES = 15               # how long a link lasts
GRACE = 60                 # seconds after the first download in which the same zip may be fetched again (iOS)
MAX_MINUTES = 24 * 60
_locks = {}
_locks_lock = threading.Lock()
SERVING = {"on": False}    # whether this process is serving the link port (for the cockpit's note)


def _lock(path):
    with _locks_lock:
        return _locks.setdefault(str(path), threading.Lock())


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def short(token):
    """What the log may show of a token."""
    return token[:6] + "…" if len(token) > 6 else token


def check_name(name):
    if not isinstance(name, str) or not tak_certs.NAME_OK.match(name) or name != name.strip():
        raise ValueError("use letters, numbers, spaces, - _ or . (up to 32 characters)")


# ---------- the one-time links ----------

class Joins:
    """certs/join.json: {sha256(token): {"name", "expires", "made", "first": time of the first download or None}}."""

    def __init__(self, folder=None):
        self.folder = Path(folder or CERTS)
        self.path = self.folder / "join.json"
        self.lock = _lock(self.path)

    def load(self):
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def save(self, data):
        self.folder.mkdir(exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.chmod(0o600)
        os.replace(tmp, self.path)

    def create(self, name, minutes, now):
        """A new token for name; any earlier link for name dies. Returns (token, expires)."""
        token = secrets.token_urlsafe(24)
        expires = now + minutes * 60
        with self.lock:
            data = {k: v for k, v in self.load().items() if v["name"] != name}
            data[token_hash(token)] = {"name": name, "made": now, "expires": expires, "first": None}
            self.save(data)
        return token, expires

    def kill(self, name):
        """Ends every link for name. Returns how many were open."""
        with self.lock:
            data = self.load()
            keep = {k: v for k, v in data.items() if v["name"] != name}
            if len(keep) != len(data):
                self.save(keep)
            return len(data) - len(keep)

    def find(self, token):
        """The entry for token, or None."""
        return self.load().get(token_hash(token))

    def download(self, token, now):
        """Spends the link on its first download; a repeat within GRACE is allowed. Returns (entry, None) if the zip
        may be sent, else (entry or None, why)."""
        key = token_hash(token)
        with self.lock:
            data = self.load()
            entry = data.get(key)
            if not entry:
                return None, "unknown"
            first = entry.get("first")
            if first is None:
                if now > entry["expires"]:
                    return entry, "expired"
                entry["first"] = now
                self.save(data)
                return entry, None
            if now - first <= GRACE:
                return entry, None
            return entry, "used"

    def people(self, now, gone=()):
        """Each invited name's latest link: {"name", "expires", "state": open/used/expired}. Names in gone left out."""
        latest = {}
        for e in self.load().values():
            if e["name"] not in gone and e["made"] >= latest.get(e["name"], {}).get("made", -1):
                latest[e["name"]] = e
        out = []
        for e in sorted(latest.values(), key=lambda e: -e["made"]):
            state = "used" if e.get("first") is not None else "expired" if now > e["expires"] else "open"
            out.append({"name": e["name"], "expires": e["expires"], "made": e["made"], "state": state,
                        **({"used_at": e["first"]} if e.get("first") is not None else {})})
        return out


def link_state(entry, now):
    """Why a page view or download of this entry is refused (None: it is open)."""
    if entry is None:
        return "unknown"
    if entry.get("first") is not None:
        return None if now - entry["first"] <= GRACE else "used"
    return "expired" if now > entry["expires"] else None


def zip_name(name):
    return f"{name}_iTAK.zip"


def invite(name, host, minutes=MINUTES, folder=None, replace=False, now=None):
    """Makes name's certificate and iTAK package (tak_certs.make_package) and a one-time link to it.
    Returns {"name", "url", "qr_png" (bytes), "expires"}. Raises ValueError if the name is bad, revoked, or already
    has a certificate (unless replace)."""
    folder = Path(folder or CERTS)
    now = now or time.time()
    check_name(name)
    if not 0 < float(minutes) <= MAX_MINUTES:
        raise ValueError(f"minutes must be between 1 and {MAX_MINUTES}")
    if name in tak_enroll.revoked(folder):
        raise ValueError(f"{name} is in certs/revoked.txt: take them off it first if they are to come back")
    have = (folder / "people" / f"{name}.pem").exists() or (folder / "packages" / zip_name(name)).exists()
    if have and not replace:
        raise ValueError(f"{name} already has a certificate: choose another name, or replace it")
    tak_certs.make_package(name, host, folder)
    token, expires = Joins(folder).create(name, float(minutes), now)
    url = f"http://{host}:{JOIN_PORT}/join/{token}"
    return {"name": name, "url": url, "qr_png": qr_png.png(url, scale=8, border=4), "expires": expires}


def revoke(name, folder=None):
    """Adds name to certs/revoked.txt (picture.py turns them away when they next connect, and drops them now if it
    was asked through its 8092 API) and kills any open link. Returns {"name", "revoked", "links_killed"}."""
    folder = Path(folder or CERTS)
    check_name(name)
    added = False
    with _lock(folder / "revoked.txt"):
        if name not in tak_enroll.revoked(folder):
            path = folder / "revoked.txt"
            text = path.read_text() if path.exists() else ""
            with open(path, "a") as f:
                f.write(("" if not text or text.endswith("\n") else "\n") + name + "\n")
            added = True
    return {"name": name, "revoked": added, "links_killed": Joins(folder).kill(name)}


def people(folder=None, now=None):
    folder = Path(folder or CERTS)
    return Joins(folder).people(now or time.time(), tak_enroll.revoked(folder))


# ---------- the cockpit's calls, through picture.py's 8092 API (steer.py passes them on) ----------

def _json(status, obj):
    return status, "application/json", json.dumps(obj).encode()


def http_get(path, folder=None, now=None):
    """GET /join/people. Returns (status, content type, body) or None if the path is not ours."""
    if path != "/join/people":
        return None
    return _json(200, {"people": people(folder, now), "serving": SERVING["on"], "port": JOIN_PORT})


def http_post(path, raw, host, folder=None, now=None):
    """POST /join/invite {"name", "replace"?, "minutes"?} or /join/revoke {"name"}. Returns (status, content type,
    body) or None if the path is not ours. The invite's answer carries the QR as a data: URI."""
    if path not in ("/join/invite", "/join/revoke"):
        return None
    try:
        body = json.loads(raw or b"null")
        if not isinstance(body, dict):
            raise ValueError("not an object")
        name = body.get("name")
        check_name(name)
        if path == "/join/revoke":
            return _json(200, {"ok": True, **revoke(name, folder)})
        got = invite(name, host, float(body.get("minutes") or MINUTES), folder, bool(body.get("replace")), now)
    except (ValueError, TypeError) as e:
        return _json(400, {"error": str(e)})
    out = {"ok": True, "name": got["name"], "url": got["url"], "expires": got["expires"],
           "qr": "data:image/png;base64," + base64.b64encode(got["qr_png"]).decode()}
    if not SERVING["on"]:
        out["note"] = f"the link's port {JOIN_PORT} is not open: start picture.py with --lan"
    return _json(200, out)


# ---------- the phone's side: port 8097 ----------

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="dark">
<meta name="referrer" content="no-referrer"><title>Watch the drone</title>
<style>html,body{{margin:0;background:#0b0b0c;color:#f2f2f3;font:17px -apple-system,Inter,sans-serif}}
main{{min-height:100vh;display:flex;flex-direction:column;justify-content:center;align-items:center;gap:22px;padding:24px;box-sizing:border-box;text-align:center}}
h1{{margin:0;font-size:24px;font-weight:700}}
a{{display:block;width:100%;max-width:340px;box-sizing:border-box;background:#5ee1ff;color:#06222a;text-decoration:none;font-weight:800;font-size:20px;border-radius:16px;padding:20px}}
p{{margin:0;color:#a4a4aa}}</style></head>
<body><main><h1>Hi {name}</h1><a href="{href}" download>Open in iTAK</a><p>Tap, then choose iTAK</p></main></body></html>
"""

GONE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Link not valid</title><style>body{{margin:0;background:#0b0b0c;color:#f2f2f3;font:17px -apple-system,sans-serif;
display:grid;place-items:center;min-height:100vh;text-align:center;padding:24px;box-sizing:border-box}}</style></head>
<body><p>{text}</p></body></html>
"""
WHY = {"unknown": (404, "This link is not known. Ask for a new QR code."),
       "expired": (410, "This link has expired. Ask for a new QR code."),
       "used": (410, "This link has already been used. Ask for a new QR code."),
       "revoked": (410, "This link is no longer valid."),
       "missing": (410, "This link's file is gone. Ask for a new QR code."),
       "busy": (429, "Too many tries. Wait 15 minutes.")}


def split(path):
    """(token, file name or None) from /join/<token>[/<file>], or None."""
    parts = urlsplit(path).path.split("/")
    if len(parts) == 3 and parts[1] == "join" and parts[2]:
        return parts[2], None
    if len(parts) == 4 and parts[1] == "join" and parts[2] and parts[3]:
        return parts[2], unquote(parts[3])
    return None


def masked(path):
    got = split(path)
    if not got:
        return urlsplit(path).path[:80]
    return f"/join/{short(got[0])}" + (f"/{got[1][:60]}" if got[1] else "")


class Handler(BaseHTTPRequestHandler):
    server_version = "DroneSimJoin/1"
    timeout = 20

    def log_request(self, code="-", size="-"):
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"{stamp} {self.client_address[0]} {self.command} {masked(self.path)} {code}\n"
        with self.server.log_lock, open(self.server.log_path, "a") as f:
            f.write(line)

    def log_message(self, *args):
        pass

    def answer(self, code, body, ctype="text/html; charset=utf-8", headers=()):
        body = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def refuse(self, why):
        code, text = WHY[why]
        if why != "busy":
            self.server.limiter.failed("ip:" + self.client_address[0])
        self.answer(code, GONE.format(text=html.escape(text)))

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        got = split(self.path)
        if not got:
            return self.answer(404, GONE.format(text="Not found."))
        if self.server.limiter.blocked("ip:" + self.client_address[0]):
            return self.refuse("busy")
        token, file = got
        folder, now = self.server.folder, self.server.clock()
        joins = Joins(folder)
        entry = joins.find(token)
        if entry is None:
            return self.refuse("unknown")
        name = entry["name"]
        if name in tak_enroll.revoked(folder):
            return self.refuse("revoked")
        if file is None:                                   # the page: looking does not spend the link
            why = link_state(entry, now)
            if why:
                return self.refuse(why)
            href = f"/join/{token}/{quote(zip_name(name))}"
            return self.answer(200, PAGE.format(name=html.escape(name), href=html.escape(href)))
        if file != zip_name(name):
            return self.refuse("unknown")
        package = folder / "packages" / zip_name(name)
        if not package.exists():
            return self.refuse("missing")
        if self.command == "HEAD":                         # a peek does not spend it either
            why = link_state(entry, now)
            return self.refuse(why) if why else self.answer(200, b"", "application/zip")
        entry, why = joins.download(token, now)
        if why:
            return self.refuse(why)
        data = package.read_bytes()
        self.answer(200, data, "application/zip",
                    headers=[("Content-Disposition", f'attachment; filename="{zip_name(name)}"')])


class JoinServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.log_lock, open(self.log_path, "a") as f:
            f.write(f"{stamp} {client_address[0]} failed: {type(e).__name__}\n")


def make_server(host="0.0.0.0", port=JOIN_PORT, folder=None, log_path=None, limiter=None):
    server = JoinServer((host, port), Handler)
    server.folder, server.log_path, server.log_lock = Path(folder or CERTS), Path(log_path or LOG), threading.Lock()
    server.limiter = limiter or tak_enroll.Limiter()
    server.clock = time.time                           # the tests move it on
    return server


def start(host="0.0.0.0", port=JOIN_PORT, folder=None, log_path=None):
    """Serves the links in a background thread, for picture.py. Returns the server (server.shutdown() stops it)."""
    server = make_server(host, port, folder, log_path)
    threading.Thread(target=server.serve_forever, name="tak_join", daemon=True).start()
    SERVING["on"] = True
    return server


def main(argv=None):
    p = argparse.ArgumentParser(description="Scan to watch: one-time iTAK links for viewers.")
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("invite", help="make one person's certificate and a one-time link to it")
    i.add_argument("name")
    i.add_argument("--host", help="the address phones use to reach this Mac (default: its Wi-Fi address)")
    i.add_argument("--minutes", type=float, default=MINUTES)
    i.add_argument("--replace", action="store_true", help="remake the certificate of a name that already has one")
    r = sub.add_parser("revoke", help="cut one person off (certs/revoked.txt) and kill their link")
    r.add_argument("name")
    s = sub.add_parser("serve", help=f"serve the links on {JOIN_PORT} until Ctrl-C")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=JOIN_PORT)
    a = p.parse_args(argv)
    try:
        if a.cmd == "invite":
            got = invite(a.name, a.host or tak_certs.this_macs_address(), a.minutes, replace=a.replace)
            out = CERTS / "invites"
            out.mkdir(exist_ok=True)
            out.chmod(0o700)
            png = out / f"{a.name}_join.png"
            png.write_bytes(got["qr_png"])
            png.chmod(0o600)
            print(f"link for {a.name} (good for {a.minutes:g} min, one download): {got['url']}\n  QR: {png}")
        elif a.cmd == "revoke":
            print(revoke(a.name))
        else:
            server = make_server(a.host, a.port)
            print(f"join links on {a.host}:{a.port}; requests go to {LOG.name}. Ctrl-C to stop.", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    except ValueError as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
