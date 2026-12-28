"""Checks for export.py: KML / GPX export, the find share page, the OS grid reference and CalTopo live tracking,
and its hooks in picture.py. No simulator, network or CalTopo account needed.

    .venv/bin/python -m unittest discover tests
"""
import asyncio
import http.client
import io
import json
import socket
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import export  # noqa: E402
import picture  # noqa: E402

NOW = 1798300000.0
K = "{http://www.opengis.net/kml/2.2}"
G = "{http://www.topografix.com/GPX/1/1}"
FINDS = {"finds": [
    {"n": 1, "lat": 56.79685, "lon": -5.00360, "ground_h": 1340.0, "uncertainty": 6.0, "state": "confirmed",
     "kind": "person", "label": "person", "colour": "red", "sightings": 4, "best_score": 0.81, "drone": 0,
     "first_seen": NOW - 100, "last_seen": NOW - 10, "by": "Kwaw"},
    {"n": 2, "lat": 56.7970, "lon": -5.0040, "ground_h": 1330.0, "uncertainty": 12.0, "state": "possible",
     "kind": "clue", "label": "backpack", "colour": "blue", "sightings": 1, "best_score": 0.4, "drone": 1,
     "first_seen": NOW - 50, "last_seen": NOW - 50},
    {"n": 3, "lat": 56.7975, "lon": -5.0050, "ground_h": 1320.0, "uncertainty": 9.0, "state": "false",
     "sightings": 2, "best_score": 0.3, "drone": 0, "first_seen": NOW - 900, "last_seen": NOW - 800},
    {"n": 4, "lat": None, "lon": None, "state": "possible", "last_seen": NOW}]}       # no position: left out
POLY = [[56.796, -5.006], [56.796, -5.002], [56.798, -5.002], [56.798, -5.006]]
LOG_LINES = [
    {"time": NOW - 1000, "event": "requested", "id": "old1", "drone": 0, "name": "SEARCH 30", "height": 30.0,
     "covered": 0.0, "polygon": POLY},
    {"time": NOW - 900, "event": "done", "id": "old1", "drone": 0, "name": "SEARCH 30", "height": 30.0, "covered": 0.92},
    {"time": NOW - 200, "event": "requested", "id": "live1", "drone": 0, "name": "SEARCH 40", "height": 40.0,
     "covered": 0.0, "polygon": POLY},
]
COCKPIT = {"drone": 0, "search": {"id": "live1", "drone": 0, "name": "SEARCH 40", "state": "FLYING", "height": 40.0,
                                  "polygon": POLY, "plan": {"waypoints": [[56.796, -5.006], [56.796, -5.002], [56.797, -5.002]]},
                                  "progress": {"covered": 0.35}, "times": {"requested": NOW - 200}},
           "covered": [[[56.796, -5.006], [56.796, -5.004], [56.797, -5.004], [56.797, -5.006]]]}


class FakeFinds:
    def listing(self, now):
        return FINDS


class FakePicture:
    def __init__(self):
        self.finds = FakeFinds()
        self.tracks = export.Tracks()
        for i in range(5):
            self.tracks.add("x500", "X500 (sim)", 56.796 + i * 0.0002, -5.004, 1380.0 + i, NOW - 300 + i * 5)
        self.tracks.add("x500", "X500 (sim)", 56.799, -5.004, 1390.0, NOW - 100)          # after a 3-minute gap


def log_file():
    path = Path(tempfile.mkdtemp()) / "searches.log"
    path.write_text("".join(json.dumps(line) + "\n" for line in LOG_LINES) + "not json\n")
    return path


def get(path, log=None):
    return export.http_get(FakePicture(), path, NOW, fetch=lambda base: COCKPIT, cockpits=["http://127.0.0.1:8091"],
                           log=log or log_file())


class Grid(unittest.TestCase):
    def assertNear(self, ref, east, north, metres):
        letters, e, n = ref.split()
        offsets = {"NN": (200000, 700000), "TQ": (500000, 100000), "TG": (600000, 300000), "SV": (0, 0), "HU": (400000, 1100000)}
        self.assertIn(letters, offsets)
        self.assertLess(abs(offsets[letters][0] + int(e) - east), metres, ref)
        self.assertLess(abs(offsets[letters][1] + int(n) - north), metres, ref)

    def test_ben_nevis_summit(self):
        self.assertNear(export.grid_ref(56.79685, -5.00360), 216667, 771283, 5)     # NN 16667 71283

    def test_caister_water_tower_the_os_worked_example(self):
        # Ordnance Survey's guide, annex C: 52°39'28.8282"N 1°42'57.8663"E is E 651409.903 N 313177.270 (OSTN15)
        lat, lon = 52 + 39 / 60 + 28.8282 / 3600, 1 + 42 / 60 + 57.8663 / 3600
        self.assertNear(export.grid_ref(lat, lon), 651409.9, 313177.3, 6)

    def test_ten_figure_format(self):
        self.assertRegex(export.grid_ref(51.501009, -0.141588), r"^TQ \d{5} \d{5}$")
        self.assertRegex(export.grid_ref(51.501009, -0.141588, digits=6), r"^TQ \d{3} \d{3}$")

    def test_outside_great_britain_there_is_none(self):
        for lat, lon in ((35.68, 139.76), (53.35, -6.26), (54.6, -5.93), (49.45, -2.55), (40.7, -74.0), (5.6, -0.19)):
            self.assertIsNone(export.grid_ref(lat, lon), (lat, lon))            # Tokyo, Dublin, Belfast, Guernsey...
        self.assertIsNotNone(export.grid_ref(55.3, -5.8))                       # but the Mull of Kintyre is Scotland
        self.assertIsNotNone(export.grid_ref(57.1497, -2.0943))                 # and Aberdeen


class Kml(unittest.TestCase):
    def setUp(self):
        status, kind, body, headers = get("/export.kml")
        self.assertEqual(status, 200)
        self.assertEqual(kind, "application/vnd.google-earth.kml+xml")
        self.assertIn("attachment", headers["Content-Disposition"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)          # no web page may read it
        self.root = ET.fromstring(body)

    def test_is_kml_2_2_with_the_three_folders(self):
        self.assertEqual(self.root.tag, K + "kml")
        doc = self.root.find(K + "Document")
        self.assertEqual([f.findtext(K + "name") for f in doc.findall(K + "Folder")], ["Finds", "Searches", "Drone tracks"])
        allowed = {"kml", "Document", "name", "description", "Style", "IconStyle", "LabelStyle", "LineStyle", "PolyStyle",
                   "color", "width", "fill", "Folder", "Placemark", "TimeStamp", "when", "TimeSpan", "begin", "end",
                   "styleUrl", "Point", "LineString", "Polygon", "MultiGeometry", "outerBoundaryIs", "LinearRing",
                   "coordinates", "altitudeMode"}
        self.assertEqual({e.tag.removeprefix(K) for e in self.root.iter()} - allowed, set())
        styles = {s.get("id") for s in doc.findall(K + "Style")}
        for url in self.root.iter(K + "styleUrl"):
            self.assertIn(url.text[1:], styles)

    def test_finds_coloured_by_state_and_named(self):
        doc = self.root.find(K + "Document")
        colour = {s.get("id"): s.findtext(f"{K}IconStyle/{K}color") for s in doc.findall(K + "Style")}
        self.assertEqual(colour["find-confirmed"], "ff303bff")          # red
        self.assertEqual(colour["find-possible"], "ff00d6ff")           # yellow
        self.assertEqual(colour["find-false"], "ff7d7777")              # grey
        marks = {p.findtext(K + "name"): p for p in doc.find(K + "Folder").findall(K + "Placemark")}
        self.assertEqual(set(marks), {"Person #1", "Clue? #2: blue backpack", "False alarm #3"})
        self.assertEqual(marks["Person #1"].findtext(K + "styleUrl"), "#find-confirmed")
        self.assertEqual(marks["False alarm #3"].findtext(K + "styleUrl"), "#find-false")
        lon, lat, _ = map(float, marks["Person #1"].findtext(f"{K}Point/{K}coordinates").split(","))
        self.assertAlmostEqual(lat, 56.79685)
        self.assertAlmostEqual(lon, -5.00360)                            # KML is lon,lat
        self.assertIn("±6 m", marks["Person #1"].findtext(K + "description"))

    def test_searches_have_area_plan_and_covered(self):
        searches = self.root.findall(f"{K}Document/{K}Folder")[1].findall(K + "Folder")
        names = [s.findtext(K + "name") for s in searches]
        self.assertEqual(names, ["SEARCH 30 (drone 0, done, 92% covered)", "SEARCH 40 (drone 0, flying, 35% covered)"])
        live = {p.findtext(K + "name"): p for p in searches[1].findall(K + "Placemark")}
        self.assertEqual(set(live), {"SEARCH 40 area", "SEARCH 40 plan", "SEARCH 40 covered"})
        ring = live["SEARCH 40 area"].findtext(f".//{K}coordinates").split()
        self.assertEqual(ring[0], ring[-1])                               # closed
        self.assertEqual(len(ring), 5)
        self.assertEqual(len(live["SEARCH 40 plan"].findtext(f".//{K}coordinates").split()), 3)
        self.assertEqual(len(live["SEARCH 40 covered"].findall(f".//{K}Polygon")), 1)
        old = {p.findtext(K + "name") for p in searches[0].findall(K + "Placemark")}
        self.assertEqual(old, {"SEARCH 30 area"})                         # the log keeps no plan

    def test_tracks_cut_at_a_gap_with_heights(self):
        tracks = self.root.findall(f"{K}Document/{K}Folder")[2].findall(K + "Placemark")
        self.assertEqual(len(tracks), 2)
        first = tracks[0].findtext(f".//{K}coordinates").split()
        self.assertEqual(len(first), 5)
        self.assertEqual(first[0].split(",")[2], "1380.0")
        self.assertEqual(tracks[0].findtext(f".//{K}altitudeMode"), "absolute")
        self.assertEqual(len(tracks[1].findtext(f".//{K}coordinates").split()), 2)    # a lone point, drawn twice


class Gpx(unittest.TestCase):
    def test_is_gpx_1_1_in_schema_order(self):
        status, kind, body, _ = get("/export.gpx")
        self.assertEqual((status, kind), (200, "application/gpx+xml"))
        root = ET.fromstring(body)
        self.assertEqual(root.tag, G + "gpx")
        self.assertEqual(root.get("version"), "1.1")
        tags = [c.tag.removeprefix(G) for c in root]
        order = ["metadata", "wpt", "rte", "trk"]
        self.assertEqual(tags, sorted(tags, key=order.index))             # metadata, wpt*, rte*, trk*
        wpt_order = ["ele", "time", "name", "desc", "sym", "type"]
        for w in root.findall(G + "wpt"):
            kids = [c.tag.removeprefix(G) for c in w]
            self.assertEqual(kids, sorted(kids, key=wpt_order.index))
        names = {w.findtext(G + "name"): w for w in root.findall(G + "wpt")}
        self.assertEqual(names["Person #1"].findtext(G + "sym"), "Flag, Red")
        self.assertEqual(names["Clue? #2: blue backpack"].findtext(G + "sym"), "Flag, Yellow")
        self.assertEqual(float(names["Person #1"].get("lat")), 56.79685)
        self.assertEqual([r.findtext(G + "name") for r in root.findall(G + "rte")], ["SEARCH 40 plan"])
        trks = [t.findtext(G + "name") for t in root.findall(G + "trk")]
        self.assertEqual(trks, ["SEARCH 30 area", "SEARCH 40 area", "SEARCH 40 covered", "X500 (sim) track", "X500 (sim) track"])
        pt = root.find(f"{G}trk[{G}type='drone track']/{G}trkseg/{G}trkpt")
        self.assertEqual([c.tag.removeprefix(G) for c in pt], ["ele", "time"])
        self.assertEqual(pt.findtext(G + "time"), export.utc(NOW - 300))

    def test_since_keeps_only_what_is_newer(self):
        root = ET.fromstring(get(f"/export.gpx?since={NOW - 150:.0f}")[2])
        self.assertEqual({w.findtext(G + "name") for w in root.findall(G + "wpt")}, {"Person #1", "Clue? #2: blue backpack"})
        trks = [t.findtext(G + "name") for t in root.findall(G + "trk")]
        self.assertEqual(trks, ["SEARCH 40 area", "SEARCH 40 covered", "X500 (sim) track"])
        self.assertEqual(get("/export.gpx?since=soon")[0], 400)

    def test_no_searches_log_and_no_cockpit_still_exports(self):
        empty = export.http_get(FakePicture(), "/export.kml", NOW, fetch=lambda base: None, cockpits=["x"],
                                log=Path(tempfile.mkdtemp()) / "none.log")
        self.assertEqual(empty[0], 200)
        ET.fromstring(empty[2])


class Share(unittest.TestCase):
    def test_share_page_has_every_way_to_say_where(self):
        status, kind, body, headers = get("/finds/1/share")
        self.assertEqual((status, kind), (200, "text/html; charset=utf-8"))
        page = body.decode()
        self.assertIn("56.796850, -5.003600", page)
        self.assertIn('href="geo:56.796850,-5.003600"', page)
        self.assertIn("NN 1667", page)                                   # the OS grid reference
        self.assertIn("https://www.google.com/maps/search/?api=1&amp;query=56.796850,-5.003600", page)
        self.assertIn("https://maps.apple.com/?ll=56.796850,-5.003600", page)
        self.assertIn("https://wa.me/?text=", page)
        self.assertNotIn("<script", page)
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])

    def test_outside_gb_no_grid_and_names_escaped(self):
        f = {**FINDS["finds"][1], "lat": 35.68, "lon": 139.76, "colour": "<b>red</b>"}
        page = export.share_page(f).decode()
        self.assertNotIn("OS grid", page)
        self.assertNotIn("<b>red", page)
        self.assertIn("&lt;b&gt;red", page)

    def test_unknown_find_and_other_paths(self):
        self.assertEqual(get("/finds/99/share")[0], 404)
        self.assertEqual(get("/finds/4/share")[0], 404)                   # no position yet
        self.assertIsNone(get("/finds"))
        self.assertIsNone(get("/finds/1.jpg"))
        self.assertIsNone(get("/export.kml/../x"))


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class CalTopo(unittest.TestCase):
    def test_key_file(self):
        folder = Path(tempfile.mkdtemp())
        self.assertIsNone(export.caltopo_key(folder / "caltopo.txt"))            # no file: off
        (folder / "caltopo.txt").write_text("\n")
        self.assertIsNone(export.caltopo_key(folder / "caltopo.txt"))
        (folder / "caltopo.txt").write_text("../evil?x=1\n")
        self.assertIsNone(export.caltopo_key(folder / "caltopo.txt"))            # not a key: off
        (folder / "caltopo.txt").write_text("SARTEAM_7\n# notes\n")
        self.assertEqual(export.caltopo_key(folder / "caltopo.txt"), "SARTEAM_7")

    def test_each_drone_every_ten_seconds_positions_only(self):
        asked, said = [], []

        def opener(url, timeout):
            asked.append(url)
            return FakeResponse(b"ok")
        sender = export.CalTopo("SARTEAM", opener, say=lambda *a, **k: said.append(a[0]))
        drones = [("X500 (sim)", {"lat": 56.79685, "lon": -5.0036, "amsl": 1400}), ("X500-2 (sim)", {"lat": None}),
                  ("X500-3 (sim)", {"lat": 56.8, "lon": -5.0})]
        self.assertEqual(sender.send(drones, NOW), 2)
        self.assertEqual(sender.send(drones, NOW + 5), 0)                  # not yet: every 10 s
        self.assertEqual(sender.send(drones, NOW + 10), 2)
        url = urllib.parse.urlsplit(asked[0])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "caltopo.com", "/api/v1/position/report/SARTEAM"))
        self.assertEqual(urllib.parse.parse_qs(url.query), {"id": ["X500-sim"], "lat": ["56.796850"], "lng": ["-5.003600"]})
        self.assertIn("id=X500-3-sim", asked[1])
        self.assertEqual(said, ["  CalTopo tracking: sending"])

    def test_errors_never_show_the_key(self):
        said = []

        def opener(url, timeout):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        sender = export.CalTopo("SECRETKEY", opener, say=lambda *a, **k: said.append(a[0]))
        self.assertEqual(sender.send([("X500 (sim)", {"lat": 1.0, "lon": 2.0})], NOW), 0)
        self.assertEqual(said, ["  CalTopo tracking: not sent (401)"])
        self.assertNotIn("SECRETKEY", " ".join(said))

    def test_loop_is_off_without_a_key(self):
        with unittest.mock.patch.object(export, "caltopo_key", return_value=None):
            asyncio.run(asyncio.wait_for(export.caltopo_loop(lambda: [], opener=None), 1))     # returns at once

    def test_caltopo_txt_is_gitignored(self):
        self.assertIn("caltopo.txt", (Path(__file__).parent.parent / ".gitignore").read_text().split())


class Tracks(unittest.TestCase):
    def test_spacing_and_thinning(self):
        t = export.Tracks(spacing=5.0, most=100)
        t.add("a", "A", 50.0, 0.0, 10.0, NOW)
        t.add("a", "A", 50.00001, 0.0, 10.0, NOW + 1)               # 1 m: not kept
        for i in range(1, 300):
            t.add("a", "A", 50.0 + i * 0.0001, 0.0, 10.0, NOW + i)
        (name, seg), = t.segments()
        self.assertEqual(name, "A")
        self.assertLessEqual(len(seg), 100)
        self.assertEqual(seg[-1][0], NOW + 299)                        # the newest are kept whole
        t.add("a", "A", None, None, None, NOW + 400)
        self.assertEqual(len(t.segments()), 1)
        t.add("a", "A", 50.0, 0.0, 10.0, NOW + 400)                    # after 100 s quiet: a new piece
        for i in range(1, 300):
            t.add("a", "A", 50.0 + i * 0.0001, 0.0, 10.0, NOW + 400 + i)
        self.assertEqual(len(t.segments()), 2)                         # thinning never merges or splits pieces
        for i in range(100):                                           # hovering for 100 s, then moving on: one piece
            t.add("a", "A", 50.03, 0.0, 10.0, NOW + 700 + i)
        t.add("a", "A", 50.031, 0.0, 10.0, NOW + 800)
        self.assertEqual(len(t.segments()), 2)


class PictureHooks(unittest.TestCase):
    def test_picture_records_the_whole_track(self):
        p = picture.Picture(50.3, "aberdeen")
        tel = {"lat": 57.1553, "lon": -2.078, "amsl": 37.6, "height": 30.0, "heading": 0.0, "in_air": True}
        p.drone_shapes(tel, NOW)
        p.drone_shapes({**tel, "lat": 57.1563}, NOW + 1)
        (name, seg), = p.tracks.segments()
        self.assertEqual(name, "X500 (sim)")
        self.assertEqual([round(pt[3], 1) for pt in seg], [37.6, 37.6])   # heights above sea level

    def test_http_routes_on_the_hub(self):
        p = picture.Picture(50.3, "aberdeen")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with unittest.mock.patch.object(picture, "HTTP_HOSTS", {f"127.0.0.1:{port}"}), \
                unittest.mock.patch.object(export.tak_search, "fetch", return_value=None):
            picture.serve_listing(p, port)
            time.sleep(0.2)

            def ask(path, host=f"127.0.0.1:{port}"):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", path, headers={"Host": host})
                r = c.getresponse()
                return r.status, dict(r.getheaders()), r.read()
            status, headers, body = ask("/export.gpx")
            self.assertEqual(status, 200)
            self.assertEqual(ET.fromstring(body).tag, G + "gpx")
            self.assertIn("attachment", headers["Content-Disposition"])
            self.assertEqual(ask("/export.kml", host="evil.example:80")[0], 403)    # Host-checked
            self.assertEqual(ask("/finds/1/share")[0], 404)
            self.assertEqual(ask("/finds")[0], 200)                                  # the finds list still answers


if __name__ == "__main__":
    unittest.main()
