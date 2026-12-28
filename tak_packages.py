"""Each find goes to the phones with its picture, for review in iTAK: a small data package (a zip with the find's
marker and the camera's picture of it, tied together by the marker's uid), offered to every phone with a file-share
event (b-f-t-r) on the CoT port. The phone fetches the zip over HTTPS on 8443 with the same certificate it joins with,
and the picture shows under the "Person? #n" marker. Answers still go by chat: "confirm n", "false n", "look n".

    GET/HEAD https://<this Mac>:8443/Marti/sync/content?hash=<sha256>    the package (phones with our certificates only)

How TAK apps package and fetch files (ATAK-CIV's MissionPackageManifest and FileTransfer, TAK Server's Marti sync API;
see reports/iTAK capabilities review.md). iTAK is closed source: every request it makes on 8443 is written to
packages.log (path and answer, never a body), to learn what it asks for.
"""
import hashlib
import io
import json
import re
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.sax.saxutils import quoteattr

import finds
import tak_finds
import tak_shapes

PORT = 8443
LOG = Path(__file__).parent / "packages.log"
KEEP = 200                     # packages held for download (the oldest go first)
OFFER_STALE = 600              # seconds a phone may still act on an offer


def manifest(package_uid, name, marker_uid, entries):
    """ATAK's MissionPackageManifest v2: every entry tied to the marker's uid, so the picture is its attachment."""
    contents = "".join(f'<Content ignore="false" zipEntry={quoteattr(e)}><Parameter name="uid" value={quoteattr(marker_uid)}/>'
                       f'</Content>' for e in entries)
    return (f'<MissionPackageManifest version="2"><Configuration><Parameter name="uid" value={quoteattr(package_uid)}/>'
            f'<Parameter name="name" value={quoteattr(name)}/><Parameter name="onReceiveDelete" value="false"/>'
            f'</Configuration><Contents>{contents}</Contents></MissionPackageManifest>')


def package(marker_uid, marker_xml, picture_jpg, name):
    """The zip: MANIFEST/manifest.xml, <uid>/<uid>.cot (the marker) and <uid>/<name>.jpg (the picture). Fixed
    timestamps, so the same find and picture always make the same bytes (and the same hash)."""
    cot, jpg = f"{marker_uid}/{marker_uid}.cot", f"{marker_uid}/{re.sub(r'[^A-Za-z0-9_-]', '_', name)}.jpg"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for entry, data in ((cot, marker_xml.encode()), (jpg, picture_jpg),
                            ("MANIFEST/manifest.xml", manifest(f"{marker_uid}.package", name, marker_uid, [cot, jpg]).encode())):
            info = zipfile.ZipInfo(entry, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if entry.endswith(".jpg") else zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return out.getvalue()


def offer(data, filename, name, host, sender_uid, sender_callsign, now, port=PORT):
    """The file-share event that tells the phones a package is ready (all seven fileshare attributes are required)."""
    sha = hashlib.sha256(data).hexdigest()
    url = f"https://{host}:{port}/Marti/sync/content?hash={sha}"
    return (f'<event version="2.0" uid={quoteattr(f"{sender_uid}.share.{sha[:12]}")} type="b-f-t-r" how="h-e" '
            f'time="{tak_shapes.stamp(now)}" start="{tak_shapes.stamp(now)}" stale="{tak_shapes.stamp(now + OFFER_STALE)}">'
            f'<point lat="0.0" lon="0.0" hae="0.0" ce="9999999.0" le="9999999.0"/><detail>'
            f'<fileshare filename={quoteattr(filename)} senderUrl={quoteattr(url)} sizeInBytes="{len(data)}" '
            f'sha256="{sha}" senderUid={quoteattr(sender_uid)} senderCallsign={quoteattr(sender_callsign)} name={quoteattr(name)}/>'
            f'<ackrequest uid={quoteattr(f"{sender_uid}.ack.{sha[:12]}")} ackrequested="true" tag={quoteattr(name)}/>'
            f'</detail></event>')


class Packages:
    """The finds' packages: made once a find is shared with the phones and has a picture, kept for download."""

    def __init__(self, log=LOG):
        self.store = {}                # sha256 -> (bytes, filename, when)
        self.offers = {}               # find n -> (picture name, the offer event)
        self.lock = threading.Lock()
        self.log = Path(log)

    def update(self, hub, now, geoid, host):
        """New offers for finds the phones can see (possible or confirmed) whose picture is new; [] without a host."""
        if not host:
            return []
        out = []
        for d in hub.book.listing():
            f = finds.Find(**d)
            if f.state not in (finds.POSSIBLE, finds.CONFIRMED) or not f.snapshot:
                continue
            if (self.offers.get(f.n) or (None,))[0] == f.snapshot:
                continue
            path = hub.snapshot_path(f.n)
            if path is None:
                continue
            uid = tak_finds.find_uid(f)
            name = tak_finds.callsign(f)
            data = package(uid, tak_finds.find_marker(f, now, geoid), path.read_bytes(), name)
            drone_uid, drone_name = tak_finds.drone_names(f.drone)
            event = offer(data, f"find_{f.n}.zip", name, host, drone_uid, drone_name, now)
            with self.lock:
                self.store[hashlib.sha256(data).hexdigest()] = (data, f"find_{f.n}.zip", now)
                while len(self.store) > KEEP:
                    self.store.pop(min(self.store, key=lambda k: self.store[k][2]))
            self.offers[f.n] = (f.snapshot, event)
            out.append(event)
        return out

    def current(self):
        """The offers still worth making, for a phone that has just joined."""
        return [event for _, event in self.offers.values()]

    def get(self, sha):
        with self.lock:
            return self.store.get(sha)

    def note(self, line):
        try:
            with self.log.open("a") as f:
                f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **line}) + "\n")
        except OSError:
            pass


def serve(packages, ctx, port=PORT, host="0.0.0.0", name_of=None):
    """The HTTPS port phones fetch packages from: ctx is picture.py's TLS context (our CA's certificates required).
    Only GET/HEAD of a package by its hash; anything else is logged and answered 404. Returns the server."""
    class Handler(BaseHTTPRequestHandler):
        def answer(self, body):
            url = urlsplit(self.path)
            who = name_of(self.connection.getpeercert()) if name_of else None
            found = None
            if url.path == "/Marti/sync/content":
                sha = (parse_qs(url.query).get("hash") or [""])[0].lower()
                found = packages.get(sha) if re.fullmatch(r"[0-9a-f]{64}", sha) else None
            packages.note({"who": who, "method": self.command, "path": url.path, "status": 200 if found else 404})
            if not found:
                return self.send_error(404)
            data, filename, _ = found
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            if body:
                self.wfile.write(data)

        def do_GET(self):
            self.answer(True)

        def do_HEAD(self):
            self.answer(False)

        def do_POST(self):            # uploads (a phone sharing a photo) are not taken yet: logged so we learn the shape
            packages.note({"who": name_of(self.connection.getpeercert()) if name_of else None, "method": "POST",
                           "path": urlsplit(self.path).path, "status": 404})
            self.send_error(404)

        def log_message(self, *a):
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):
            sock, addr = self.socket.accept()
            sock.settimeout(10)
            return ctx.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr   # in the handler thread

        def handle_error(self, request, client_address):     # a phone without our certificate: turned away quietly
            packages.note({"who": None, "method": "-", "path": f"refused {client_address[0]}", "status": 0})

    server = Server((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
