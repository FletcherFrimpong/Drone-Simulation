"""thermal.py without Gazebo or the cockpit (warm spots in made-up thermal pictures, the JSON, the web server, the
models), and SEARCH WOODS in tak_tasking.py and fleet_tasking.py. No simulator, phone or network needed.

    .venv/bin/python -m unittest tests.test_thermal
"""
import json
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
import fleet  # noqa: E402
import fleet_tasking  # noqa: E402
import geo  # noqa: E402
import people_spawn  # noqa: E402
import tak_tasking as tt  # noqa: E402
import thermal  # noqa: E402

HERE = Path(__file__).parent.parent
AIR_K = 288.15


def scene(w=320, h=240, spots=(), noise=0.3, seed=1):
    """A made-up thermal picture in kelvin: cool ground with a little noise and the odd warm rectangle
    (x0, y0, x1, y1, kelvin)."""
    k = AIR_K + np.random.default_rng(seed).normal(0, noise, (h, w)).astype(np.float32)
    for x0, y0, x1, y1, t in spots:
        k[y0:y1, x0:x1] = t
    return k


def as_l16(k):
    """Kelvin as Gazebo's L_INT16 message bytes: kelvin / 0.01, little-endian."""
    return np.round(k / 0.01).astype("<u2").tobytes()


class Temperatures(unittest.TestCase):
    def test_16_bit_counts_are_hundredths_of_a_kelvin(self):
        k = thermal.kelvin(as_l16(np.array([[306.0, 288.15]], np.float32)), 2, 1, thermal.L_INT16)
        np.testing.assert_allclose(k, [[306.0, 288.15]], atol=0.006)

    def test_8_bit_counts_are_3_kelvin_steps(self):
        k = thermal.kelvin(bytes([102, 96]), 2, 1, thermal.L_INT8)
        np.testing.assert_allclose(k, [[306.0, 288.0]])

    def test_a_colour_picture_or_a_short_one_is_not_thermal(self):
        self.assertIsNone(thermal.kelvin(b"\0" * 12, 2, 2, 3))                 # RGB_INT8
        self.assertIsNone(thermal.kelvin(b"\0" * 7, 2, 2, thermal.L_INT16))   # cut short
        self.assertIsNone(thermal.kelvin(b"", 0, 0, thermal.L_INT16))


class HotSpots(unittest.TestCase):
    def test_a_person_on_cool_ground_is_one_warm_box(self):
        [(x0, y0, x1, y1, score, peak)] = thermal.hot_spots(scene(spots=[(100, 50, 104, 62, 306.0)]))
        self.assertEqual((x0, y0, x1, y1), (100, 50, 104, 62))
        self.assertAlmostEqual(peak, 306.0, places=3)
        self.assertAlmostEqual(score, min(1.0, (306.0 - AIR_K) / thermal.FULL_CONTRAST), places=1)

    def test_two_people_two_boxes_warmest_first(self):
        found = thermal.hot_spots(scene(spots=[(10, 10, 14, 20, 296.0), (200, 150, 205, 160, 307.0)]))
        self.assertEqual([b[:4] for b in found], [(200, 150, 205, 160), (10, 10, 14, 20)])
        self.assertGreater(found[0][4], found[1][4])

    def test_diagonal_neighbours_are_one_blob(self):
        k = scene(noise=0)
        for i in range(5):
            k[20 + i, 30 + i] = 305.0                    # a thin diagonal line: 8-neighbour joined
        [box] = thermal.hot_spots(k)
        self.assertEqual(box[:4], (30, 20, 35, 25))

    def test_cool_ground_only_finds_nothing(self):
        self.assertEqual(thermal.hot_spots(scene()), [])
        self.assertEqual(thermal.hot_spots(scene(noise=0)), [])

    def test_too_small_too_big_and_too_hot_are_not_people(self):
        self.assertEqual(thermal.hot_spots(scene(spots=[(5, 5, 6, 7, 306.0)])), [])           # 2 pixels: noise
        self.assertEqual(thermal.hot_spots(scene(spots=[(0, 0, 200, 120, 306.0)])), [])       # a third: warm ground
        self.assertEqual(thermal.hot_spots(scene(spots=[(50, 50, 60, 60, 400.0)])), [])       # an engine or fire

    def test_slightly_warm_is_below_the_contrast(self):
        self.assertEqual(thermal.hot_spots(scene(spots=[(50, 50, 60, 60, AIR_K + 3)])), [])

    def test_contrast_is_measured_from_the_picture_not_a_fixed_air_temperature(self):
        warm_day = scene() + 10.0                         # ground at about 298 K on a warm day
        warm_day[50:62, 100:104] = 310.0                  # a body 12 K warmer
        [box] = thermal.hot_spots(warm_day)
        self.assertEqual(box[:4], (100, 50, 104, 62))

    def test_unreadable_pixels_are_ignored(self):
        k = scene(spots=[(100, 50, 104, 62, 306.0)])
        k[0:10, :] = np.nan
        self.assertEqual(len(thermal.hot_spots(k)), 1)
        self.assertEqual(thermal.hot_spots(np.full((4, 4), np.nan, np.float32)), [])

    def test_blobs_cover_every_marked_pixel_once(self):
        mask = np.random.default_rng(3).random((40, 50)) > 0.7
        parts = thermal.blobs(mask)
        self.assertEqual(sum(len(ys) for ys, _ in parts), int(mask.sum()))


class Frames(unittest.TestCase):
    POSE = {"lat": 35.67, "lon": 139.75, "height": 12.0, "amsl": 20.0, "heading": 90.0, "pitch": -1.0, "roll": 0.5}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.d = thermal.Detections(finds=Path(self.dir.name) / "thermal_finds", keep_finds=2)

    def test_the_frame_has_detector_pys_shape(self):
        k = scene(spots=[(100, 50, 104, 62, 306.0)])
        frame = self.d.add(0, 1798300000.123456, k, thermal.hot_spots(k), self.POSE, 0.04)
        self.assertEqual(set(frame), {"t", "drone", "pose", "pose_age_s", "width", "height", "boxes", "find"})
        self.assertEqual((frame["width"], frame["height"], frame["t"]), (320, 240, 1798300000.123))
        [box] = frame["boxes"]
        self.assertEqual({"x0", "y0", "x1", "y1", "score", "label"} - set(box), set())
        self.assertEqual((box["label"], box["x0"], box["y1"], box["temp_k"]), ("warm", 100.0, 62.0, 306.0))
        self.assertTrue(frame["find"].startswith("thermal_finds/1798300000123"))
        json.dumps(self.d.snapshot())                         # all of it goes out as JSON

    def test_the_saved_picture_is_a_real_png_of_the_right_size(self):
        k = scene(spots=[(100, 50, 104, 62, 306.0)])
        frame = self.d.add(0, 1.5, k, thermal.hot_spots(k), None, None)
        data = (Path(self.dir.name) / frame["find"]).read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        w, h = struct.unpack(">II", data[16:24])
        self.assertEqual((w, h), (320, 240))
        idat = data.index(b"IDAT")
        size = struct.unpack(">I", data[idat - 4:idat])[0]
        rows = zlib.decompress(data[idat + 4:idat + 4 + size])
        self.assertEqual(len(rows), 240 * (320 + 1))
        self.assertEqual(rows[1 + 49 * 321 + 100], 255)       # the box's top edge, one row above the blob

    def test_no_spot_no_picture_and_only_the_newest_kept(self):
        self.assertIsNone(self.d.add(0, 1.0, scene(), [], None, None)["find"])
        for t in (2.0, 3.0, 4.0):
            k = scene(spots=[(10, 10, 14, 20, 306.0)])
            self.d.add(0, t, k, thermal.hot_spots(k), None, None)
        self.assertEqual(sorted(p.name for p in (Path(self.dir.name) / "thermal_finds").iterdir()), ["3000.png", "4000.png"])

    def test_running_only_while_pictures_come(self):
        self.d.add(0, 1.0, scene(), [], None, None)
        self.assertTrue(self.d.snapshot()["running"])
        self.assertFalse(self.d.snapshot(now=self.d.last_picture + 10)["running"])


class Server(unittest.TestCase):
    def setUp(self):
        self.d = thermal.Detections(finds=tempfile.mkdtemp())
        self.server = thermal.serve(self.d, port=0)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def get(self, path, host=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        if host:
            req.add_header("Host", host)
        return urllib.request.urlopen(req, timeout=3)

    def test_detections_as_json(self):
        with self.get("/detections") as r:
            self.assertEqual(json.load(r)["frames"], [])

    def test_another_host_name_or_path_is_refused(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/detections", host=f"evil.example:{self.port}")
        e.exception.close()
        self.assertEqual(e.exception.code, 403)
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/finds")
        e.exception.close()
        self.assertEqual(e.exception.code, 404)

    def test_only_this_mac(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")


class Models(unittest.TestCase):
    def test_the_colour_camera_is_x500_feeds_exactly(self):
        def camera(name):
            link = ET.parse(HERE / "sim_models" / name / "model.sdf").getroot().find("model/link[@name='feed_camera_link']")
            return ET.tostring(link)
        self.assertEqual(camera("x500_thermal"), camera("x500_feed"))

    def test_the_thermal_camera(self):
        model = ET.parse(HERE / "sim_models/x500_thermal/model.sdf").getroot().find("model")
        sensor = model.find("link[@name='thermal_camera_link']/sensor")
        self.assertEqual(sensor.get("type"), "thermal")
        self.assertEqual(sensor.findtext("topic"), "drone_thermal")
        self.assertEqual(sensor.findtext("camera/image/format"), "L16")
        self.assertEqual(float(sensor.findtext("camera/horizontal_fov")), 1.2)        # finds.py's HFOV
        self.assertEqual(model.findtext("link[@name='thermal_camera_link']/pose").split()[4], "0.785")

    def test_drone_ns_model_has_its_own_topics(self):
        files = thermal.model_files(2)
        self.assertIn("name='x500_thermal_2'", files["model.sdf"])
        self.assertIn("<topic>drone_camera_2</topic>", files["model.sdf"])
        self.assertEqual(f"/{'drone_camera_2'}", fleet.drone(2)["camera_topic"])     # fleet.py's own name for it
        self.assertIn("<topic>drone_thermal_2</topic>", files["model.sdf"])
        self.assertNotIn("<topic>drone_thermal</topic>", files["model.sdf"])
        self.assertIn("<name>x500_thermal_2</name>", files["model.config"])
        with tempfile.TemporaryDirectory() as d:          # a template without its thermal topic: an error, not two
            (Path(d) / "model.sdf").write_text(files["model.sdf"].replace("drone_thermal_2", "x"))   # drones on one topic
            (Path(d) / "model.config").write_text(files["model.config"])
            with self.assertRaises(ValueError):
                thermal.model_files(1, template=d)

    def test_warm_people_keep_the_committed_models_and_point_at_their_meshes(self):
        with tempfile.TemporaryDirectory() as d:
            before = {p: p.read_text() for p in (HERE / "sim_models/people").glob("*/model.sdf")}
            out = thermal.warm_people(target=Path(d) / "people_warm")
            self.assertEqual({p: p.read_text() for p in before}, before)
            for p in before:
                warm = ET.parse(out / p.parent.name / "model.sdf").getroot()
                for visual in warm.iter("visual"):
                    plugin = visual.find("plugin")
                    self.assertEqual((plugin.get("name"), plugin.findtext("temperature")),
                                     ("gz::sim::systems::Thermal", "306"))
                for uri in warm.iter("uri"):
                    self.assertTrue(Path(uri.text).is_file(), uri.text)

    def test_people_spawn_is_unchanged_unless_warm(self):
        crowd = [{"id": "person_1", "kind": "standing_person", "east": 1.0, "north": 2.0, "z": 0.0, "yaw": 0.0, "pose": "standing"}]
        self.assertIn("/sim_models/people/standing_person</uri>", people_spawn.sdf_for(crowd))
        self.assertIn("/people_warm/standing_person</uri>", people_spawn.sdf_for(crowd, Path("/x/people_warm")))


# ---- SEARCH WOODS (tak_tasking.py, fleet_tasking.py) ----

NOW = 1798300000.0
T = tt.stamp(NOW - 2)
PHONE = "23131970-4D02-4092-A30A-8A49EBD04AA0"
CENTRE = geo.Flat(57.1553, -2.078)
AIR = {"lat": 57.1553, "lon": -2.078, "east": 0.0, "north": 0.0, "height": 40.0, "armed": True, "in_air": True,
       "battery": 80, "mode": "HOLD", "amsl": 47.6, "heading": 90.0}


def shape(name, uid="7c1e7d1a-3f7b-4fb8-9d0e-5a0c8b1c2d3e"):
    """A 100 x 60 m rectangle drawn in iTAK with this name."""
    pts = "".join(f'<link point="{lat},{lon},12.3"/>' for lat, lon in (CENTRE.latlon(e, n) for e, n in ((0, 0), (100, 0), (100, 60), (0, 60))))
    return (f'<event version="2.0" uid="{uid}" type="u-d-r" time="{T}" start="{T}" stale="{tt.stamp(NOW + 86400)}" how="h-e">'
            f'<point lat="57.1556" lon="-2.0775" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail>{pts}<contact callsign="{name}"/>'
            f'<link uid="{PHONE}" production_time="{T}" type="a-f-G-U-C" parent_callsign="Kwaw" relation="p-p"/></detail></event>')


class Woods(unittest.TestCase):
    def parse(self, name):
        return tt.parse_task(shape(name), "kwaw", NOW)

    def test_search_woods_is_a_low_woods_search(self):
        task = self.parse("SEARCH WOODS")
        self.assertEqual((task.kind, task.woods, task.height), ("search", True, 12.0))

    def test_a_height_and_any_case(self):
        for name in ("SEARCH WOODS 15", "search woods 15m", "Search Wood at 15 m", "SEARCH north woods 15"):
            task = self.parse(name)
            self.assertEqual((task.kind, task.woods, task.height), ("search", True, 15.0), name)

    def test_plain_searches_are_unchanged(self):
        for name, height in (("SEARCH", 20.0), ("SEARCH 40", 40.0), ("SEARCH Woodside 30", 30.0)):
            task = self.parse(name)
            self.assertEqual((task.kind, task.woods, task.height), ("search", False, height), name)

    def test_woods_all_on_one_drone_says_how_to_share_it(self):
        task = self.parse("SEARCH WOODS ALL 15")
        self.assertEqual(task.kind, "unknown")
        self.assertIn("SEARCH ALL WOODS", task.problem)

    def test_the_height_limits_still_hold(self):
        task = self.parse("SEARCH WOODS 5")
        ok, why = tt.check(task, AIR, False, {"kwaw"}, CENTRE)
        self.assertFalse(ok)
        self.assertIn("search heights", why)

    def test_woods_plans_closer_lines_and_says_so(self):
        task = self.parse("SEARCH WOODS")
        with mock.patch.object(tt.search_plan, "plan", wraps=tt.search_plan.plan) as plan:
            ok, said = tt.search_summary(task, tt.Policy())
        self.assertTrue(ok, said)
        self.assertEqual(plan.call_args.kwargs, {"overlap": 0.5})
        self.assertTrue(said.startswith("Woods search (thermal first) 'SEARCH WOODS' planned:"), said)
        woods = tt.search_plan.plan(task.polygon, 12.0, overlap=0.5)
        plain = tt.search_plan.plan(task.polygon, 12.0)
        self.assertLess(woods["spacing_m"], plain["spacing_m"])

    def test_a_plain_search_plans_as_before(self):
        task = self.parse("SEARCH 40")
        with mock.patch.object(tt.search_plan, "plan", wraps=tt.search_plan.plan) as plan:
            tt.search_summary(task, tt.Policy())
        self.assertEqual(plan.call_args.kwargs, {})

    def test_the_cockpit_is_told_woods_only_when_it_is(self):
        sent = []

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"ok": true}'

        def opener(req, timeout):
            sent.append(json.loads(req.data))
            return Answer()
        self.assertTrue(tt.execute(self.parse("SEARCH WOODS"), opener=opener)[0])
        self.assertTrue(tt.execute(self.parse("SEARCH 30"), opener=opener)[0])
        self.assertEqual((sent[0]["woods"], sent[0]["height"]), (True, 12.0))
        self.assertNotIn("woods", sent[1])

    def test_the_tasker_accepts_it(self):
        out = tt.Tasker(allowed={"kwaw"}, centre=CENTRE).handle(shape("SEARCH WOODS"), "kwaw", AIR, False, NOW)
        self.assertTrue(out.ok, out.reason)
        self.assertTrue(out.task.woods)


class WoodsForTheFleet(unittest.TestCase):
    def setUp(self):
        self.t = fleet_tasking.FleetTasker({"kwaw"}, CENTRE, fleet=[fleet.drone(0), fleet.drone(1)])
        self.tels = {0: AIR, 1: {**AIR, "lat": AIR["lat"] + 0.0005}}

    def go(self, name):
        return self.t.handle(shape(name), "kwaw", self.tels, {}, NOW, {})

    def test_search_all_woods_gives_each_drone_a_woods_strip(self):
        got = self.go("SEARCH ALL WOODS 15")
        self.assertEqual([n for n, _ in got], [0, 1])
        for n, out in got:
            self.assertTrue(out.ok, out.reason)
            self.assertEqual((out.task.kind, out.task.woods, out.task.height), ("search", True, 15.0))

    def test_search_woods_all_is_not_split_by_todays_fleet_tasking(self):
        [(n, out)] = self.go("SEARCH WOODS ALL")
        self.assertEqual((n, out.ok, out.task.kind), (0, False, "unknown"))
        self.assertIn("SEARCH ALL WOODS", out.reason)


if __name__ == "__main__":
    unittest.main()
