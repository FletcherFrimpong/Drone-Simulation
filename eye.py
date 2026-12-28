"""The drone's eye: Google's photo-real 3D city seen from the flying drone, on a phone beside iTAK.

Open http://<this Mac>:8093 in the phone's Safari while the drone flies. The phone draws Google's 3D map itself (through
Google's own Maps JavaScript API, with Google's logo and credits), from the drone's live position, height and heading.
Nothing of Google's is recorded or sent on: only the drone's position travels, from the cockpit to the phone.

This program only shows. It cannot fly the drone: the cockpit (steer.py, which can) stays on this Mac alone, and this
asks it for the drone's position the way any page on this Mac could. It answers on the Wi-Fi, so anyone on that Wi-Fi
can watch the view, and the page carries the Google Maps key (as the cockpit's page does) for their browser to use.
/open is the same view drawn from open map data instead (eye_open.html: no key, and it may be recorded and streamed).
"""
import json
import socket
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).parent
PORT = 8093
COCKPIT = "http://127.0.0.1:8091/status"
SHOWN = ("lat", "lon", "height", "amsl", "heading", "pitch", "roll", "armed", "in_air", "vn", "ve", "climb", "yaw_rate", "speed")


def lan_address():
    """This Mac's address on the Wi-Fi, as phones reach it (no packet is sent: it only asks which way out is used)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
        except OSError:
            return None


def hosts():
    """The names this page may be asked for by: a website that points its own name at this Mac gets nothing."""
    names = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
    lan = lan_address()
    if lan:
        names.add(f"{lan}:{PORT}")
    return names


def own_page(headers):
    """Whether a request comes from this program's own page. Browsers say so in Sec-Fetch-Site, but only to secure or
    localhost addresses: a phone on the Wi-Fi asks over plain http, so there the Referer must be this page's own address.
    A page elsewhere can hide its Referer but cannot fake ours, and a request with neither gets nothing."""
    site = headers.get("Sec-Fetch-Site")
    if site is not None:
        return site in ("same-origin", "none")
    referer = headers.get("Referer") or ""
    return any(referer.startswith(f"http://{h}/") for h in hosts())


def pose(status):
    """Only where the drone is and how it is moving, from the cockpit's /status: nothing else of the cockpit's."""
    tel = (status or {}).get("tel") or {}
    out = {k: tel[k] for k in SHOWN if k in tel}
    out["link"] = bool((status or {}).get("link")) and bool(tel)
    return out


def ask_cockpit():
    try:
        with urllib.request.urlopen(COCKPIT, timeout=2) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else body.encode())

    def do_GET(self):
        if self.headers.get("Host") not in hosts():
            return self.send_error(403)
        path = self.path.split("?")[0]
        if path in ("/", "/eye"):
            self.reply((HERE / "eye.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/open":
            # the same view from open map data (OpenStreetMap, MapLibre), which may be recorded: open_stream.py does
            self.reply((HERE / "eye_open.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/pose":
            self.reply(json.dumps(pose(ask_cockpit())))
        elif path == "/gkey.js":
            # only to this page itself: another website could otherwise load this script and read the key
            if not own_page(self.headers):
                return self.send_error(403)
            kept = HERE / ".google_maps_key"
            self.reply("window.GKEY=" + json.dumps(kept.read_text().strip() if kept.exists() else "") + ";", "text/javascript")
        else:
            self.send_error(404)


if __name__ == "__main__":
    lan = lan_address()
    print(f"drone's eye: http://{lan or 'this-mac'}:{PORT} (open it in the phone's Safari)", flush=True)
    try:
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
