"""wpml.py: a search plan as a DJI WPML route (KMZ) and the area as a KML polygon. No network, no simulator.

What these tests check: the files are well-formed XML in the right namespaces, have the elements DJI's specification
marks required, put longitude before latitude, number waypoints from 0, and sit at the paths DJI names in the KMZ.
What they cannot check: that DJI Pilot 2 imports the file and an aircraft flies it (no DJI software or drone here).
"""
import io
import json
import unittest
import xml.etree.ElementTree as ET
import zipfile
from unittest import mock

import search_plan
import wpml

K, W = "{http://www.opengis.net/kml/2.2}", "{http://www.dji.com/wpmz/1.0.2}"
SQUARE = [(35.680, 139.760), (35.682, 139.760), (35.682, 139.763), (35.680, 139.763)]   # about 270 x 220 m in Tokyo
MISSION_REQUIRED = ("flyToWaylineMode", "finishAction", "exitOnRCLost", "takeOffSecurityHeight", "globalTransitionalSpeed",
                    "globalRTHHeight", "droneInfo", "payloadInfo")


def unzip(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    return z, ET.fromstring(z.read("wpmz/template.kml")), ET.fromstring(z.read("wpmz/waylines.wpml"))


def text(el, path):
    found = el.find(path.replace("wpml:", W).replace("kml:", K))
    return None if found is None else found.text


class Route(unittest.TestCase):
    def setUp(self):
        self.plan = search_plan.plan(SQUARE, 40)
        self.data = wpml.kmz(self.plan["waypoints"], 40, now_ms=1_700_000_000_000)
        self.zip, self.template, self.waylines = unzip(self.data)

    def test_kmz_layout(self):
        self.assertEqual(self.zip.namelist(), ["wpmz/template.kml", "wpmz/waylines.wpml", "wpmz/res/"])
        self.assertIsNone(self.zip.testzip())
        for name in ("wpmz/template.kml", "wpmz/waylines.wpml"):
            self.assertTrue(self.zip.read(name).startswith(b'<?xml version="1.0" encoding="UTF-8"?>'))

    def test_namespaces_and_root(self):
        for root in (self.template, self.waylines):
            self.assertEqual(root.tag, K + "kml")
            self.assertEqual(len(root.findall(K + "Document")), 1)
        raw = self.zip.read("wpmz/waylines.wpml").decode()
        self.assertIn('xmlns="http://www.opengis.net/kml/2.2"', raw)
        self.assertIn('xmlns:wpml="http://www.dji.com/wpmz/1.0.2"', raw)

    def test_required_mission_config(self):
        for root in (self.template, self.waylines):
            cfg = root.find(f"{K}Document/{W}missionConfig")
            for tag in MISSION_REQUIRED:
                self.assertIsNotNone(cfg.find(W + tag), tag)
            self.assertEqual(text(cfg, "wpml:droneInfo/wpml:droneEnumValue"), "77")      # Mavic 3 Thermal by default
            self.assertEqual(text(cfg, "wpml:droneInfo/wpml:droneSubEnumValue"), "1")
            self.assertEqual(text(cfg, "wpml:payloadInfo/wpml:payloadEnumValue"), "67")
            self.assertEqual(text(cfg, "wpml:executeRCLostAction"), "goBack")          # required with executeLostAction

    def test_template_folder(self):
        folder = self.template.find(f"{K}Document/{K}Folder")
        self.assertEqual(text(folder, "wpml:templateType"), "waypoint")
        self.assertEqual(text(folder, "wpml:templateId"), "0")
        self.assertEqual(text(folder, "wpml:waylineCoordinateSysParam/wpml:heightMode"), "relativeToStartPoint")
        self.assertEqual(text(folder, "wpml:waylineCoordinateSysParam/wpml:coordinateMode"), "WGS84")
        self.assertEqual((text(folder, "wpml:autoFlightSpeed"), text(folder, "wpml:globalHeight")), ("6", "40"))
        for tag in ("gimbalPitchMode", "globalWaypointHeadingParam", "globalWaypointTurnMode", "payloadParam"):
            self.assertIsNotNone(folder.find(W + tag), tag)
        for pm in folder.findall(K + "Placemark"):
            for tag in ("index", "useGlobalHeight", "useGlobalSpeed", "useGlobalHeadingParam", "useGlobalTurnParam"):
                self.assertIsNotNone(pm.find(W + tag), tag)
            self.assertEqual(text(pm, "wpml:gimbalPitchAngle"), "-45")

    def test_waylines_folder_and_placemarks(self):
        folder = self.waylines.find(f"{K}Document/{K}Folder")
        self.assertEqual([text(folder, f"wpml:{t}") for t in ("templateId", "waylineId", "executeHeightMode", "autoFlightSpeed")],
                         ["0", "0", "relativeToStartPoint", "6"])
        marks = folder.findall(K + "Placemark")
        self.assertEqual([int(text(p, "wpml:index")) for p in marks], list(range(len(marks))))     # 0, 1, 2 ... no gaps
        for pm in marks:
            self.assertEqual((text(pm, "wpml:executeHeight"), text(pm, "wpml:waypointSpeed")), ("40", "6"))
            self.assertEqual(text(pm, "wpml:waypointHeadingParam/wpml:waypointHeadingMode"), "followWayline")
            self.assertEqual(text(pm, "wpml:waypointTurnParam/wpml:waypointTurnMode"), "toPointAndStopWithDiscontinuityCurvature")
        self.assertEqual(len(marks), len(self.template.findall(f"{K}Document/{K}Folder/{K}Placemark")))

    def test_coordinates_are_longitude_then_latitude_in_flying_order(self):
        marks = self.waylines.findall(f"{K}Document/{K}Folder/{K}Placemark")
        got = [tuple(map(float, text(p, "kml:Point/kml:coordinates").split(","))) for p in marks]
        want = wpml.route_points(self.plan["waypoints"])
        self.assertEqual(len(got), len(want))
        for (lon, lat), (wlat, wlon) in zip(got, want):
            self.assertAlmostEqual(lon, wlon, places=7)
            self.assertAlmostEqual(lat, wlat, places=7)
            self.assertTrue(139 < lon < 140 and 35 < lat < 36)        # Tokyo: a swapped pair would fail here

    def test_video_starts_at_the_first_waypoint_and_stops_at_the_last(self):
        marks = self.waylines.findall(f"{K}Document/{K}Folder/{K}Placemark")
        funcs = lambda pm: [a.text for a in pm.iter(W + "actionActuatorFunc")]
        self.assertEqual(funcs(marks[0]), ["gimbalRotate", "startRecord"])
        self.assertEqual(funcs(marks[-1]), ["stopRecord"])
        self.assertTrue(all(funcs(pm) == [] for pm in marks[1:-1]))
        self.assertEqual(text(marks[0], ".//wpml:gimbalPitchRotateAngle"), "-45")
        self.assertEqual(text(marks[0], ".//wpml:payloadLensIndex"), "wide,ir")
        ids = [int(g.find(W + "actionGroupId").text) for g in self.waylines.iter(W + "actionGroup")]
        self.assertEqual(len(ids), len(set(ids)))                     # unique within the file

    def test_photos_every_so_many_metres(self):
        _, _, waylines = unzip(wpml.kmz(self.plan["waypoints"], 40, capture="photo", photo_every_m=20, drone="m30"))
        first = waylines.find(f"{K}Document/{K}Folder/{K}Placemark")
        groups = first.findall(W + "actionGroup")
        last = len(waylines.findall(f"{K}Document/{K}Folder/{K}Placemark")) - 1
        photo = groups[1]
        self.assertEqual(text(photo, "wpml:actionTrigger/wpml:actionTriggerType"), "multipleDistance")
        self.assertEqual(text(photo, "wpml:actionTrigger/wpml:actionTriggerParam"), "20")
        self.assertEqual((text(photo, "wpml:actionGroupStartIndex"), text(photo, "wpml:actionGroupEndIndex")), ("0", str(last)))
        self.assertEqual(text(photo, "wpml:action/wpml:actionActuatorFunc"), "takePhoto")
        self.assertEqual(text(waylines, f"{K}Document/{W}missionConfig/{W}droneInfo/{W}droneEnumValue"), "67")
        self.assertEqual([a.text for a in waylines.iter(W + "actionActuatorFunc")].count("stopRecord"), 0)

    def test_waypoints_closer_than_2_m_are_dropped(self):
        pts = wpml.route_points([(35.68, 139.76), (35.680005, 139.76), (35.681, 139.76)])      # the second is ~0.6 m on
        self.assertEqual(pts, [(35.68, 139.76), (35.681, 139.76)])

    def test_unusable_routes_are_refused_plainly(self):
        wps = self.plan["waypoints"]
        for kwargs in ({"height_m": 5}, {"height_m": 130}, {"speed_ms": 0}, {"speed_ms": 20}, {"drone": "phantom"},
                       {"capture": "film"}, {"capture": "photo"}):
            with self.assertRaises(ValueError, msg=kwargs):
                wpml.kmz(wps, **{"height_m": 40, **kwargs})
        with self.assertRaises(ValueError):
            wpml.kmz([(35.68, 139.76)], 40)
        with self.assertRaises(ValueError):
            wpml.kmz([(95.0, 139.76), (35.68, 139.76)], 40)

    def test_the_cockpits_search_record(self):
        record = {"plan": {"waypoints": [tuple(w) for w in self.plan["waypoints"]]}, "height": 40}
        self.assertEqual(wpml.from_search(record, now_ms=1_700_000_000_000), self.data)


class Area(unittest.TestCase):
    def ring(self, polygon):
        root = ET.fromstring(wpml.area_kml(polygon, "SEARCH 40"))
        self.assertEqual(root.tag, K + "kml")
        self.assertEqual(text(root, "kml:Document/kml:Placemark/kml:name"), "SEARCH 40")
        coords = text(root, "kml:Document/kml:Placemark/kml:Polygon/kml:outerBoundaryIs/kml:LinearRing/kml:coordinates")
        return [tuple(map(float, c.split(","))) for c in coords.split()]

    def test_closed_counter_clockwise_ring_longitude_first(self):
        for polygon in (SQUARE, SQUARE[::-1], SQUARE + SQUARE[:1]):
            ring = self.ring(polygon)
            self.assertEqual(len(ring), 5)
            self.assertEqual(ring[0], ring[-1])
            self.assertTrue(all(139 < lon < 140 and 35 < lat < 36 and h == 0 for lon, lat, h in ring))
            area2 = sum(x0 * y1 - x1 * y0 for (x0, y0, _), (x1, y1, _) in zip(ring, ring[1:]))
            self.assertGreater(area2, 0)                              # counter-clockwise, east = x, north = y

    def test_too_few_corners(self):
        with self.assertRaises(ValueError):
            wpml.area_kml(SQUARE[:2])


class RouteEndpoint(unittest.TestCase):
    """steer.py's GET /search/export.kmz and /search/area.kml, called without a server."""

    def call(self, path, host=None):
        import steer
        h = steer.Handler.__new__(steer.Handler)
        h.headers = {"Host": host or steer.HOSTS[1]}
        h.path, h.wfile, h.code, h.sent = path, io.BytesIO(), 200, {}
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = lambda k, v: h.sent.__setitem__(k, v)
        h.end_headers = lambda: None
        h.do_GET()
        return h.code, h.sent, h.wfile.getvalue()

    def search(self, record):
        import steer
        runner = mock.Mock()
        runner.status.return_value = {"search": record}
        return mock.patch.object(steer, "SEARCH", runner)

    def test_the_latest_search_as_kmz_and_kml(self):
        plan = search_plan.plan(SQUARE, 40)
        record = {"id": "ab12cd34", "name": "SEARCH 40", "height": 40, "polygon": SQUARE, "plan": plan}
        with self.search(record):
            code, headers, body = self.call("/search/export.kmz")
            self.assertEqual(code, 200)
            self.assertEqual(headers["Content-Type"], "application/vnd.google-earth.kmz")
            self.assertIn('filename="search_ab12cd34.kmz"', headers["Content-Disposition"])
            self.assertEqual(unzip(body)[0].namelist()[:2], ["wpmz/template.kml", "wpmz/waylines.wpml"])
            code, headers, body = self.call("/search/area.kml")
            self.assertEqual((code, headers["Content-Type"]), (200, "application/vnd.google-earth.kml+xml"))
            self.assertEqual(ET.fromstring(body).tag, K + "kml")

    def test_no_search_and_other_hosts(self):
        with self.search(None):
            self.assertEqual(self.call("/search/export.kmz")[0], 404)
        with self.search({"id": "x", "height": 40, "polygon": SQUARE, "plan": {"waypoints": []}}):
            self.assertEqual(self.call("/search/export.kmz")[0], 409)          # nothing to fly: refused plainly
        self.assertEqual(self.call("/search/export.kmz", host="evil.example")[0], 403)

    def test_status_is_untouched_by_the_export(self):
        import steer
        code, _, body = self.call("/status")
        self.assertEqual(code, 200)
        self.assertNotIn("real", json.loads(body))                   # the simulator: no REAL DRONE fields
        self.assertIsNone(steer.REAL)


if __name__ == "__main__":
    unittest.main()
