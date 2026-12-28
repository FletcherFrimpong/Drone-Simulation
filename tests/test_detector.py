"""detector.py without the model, Gazebo or the cockpit: pose matching, box filtering, clue classes, tiling and the
merge across tiles, colour words, the JSON, finds/ and the web server.

    .venv/bin/python -m unittest tests.test_detector
"""
import io
import json
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
import detector  # noqa: E402


def raw(*boxes, classes=80):
    """A fake model output (4 + classes, n): each box (cx, cy, w, h, person score, other score[, class of other])
    in model pixels; the other score goes to class 1 (bicycle) unless a class is given."""
    out = np.zeros((4 + classes, len(boxes)), np.float32)
    for i, (cx, cy, w, h, person, other, *cls) in enumerate(boxes):
        out[:4, i] = (cx, cy, w, h)
        out[4, i], out[4 + (cls[0] if cls else 1), i] = person, other
    return out


def labelled(found):
    """raw_boxes' (n, 6) array as [(x0, y0, x1, y1, score, label)] like the model's find()."""
    return [(*map(float, b[:5]), detector.CLASSES[int(b[5])][0]) for b in found]


TEL = {"lat": 35.67, "lon": 139.75, "height": 60.0, "amsl": 70.0, "heading": 90.0, "pitch": -1.0, "roll": 0.5, "speed": 3}


class PoseMatching(unittest.TestCase):
    def test_picks_the_reading_nearest_in_time(self):
        poses = detector.Poses(8091)
        for at, lat in ((100.0, 1.0), (100.1, 2.0), (100.2, 3.0)):
            poses.add(at, {**TEL, "lat": lat})
        pose, age = poses.nearest(100.13)
        self.assertEqual(pose["lat"], 2.0)
        self.assertAlmostEqual(age, 0.03, places=3)

    def test_keeps_only_the_pose_and_says_how_stale(self):
        poses = detector.Poses(8091)
        poses.add(10.0, TEL)
        pose, age = poses.nearest(12.5)
        self.assertEqual(set(pose), set(detector.POSE_KEYS))
        self.assertEqual(age, 2.5)

    def test_nothing_read_yet_or_no_telemetry(self):
        poses = detector.Poses(8091)
        poses.add(1.0, None)                              # steer.py says tel: null when it has lost the drone
        poses.add(2.0, {"lat": 1.0})                      # half a reading
        self.assertEqual(poses.nearest(2.0), (None, None))

    def test_old_readings_are_dropped(self):
        poses = detector.Poses(8091, keep=3)
        for at in range(10):
            poses.add(float(at), {**TEL, "lat": float(at)})
        self.assertEqual(poses.nearest(0.0)[0]["lat"], 7.0)


class Boxes(unittest.TestCase):
    def test_person_above_threshold_only(self):
        out = raw((320, 192, 40, 100, 0.9, 0), (100, 100, 20, 20, 0.2, 0), (500, 100, 30, 30, 0.0, 0.95))
        boxes = labelled(detector.raw_boxes(out, 1.0, (0, 12), 640, 360))
        self.assertEqual(len(boxes), 1)                   # the weak person and the bicycle are left out
        x0, y0, x1, y1, score, label = boxes[0]
        self.assertEqual((x0, y0, x1, y1, label), (300, 130, 340, 230, "person"))   # the 12-pixel band is taken off
        self.assertAlmostEqual(score, 0.9, places=5)

    def test_overlapping_boxes_keep_the_best(self):
        out = raw((320, 192, 40, 100, 0.6, 0), (322, 194, 40, 100, 0.8, 0), (100, 100, 20, 40, 0.5, 0))
        boxes = detector.raw_boxes(out, 1.0, (0, 12), 640, 360)
        self.assertEqual([round(b[4], 1) for b in boxes], [0.8, 0.5])

    def test_scaled_back_and_clipped_to_the_picture(self):
        out = raw((10, 20, 40, 60, 0.7, 0))                # half size, and hanging off the top-left corner
        x0, y0, x1, y1 = detector.raw_boxes(out, 0.5, (0, 0), 640, 360)[0][:4]
        self.assertEqual((x0, y0, x1, y1), (0, 0, 60, 100))

    def test_empty(self):
        self.assertEqual(detector.raw_boxes(raw(), 1.0, (0, 0), 640, 360).shape, (0, 6))

    def test_letterbox_centres_the_picture(self):
        rgb = np.full((360, 640, 3), 255, np.uint8)
        x, scale, pad = detector.letterbox(rgb, (384, 640))
        self.assertEqual(x.shape, (1, 3, 384, 640))
        self.assertEqual((scale, pad), (1.0, (0, 12)))
        self.assertAlmostEqual(float(x[0, 0, 11, 0]), 114 / 255, places=5)    # grey band
        self.assertEqual(float(x[0, 0, 12, 0]), 1.0)                         # picture

    def test_letterbox_blows_a_tile_up_to_the_model(self):
        x, scale, pad = detector.letterbox(np.zeros((138, 246, 3), np.uint8), (384, 640))   # a 3x3 tile of 640x360
        self.assertAlmostEqual(scale, 640 / 246)
        self.assertEqual(pad, (0, 12))


class Clues(unittest.TestCase):
    def test_coco_indexes(self):
        self.assertEqual({c: label for c, (label, _) in detector.CLASSES.items()},
                         {0: "person", 24: "backpack", 25: "umbrella", 26: "handbag", 28: "suitcase"})

    def test_clue_labels_and_their_own_threshold(self):
        out = raw((100, 100, 20, 20, 0, 0.45, 24), (200, 100, 20, 20, 0, 0.38, 26), (300, 100, 20, 20, 0, 0.9, 28),
                  (400, 100, 20, 20, 0, 0.6, 25), (500, 100, 20, 20, 0, 0.99, 27))     # 27 is a tie: not wanted
        boxes = labelled(detector.raw_boxes(out, 1.0, (0, 0), 640, 384))
        self.assertEqual(sorted(b[5] for b in boxes), ["backpack", "suitcase", "umbrella"])   # handbag 0.38 < 0.4
        self.assertEqual(detector.CLUE_CONF, 0.4)

    def test_overlapping_person_and_bag_both_stay(self):
        out = raw((320, 192, 40, 100, 0.8, 0.7, 24))      # one box, a person wearing a backpack
        self.assertEqual(sorted(b[5] for b in labelled(detector.raw_boxes(out, 1.0, (0, 0), 640, 384))),
                         ["backpack", "person"])

    def test_indexes_come_from_the_models_own_names(self):
        names = "{0: 'person', 1: 'bicycle', 24: 'backpack', 25: 'umbrella', 26: 'handbag', 28: 'suitcase'}"
        self.assertEqual(detector.class_indexes(names), detector.CLASSES)
        moved = detector.class_indexes("{0: 'backpack', 3: 'person'}")      # a model that numbers them otherwise
        self.assertEqual(moved, {3: ("person", detector.CONF), 0: ("backpack", detector.CLUE_CONF)})
        self.assertEqual(detector.class_indexes(None), detector.CLASSES)
        self.assertEqual(detector.class_indexes("not a dict"), detector.CLASSES)


class Tiles(unittest.TestCase):
    def test_two_by_two_overlap_a_fifth(self):
        got = detector.tiles(640, 360, 2, 2, 0.2)
        self.assertEqual(got, [(0, 0, 356, 200), (284, 0, 640, 200), (0, 160, 356, 360), (284, 160, 640, 360)])
        self.assertAlmostEqual((356 - 284) / 356, 0.2, places=2)

    def test_three_by_three_cover_the_picture_and_keep_its_shape(self):
        got = detector.tiles(640, 360, 3, 3, 0.2)
        self.assertEqual(len(got), 9)
        self.assertEqual((got[0][:2], got[-1][2:]), ((0, 0), (640, 360)))
        for x0, y0, x1, y1 in got:
            self.assertEqual((x1 - x0, y1 - y0), (247, 139))
            self.assertAlmostEqual((x1 - x0) / (y1 - y0), 16 / 9, places=1)
        self.assertEqual([t[0] for t in got[:3]], [0, 196, 393])               # 247 - 196 = 51 shared, a fifth

    def test_three_by_two_and_one(self):
        self.assertEqual(len(detector.tiles(640, 360, 3, 2)), 6)
        self.assertEqual(detector.tiles(640, 360, 1, 1), [(0, 0, 640, 360)])

    def test_cut_by_inner_edges_only(self):
        boxes = np.array([[0, 50, 20, 90], [100, 0, 120, 30], [300, 50, 356, 90], [100, 50, 120, 90.0]])
        self.assertEqual(list(detector.cut_by(boxes, (0, 0, 356, 200), 640, 360)), [0, 0, 1, 0])   # top-left tile
        self.assertEqual(list(detector.cut_by(boxes, (284, 160, 640, 360), 640, 360)), [1, 1, 0, 0])

    def test_when_to_tile(self):
        up, low = {"height": 30.0}, {"height": 10.0}
        self.assertTrue(detector.tiling(up, "auto", 15))
        self.assertFalse(detector.tiling(low, "auto", 15))
        self.assertFalse(detector.tiling(None, "auto", 15))
        self.assertTrue(detector.tiling(None, "1"))
        self.assertFalse(detector.tiling(up, "0"))


def box(x0, y0, x1, y1, score, cls=0, cut=0):
    return [x0, y0, x1, y1, score, cls, cut]


class Merge(unittest.TestCase):
    def test_same_person_in_whole_and_tile_is_one(self):
        whole = np.array([box(100, 100, 110, 130, 0.4)])
        tile = np.array([box(101, 99, 111, 131, 0.7)])
        got = detector.merge([whole, tile])
        self.assertEqual(len(got), 1)
        self.assertEqual(list(got[0][:4]), [101, 99, 111, 131])        # both whole: the surer box is kept
        self.assertAlmostEqual(got[0][4], 0.7)

    def test_half_a_person_at_a_tile_edge_gives_way_to_the_whole_one(self):
        whole_tile = np.array([box(280, 100, 300, 160, 0.5)])       # whole, in the next tile along
        cut = np.array([box(280, 100, 300, 130, 0.9, cut=1)])        # top half, the tile ends at y = 130
        got = detector.merge([np.zeros((0, 7)), cut, whole_tile])
        self.assertEqual(len(got), 1)
        self.assertEqual(list(got[0][:4]), [280, 100, 300, 160])     # the feet are kept: they place the find
        self.assertAlmostEqual(got[0][4], 0.9)

    def test_a_cut_box_alone_stays(self):
        got = detector.merge([np.zeros((0, 7)), np.array([box(0, 0, 10, 10, 0.5, cut=1)])])
        self.assertEqual(len(got), 1)

    def test_two_people_side_by_side_in_one_pass_stay_two(self):
        one_pass = np.array([box(100, 100, 110, 130, 0.8), box(104, 100, 114, 130, 0.6)])
        self.assertEqual(len(detector.merge([one_pass])), 2)

    def test_class_aware(self):
        whole = np.array([box(100, 100, 120, 150, 0.8, cls=0)])
        tile = np.array([box(100, 100, 120, 150, 0.6, cls=24)])     # the backpack on them is its own box
        got = detector.merge([whole, tile])
        self.assertEqual(sorted(int(b[5]) for b in got), [0, 24])

    def test_separate_people_across_passes_stay_apart_best_first(self):
        got = detector.merge([np.array([box(0, 0, 10, 30, 0.4)]), np.array([box(200, 0, 210, 30, 0.9)])])
        self.assertEqual([round(b[4], 1) for b in got], [0.9, 0.4])

    def test_nothing(self):
        self.assertEqual(detector.merge([np.zeros((0, 7)), np.zeros((0, 7))]).shape, (0, 6))


class FakeModel(detector.OnnxPeople):
    """OnnxPeople with the onnx session swapped for a fake that 'sees' bright pixels as one person each pass, as a
    model would: so find()'s tiling, shifting back and merging run for real."""

    def __init__(self, grid):
        self.size, self.grid, self.classes = (384, 640), grid, dict(detector.CLASSES)
        self.passes = 0

    def boxes(self, rgb):
        self.passes += 1
        ys, xs = np.nonzero(rgb[..., 0] > 200)
        if not len(xs):
            return np.zeros((0, 6))
        return np.array([[xs.min(), ys.min(), xs.max() + 1, ys.max() + 1, 0.8 if rgb.shape[1] < 640 else 0.5, 0]], float)


class Find(unittest.TestCase):
    def test_tiled_find_maps_back_to_the_picture_and_merges(self):
        rgb = np.zeros((360, 640, 3), np.uint8)
        rgb[300:315, 600:606] = 255                    # a 15-pixel person in the bottom-right tile only
        model = FakeModel((3, 3))
        self.assertEqual(model.find(rgb, tiled=False), [(600.0, 300.0, 606.0, 315.0, 0.5, "person")])
        got = model.find(rgb, tiled=True)
        self.assertEqual(model.passes, 1 + 1 + 9)
        self.assertEqual(got, [(600.0, 300.0, 606.0, 315.0, 0.8, "person")])


class Colour(unittest.TestCase):
    def patch(self, rgb, size=(10, 10)):
        return np.full((*size, 3), rgb, np.uint8)

    def test_plain_colours(self):
        for rgb, word in (((220, 30, 30), "red"), ((240, 140, 20), "orange"), ((230, 220, 40), "yellow"),
                          ((40, 170, 60), "green"), ((30, 70, 200), "blue"), ((130, 40, 190), "purple"),
                          ((230, 60, 170), "pink"), ((250, 160, 180), "pink"), ((110, 70, 30), "brown"),
                          ((15, 15, 20), "black"), ((128, 128, 128), "grey"), ((240, 240, 235), "white"),
                          ((20, 30, 90), "blue")):
            self.assertEqual(detector.colour_name(self.patch(rgb)), word, rgb)

    def test_the_most_pixels_win(self):
        crop = self.patch((30, 70, 200))
        crop[:3] = (128, 128, 128)                    # 30% background grey
        self.assertEqual(detector.colour_name(crop), "blue")

    def test_too_small(self):
        self.assertIsNone(detector.colour_name(self.patch((200, 0, 0), (1, 3))))
        self.assertIsNone(detector.colour_name(np.zeros((0, 5, 3), np.uint8)))

    def test_a_persons_top_not_their_legs_or_head(self):
        rgb = np.zeros((360, 640, 3), np.uint8)
        x0, y0, x1, y1 = 100, 100, 120, 160
        rgb[y0:y1, x0:x1] = (20, 20, 120)            # blue jeans (and everything else)
        rgb[y0 + 15:y0 + 33, x0:x1] = (220, 30, 30)  # a red jacket from 25% to 55% down
        self.assertEqual(detector.box_colour(rgb, (x0, y0, x1, y1), "person"), "red")
        self.assertEqual(detector.box_colour(rgb, (x0, y0 + 10, x1, y0 + 40), "backpack"), "red")   # an object's middle

    def test_tiny_box(self):
        self.assertIsNone(detector.box_colour(np.zeros((360, 640, 3), np.uint8), (10, 10, 12, 13), "person"))


class Output(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.finds = Path(self.tmp.name) / "finds"
        self.rgb = np.zeros((360, 640, 3), np.uint8)

    def tearDown(self):
        self.tmp.cleanup()

    def test_json_shape(self):
        seen = detector.Detections("fake", finds=self.finds)
        seen.add(0, 1000.0, self.rgb, [], dict(zip(detector.POSE_KEYS, range(7))), 0.04)
        seen.add(1, 1000.25, self.rgb, [(1.04, 2, 30, 40, 0.51234, "person"), (50, 60, 70, 80, 0.9, "umbrella")], None, None)
        got = json.loads(json.dumps(seen.snapshot()))
        self.assertEqual(set(got), {"frames", "running", "model"})
        self.assertTrue(got["running"])
        self.assertEqual(got["model"], "fake")
        first, second = got["frames"]
        self.assertEqual(first["pose"]["heading"], 4)
        self.assertEqual((first["width"], first["height"], first["boxes"], first["find"]), (640, 360, [], None))
        self.assertEqual(second["drone"], 1)
        self.assertEqual(second["boxes"], [{"x0": 1.0, "y0": 2, "x1": 30, "y1": 40, "score": 0.512, "label": "person", "colour": "black"},
                                           {"x0": 50, "y0": 60, "x1": 70, "y1": 80, "score": 0.9, "label": "umbrella", "colour": "black"}])
        self.assertEqual(second["find"], "finds/1000250.jpg")

    def test_last_20_frames_and_stopped_when_quiet(self):
        seen = detector.Detections("fake", finds=self.finds)
        for i in range(25):
            seen.add(0, float(i), self.rgb, [], None, None)
        self.assertEqual([f["t"] for f in seen.snapshot()["frames"]], [float(i) for i in range(5, 25)])
        self.assertFalse(seen.snapshot(now=time.time() + 10)["running"])

    def test_finds_have_boxes_drawn_and_the_oldest_go(self):
        seen = detector.Detections("fake", finds=self.finds, keep_finds=3)
        for i in range(5):
            seen.add(0, 1700000000.0 + i, self.rgb, [(100, 100, 200, 300, 0.9, "person")], None, None)
        names = sorted(p.name for p in self.finds.iterdir())
        self.assertEqual(names, ["1700000002000.jpg", "1700000003000.jpg", "1700000004000.jpg"])
        from PIL import Image
        picture = np.asarray(Image.open(self.finds / names[-1]))
        self.assertGreater(picture[200, 100].sum(), 200)    # the box's left edge is drawn on the black picture
        self.assertLess(picture[200, 150].sum(), 30)        # inside the box is untouched


class Web(unittest.TestCase):
    def setUp(self):
        seen = detector.Detections("fake", finds=tempfile.mkdtemp())
        seen.add(0, 5.0, np.zeros((360, 640, 3), np.uint8), [], None, None)
        self.server = detector.serve(seen, port=0)
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def get(self, path, host=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
        request.add_header("Host", host or f"127.0.0.1:{self.port}")
        try:
            with urllib.request.urlopen(request, timeout=5) as r:
                return r.status, json.load(r), r.headers
        except urllib.error.HTTPError as e:
            return e.code, None, e.headers

    def test_detections(self):
        status, body, headers = self.get("/detections")
        self.assertEqual(status, 200)
        self.assertEqual(body["frames"][0]["t"], 5.0)
        self.assertEqual(headers["Access-Control-Allow-Origin"], "http://localhost:8091")
        self.assertEqual(self.get("/detections", host=f"localhost:{self.port}")[0], 200)

    def test_other_names_and_paths_turned_away(self):
        self.assertEqual(self.get("/detections", host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.get("/finds/1.jpg")[0], 404)


class Camera(unittest.TestCase):
    def fake(self, data):
        cam = detector.Camera("/drone_camera", python="unused")
        cam.proc = mock.Mock(stdin=io.BytesIO(), stdout=io.BytesIO(data))
        cam.proc.poll.return_value = None
        return cam

    def test_reads_a_picture(self):
        picture = np.arange(2 * 3 * 3, dtype=np.uint8)
        t, rgb = self.fake(detector.HEADER.pack(12.5, 3, 2) + picture.tobytes()).next()
        self.assertEqual(t, 12.5)
        self.assertEqual(rgb.shape, (2, 3, 3))
        self.assertEqual(rgb[1, 2, 2], 17)

    def test_no_picture_yet(self):
        self.assertIsNone(self.fake(detector.HEADER.pack(0.0, 0, 0)).next())

    def test_fetcher_died_mid_picture(self):
        cam = self.fake(detector.HEADER.pack(1.0, 640, 360) + b"short")
        self.assertIsNone(cam.next())
        self.assertIsNone(cam.proc)                       # started afresh next time


class Drones(unittest.TestCase):
    def test_without_fleet_py_just_the_one_drone(self):
        with mock.patch.dict(sys.modules, {"fleet": None}):
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertEqual(detector.drones(), [{"n": 0, "camera_topic": "/drone_camera", "cockpit_port": 8091}])
            with mock.patch.dict("os.environ", {"DRONE": "2"}):
                self.assertEqual(detector.drones(), [{"n": 2, "camera_topic": "/drone_camera_2", "cockpit_port": 8102}])

    def test_with_fleet_py(self):
        two = [{"n": 0, "camera_topic": "/drone_camera", "cockpit_port": 8091}, {"n": 1, "camera_topic": "/drone_camera_1", "cockpit_port": 8101}]
        fleet = mock.Mock(DRONES=two, count=lambda: 2, drone=lambda: two[1])
        with mock.patch.dict(sys.modules, {"fleet": fleet}):
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertEqual([d["n"] for d in detector.drones()], [0, 1])
            with mock.patch.dict("os.environ", {"DRONE": "1"}):
                self.assertEqual(detector.drones(), [two[1]])


if __name__ == "__main__":
    unittest.main()
