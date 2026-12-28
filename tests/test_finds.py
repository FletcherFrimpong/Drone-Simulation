"""Checks for finds.py: a person's box in the camera picture placed on the ground, and sightings gathered into finds.
No simulator, detector or network needed.

    .venv/bin/python -m unittest discover tests
"""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import finds  # noqa: E402
import geo  # noqa: E402
import search_plan  # noqa: E402

# The geometry tests below were worked out for a camera 25 deg below the nose; they test the maths, not the mount, so
# they keep that angle (set here, put back after) while the real mount is search_plan.PITCH_DEG.
REAL_TILT = finds.TILT


def setUpModule():
    finds.TILT = math.radians(25)


def tearDownModule():
    finds.TILT = REAL_TILT


class Mount(unittest.TestCase):
    def test_the_tilt_is_the_planners(self):
        self.assertAlmostEqual(REAL_TILT, math.radians(search_plan.PITCH_DEG))

    def test_the_model_is_mounted_at_that_tilt(self):
        sdf = (Path(__file__).resolve().parent.parent / "sim_models/x500_feed/model.sdf").read_text()
        self.assertIn(f"0 {REAL_TILT:.3f} 0</pose>", sdf)

LAT, LON = 35.6795, 139.7581
FLAT = geo.Flat(LAT, LON)                    # centred on the drone, so east/north are from the drone
NOW = 1798300000.0


class Level:
    """Flat ground at one height above sea level."""

    def __init__(self, h=10.0):
        self.h = h

    def height(self, east, north):
        return self.h


class Wall(Level):
    """Flat ground, then a 30 m high wall from 60 m north of the drone onwards."""

    def height(self, east, north):
        return 40.0 if north >= 60 else 10.0


class Edge(Level):
    """Ground heights that stop 20 m north of the drone (past the edge of the grid)."""

    def height(self, east, north):
        return 10.0 if north < 20 else None


def pose(height=50.0, ground=10.0, heading=0.0, pitch=0.0, roll=0.0):
    return {"lat": LAT, "lon": LON, "height": height, "amsl": ground + height, "heading": heading, "pitch": pitch, "roll": roll}


def feet(u, v, w=20):
    """A box whose bottom middle is pixel (u, v)."""
    return {"x0": u - w / 2, "y0": v - 60, "x1": u + w / 2, "y1": v, "score": 0.8, "label": "person"}


def where(spot):
    east, north = FLAT.metres(spot[0], spot[1])
    return east, north


FOCAL = 320 / math.tan(0.6)


class Locate(unittest.TestCase):
    def test_the_middle_of_the_picture_is_107_m_ahead_from_50_m_up(self):
        spot = finds.locate(feet(320, 180), pose(), Level(), FLAT)
        east, north = where(spot)
        self.assertAlmostEqual(north, 50 / math.tan(math.radians(25)), delta=0.3)     # 107.2 m
        self.assertAlmostEqual(east, 0, delta=0.1)
        self.assertAlmostEqual(spot[2], 10.0)

    def test_the_bottom_edge_is_nearer(self):
        east, north = where(finds.locate(feet(320, 360), pose(), Level(), FLAT))
        down = math.radians(25) + math.atan(180 / FOCAL)                                # 46 deg below level
        self.assertAlmostEqual(north, 50 / math.tan(down), delta=0.3)                   # 48 m
        self.assertAlmostEqual(east, 0, delta=0.1)

    def test_the_left_edge_is_to_the_left(self):
        east, north = where(finds.locate(feet(0, 180), pose(), Level(), FLAT))
        reach = 50 / math.sin(math.radians(25))                                         # along the camera's middle row
        self.assertAlmostEqual(north, reach * math.cos(math.radians(25)), delta=0.3)
        self.assertAlmostEqual(east, -reach * 320 / FOCAL, delta=0.3)                   # 81 m west

    def test_the_top_edge_is_too_far_to_share(self):
        self.assertIsNone(finds.locate(feet(320, 1), pose(), Level(), FLAT))            # about 720 m away

    def test_heading_turns_the_place(self):
        east, north = where(finds.locate(feet(320, 180), pose(heading=90), Level(), FLAT))
        self.assertAlmostEqual(east, 107.2, delta=0.3)
        self.assertAlmostEqual(north, 0, delta=0.1)

    def test_nose_down_looks_nearer(self):
        east, north = where(finds.locate(feet(320, 180), pose(pitch=-10), Level(), FLAT))
        self.assertAlmostEqual(north, 50 / math.tan(math.radians(35)), delta=0.3)       # 71 m

    def test_right_wing_down_looks_left(self):
        east, north = where(finds.locate(feet(320, 180), pose(roll=10), Level(), FLAT))
        self.assertAlmostEqual(east, -50 * math.tan(math.radians(10)), delta=0.3)
        self.assertAlmostEqual(north, 107.2 / math.cos(math.radians(10)), delta=0.4)

    def test_a_ray_that_never_comes_down_finds_nothing(self):
        self.assertIsNone(finds.locate(feet(320, 100), pose(pitch=40), Level(), FLAT))

    def test_a_camera_under_the_ground_finds_nothing(self):
        self.assertIsNone(finds.locate(feet(320, 180), pose(), Level(h=100), FLAT))

    def test_a_wall_stops_the_ray(self):
        spot = finds.locate(feet(320, 150), pose(), Wall(), FLAT)          # would reach the open ground 140 m out
        east, north = where(spot)
        self.assertAlmostEqual(north, 60, delta=0.2)
        self.assertAlmostEqual(spot[2], 40.0)

    def test_without_heights_the_ground_is_the_take_off_level(self):
        for ground in (None, Edge()):
            east, north = where(finds.locate(feet(320, 180), pose(), ground, FLAT))
            self.assertAlmostEqual(north, 107.2, delta=0.3)

    def test_no_flat_map_measures_from_the_drone(self):
        a = finds.locate(feet(320, 180), pose(), None)
        b = finds.locate(feet(320, 180), pose(), None, FLAT)
        self.assertAlmostEqual(a[0], b[0], places=7)
        self.assertAlmostEqual(a[1], b[1], places=7)

    def test_further_and_flatter_is_less_sure(self):
        near = finds.locate(feet(320, 360), pose(), Level(), FLAT)[3]
        mid = finds.locate(feet(320, 180), pose(), Level(), FLAT)[3]
        far = finds.locate(feet(320, 135), pose(), Level(), FLAT)[3]      # 141 m: inside MAX_RANGE
        self.assertLess(near, mid)
        self.assertLess(mid, far)
        self.assertGreaterEqual(near, finds.NEAREST)

    def test_a_broken_box_or_pose_is_nothing(self):
        self.assertIsNone(finds.locate({"x0": 1}, pose(), Level(), FLAT))
        self.assertIsNone(finds.locate(feet(320, 180), {"lat": LAT}, Level(), FLAT))
        self.assertIsNone(finds.locate(feet(float("nan"), 180), pose(), Level(), FLAT))


def frame(t, boxes, drone=0, **p):
    return {"t": t, "drone": drone, "pose": pose(**p), "width": 640, "height": 360, "boxes": boxes}


class Book(unittest.TestCase):
    def test_the_same_person_seen_again_is_one_find(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [feet(320, 180)]), NOW, FLAT, Level()), [1])
        box = dict(feet(325, 182), score=0.95)                            # a little to one side, a better score
        self.assertEqual(book.add_frame(frame(NOW + 0.5, [box]), NOW + 0.5, FLAT, Level()), [])
        [f] = book.listing()
        self.assertEqual((f["n"], f["sightings"], f["state"], f["drone"]), (1, 2, finds.POSSIBLE, 0))
        self.assertEqual(f["best_score"], 0.95)
        self.assertEqual(f["snapshot"], f"{int(round((NOW + 0.5) * 1000))}.jpg")    # the better picture
        self.assertEqual((f["first_seen"], f["last_seen"]), (NOW, NOW + 0.5))
        north = where((f["lat"], f["lon"]))[1]
        self.assertTrue(106 < north < 109)                                 # between the two sightings

    def test_far_apart_are_two_finds_numbered_in_order(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [feet(320, 180)]), NOW, FLAT, Level())
        self.assertEqual(book.add_frame(frame(NOW + 1, [feet(320, 300)]), NOW + 1, FLAT, Level()), [2])
        self.assertEqual([f["n"] for f in book.listing()], [1, 2])

    def test_two_people_side_by_side_in_one_picture_are_two_finds(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [feet(310, 180), feet(330, 180)]), NOW, FLAT, Level()), [1, 2])   # ~5 m apart

    def test_one_person_boxed_twice_in_a_picture_is_one_find(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [feet(320, 180), feet(321, 181)]), NOW, FLAT, Level()), [1])
        self.assertEqual(len(book.listing()), 1)

    def test_pictures_from_near_the_ground_are_not_searched(self):
        book = finds.FindBook()
        low = frame(NOW, [feet(320, 180)])
        low["pose"] = {**low["pose"], "height": 2.3}       # parked or taking off: the other drone, the crew
        self.assertEqual(book.add_frame(low, NOW, FLAT, Level()), [])

    def test_a_frame_listed_twice_counts_once(self):
        book = finds.FindBook()
        f = frame(NOW, [feet(320, 180)])
        book.add_frame(f, NOW, FLAT, Level())
        book.add_frame(f, NOW + 0.5, FLAT, Level())
        self.assertEqual(book.listing()[0]["sightings"], 1)

    def test_other_labels_and_misses_are_ignored(self):
        book = finds.FindBook()
        car = dict(feet(320, 180), label="car")
        self.assertEqual(book.add_frame(frame(NOW, [car, feet(320, 1)]), NOW, FLAT, Level()), [])
        self.assertEqual(book.add_frame({"boxes": []}, NOW, FLAT, Level()), [])

    def test_a_missing_picture_is_not_offered(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [feet(320, 180)]), NOW, FLAT, Level(), snapshot_exists=lambda name: False)
        self.assertIsNone(book.listing()[0]["snapshot"])

    def test_possible_finds_expire_confirmed_ones_stay(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [feet(320, 180)]), NOW, FLAT, Level())
        book.add_frame(frame(NOW + 1, [feet(320, 300)]), NOW + 1, FLAT, Level())
        book.mark(2, finds.CONFIRMED, "Kwaw")
        self.assertEqual(book.tidy(NOW + 599), [])
        gone = book.tidy(NOW + 601)
        self.assertEqual([f.n for f in gone], [1])
        self.assertEqual([f["n"] for f in book.listing()], [2])
        self.assertEqual(book.tidy(NOW + 99999), [])

    def test_a_false_find_quietly_takes_its_sightings(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [feet(320, 180)]), NOW, FLAT, Level())
        f = book.mark(1, finds.FALSE, "Kwaw")
        self.assertEqual((f.state, f.by), (finds.FALSE, "Kwaw"))
        self.assertEqual(book.add_frame(frame(NOW + 5, [feet(320, 180)]), NOW + 5, FLAT, Level()), [])
        self.assertEqual(book.get(1).sightings, 2)
        self.assertEqual(book.tidy(NOW + 700), [])                         # dropped, but nothing for the phones
        self.assertIsNone(book.get(1))

    def test_marking_needs_a_real_find_and_state(self):
        book = finds.FindBook()
        self.assertIsNone(book.mark(9, finds.CONFIRMED, "Kwaw"))
        with self.assertRaises(ValueError):
            book.mark(1, "maybe", "Kwaw")

    def test_numbers_are_not_reused_after_expiry(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [feet(320, 180)]), NOW, FLAT, Level())
        book.tidy(NOW + 700)
        self.assertEqual(book.add_frame(frame(NOW + 701, [feet(320, 180)]), NOW + 701, FLAT, Level()), [2])

    def test_clearing_returns_what_phones_show(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [feet(320, 180), feet(320, 300)]), NOW, FLAT, Level())
        book.mark(2, finds.FALSE, "x")
        self.assertEqual([f.n for f in book.clear()], [1])
        self.assertEqual(book.listing(), [])


def unsure(u, v, score=0.5, **extra):
    """A box the detector is not very sure of (below finds.SURE)."""
    return {**feet(u, v), "score": score, **extra}


class Persistence(unittest.TestCase):
    """A sighting reaches the phones only once it has held up: candidates first."""

    def test_one_unsure_sighting_is_a_candidate(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level()), [])
        [f] = book.listing()
        self.assertEqual((f["n"], f["state"]), (1, finds.CANDIDATE))

    def test_three_pictures_within_ten_seconds_make_it_possible(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level()), [])
        self.assertEqual(book.add_frame(frame(NOW + 4, [unsure(321, 180)]), NOW + 4, FLAT, Level()), [])
        self.assertEqual(book.add_frame(frame(NOW + 9, [unsure(320, 181)]), NOW + 9, FLAT, Level()), [1])
        self.assertEqual(book.get(1).state, finds.POSSIBLE)
        self.assertEqual(book.add_frame(frame(NOW + 10, [unsure(320, 180)]), NOW + 10, FLAT, Level()), [])   # once only

    def test_pictures_too_far_apart_in_time_do_not_add_up(self):
        book = finds.FindBook()
        for i, t in enumerate((0, 6, 12, 18)):                   # never three within 10 s
            self.assertEqual(book.add_frame(frame(NOW + t, [unsure(320, 180)]), NOW + t, FLAT, Level()), [], i)
        self.assertEqual((book.get(1).state, book.get(1).sightings), (finds.CANDIDATE, 4))

    def test_one_picture_listed_twice_is_one_picture(self):
        book = finds.FindBook()
        f = frame(NOW, [unsure(320, 180)])
        for _ in range(3):
            book.add_frame(f, NOW, FLAT, Level())
        self.assertEqual(book.get(1).state, finds.CANDIDATE)

    def test_one_very_sure_sighting_is_enough(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [unsure(320, 180, score=0.75)]), NOW, FLAT, Level()), [1])

    def test_a_sure_sighting_later_promotes_a_candidate(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level())
        self.assertEqual(book.add_frame(frame(NOW + 30, [unsure(320, 180, score=0.9)]), NOW + 30, FLAT, Level()), [1])

    def test_candidates_are_forgotten_after_a_minute_quietly(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level())
        self.assertEqual(book.tidy(NOW + 59), [])
        self.assertIsNotNone(book.get(1))
        self.assertEqual(book.tidy(NOW + 61), [])                  # gone, and nothing for the phones
        self.assertIsNone(book.get(1))

    def test_a_candidate_can_be_confirmed_or_called_false(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180), unsure(320, 300)]), NOW, FLAT, Level())
        self.assertEqual(book.mark(1, finds.CONFIRMED, "Kwaw").state, finds.CONFIRMED)
        self.assertEqual(book.mark(2, finds.FALSE, "Kwaw").state, finds.FALSE)
        self.assertEqual(book.add_frame(frame(NOW + 1, [unsure(320, 300, score=0.9)]), NOW + 1, FLAT, Level()), [])

    def test_clearing_leaves_candidates_off_the_phones_list(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180), feet(320, 300)]), NOW, FLAT, Level())
        self.assertEqual([f.n for f in book.clear()], [2])


class Threshold(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(finds.FindBook().settings(), {"min_score": 0.35, "min_frames": 3, "window_s": 10.0, "sure": 0.75})

    def test_boxes_below_the_threshold_are_ignored(self):
        book = finds.FindBook()
        self.assertEqual(book.add_frame(frame(NOW, [unsure(320, 180, score=0.34)]), NOW, FLAT, Level()), [])
        self.assertEqual(book.listing(), [])
        book.add_frame(frame(NOW + 1, [unsure(320, 180, score=0.35)]), NOW + 1, FLAT, Level())
        self.assertEqual(len(book.listing()), 1)

    def test_raising_the_threshold(self):
        book = finds.FindBook()
        book.configure(min_score=0.6)
        book.add_frame(frame(NOW, [unsure(320, 180, score=0.55)]), NOW, FLAT, Level())
        self.assertEqual(book.listing(), [])

    def test_fewer_pictures_needed_promotes_waiting_candidates(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level())
        book.add_frame(frame(NOW + 1, [unsure(320, 180)]), NOW + 1, FLAT, Level())
        self.assertEqual(book.configure(min_frames=2), [1])
        self.assertEqual(book.get(1).state, finds.POSSIBLE)
        self.assertEqual(book.configure(min_frames=1), [])

    def test_one_picture_is_enough_when_asked(self):
        book = finds.FindBook(min_frames=1)
        self.assertEqual(book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level()), [1])

    def test_out_of_range_changes_nothing(self):
        book = finds.FindBook()
        for bad in ({"min_score": 0.1}, {"min_score": 0.95}, {"min_score": "0.5"}, {"min_score": float("nan")},
                    {"min_score": True}, {"min_frames": 0}, {"min_frames": 11}, {"min_frames": 2.5},
                    {"min_score": 0.5, "min_frames": 0}):
            with self.assertRaises(ValueError, msg=bad):
                book.configure(**bad)
        self.assertEqual((book.min_score, book.min_frames), (0.35, 3))
        book.configure(min_score=0.2, min_frames=10)
        book.configure(min_score=0.9, min_frames=1.0)
        self.assertEqual((book.min_score, book.min_frames), (0.9, 1))


class Crop(unittest.TestCase):
    def test_the_best_sightings_box_goes_with_its_picture(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level())
        f = book.get(1)
        self.assertEqual((f.box, f.frame, f.snapshot), ([310, 120, 330, 180], [640, 360], finds.snapshot_name(NOW)))
        book.add_frame(frame(NOW + 1, [unsure(322, 181, score=0.4)]), NOW + 1, FLAT, Level())     # worse: kept
        self.assertEqual(f.box, [310, 120, 330, 180])
        book.add_frame(frame(NOW + 2, [unsure(324, 182, score=0.7)]), NOW + 2, FLAT, Level())     # better: taken
        self.assertEqual((f.box, f.snapshot), ([314, 122, 334, 182], finds.snapshot_name(NOW + 2)))
        self.assertEqual(book.listing()[0]["box"], [314, 122, 334, 182])

    def test_a_better_sighting_without_its_picture_keeps_the_old_box(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180)]), NOW, FLAT, Level())
        book.add_frame(frame(NOW + 1, [unsure(324, 182, score=0.7)]), NOW + 1, FLAT, Level(), snapshot_exists=lambda n: False)
        f = book.get(1)
        self.assertEqual((f.best_score, f.box, f.snapshot), (0.7, [310, 120, 330, 180], finds.snapshot_name(NOW)))

    def test_the_picture_size_is_the_frames(self):
        book = finds.FindBook()
        fr = dict(frame(NOW, [unsure(640, 720, w=40)]), width=1280, height=720)
        book.add_frame(fr, NOW, FLAT, Level())
        self.assertEqual(book.get(1).frame, [1280, 720])

    def test_pixels(self):
        self.assertEqual(finds.pixels(["1.4", 2.6]), [1, 3])
        self.assertIsNone(finds.pixels([1, float("inf")]))
        self.assertIsNone(finds.pixels([1, None]))


class Clues(unittest.TestCase):
    def test_a_backpack_is_a_clue(self):
        book = finds.FindBook(min_frames=1)
        book.add_frame(frame(NOW, [unsure(320, 180, label="backpack")]), NOW, FLAT, Level())
        f = book.get(1)
        self.assertEqual((f.kind, f.label), ("clue", "backpack"))

    def test_every_clue_word(self):
        self.assertEqual(finds.CLUES, ("backpack", "handbag", "suitcase", "umbrella"))
        for label in finds.CLUES:
            book = finds.FindBook()
            book.add_frame(frame(NOW, [unsure(320, 180, label=label)]), NOW, FLAT, Level())
            self.assertEqual(book.get(1).kind, "clue", label)

    def test_a_person_and_their_bag_are_two_finds(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180), unsure(321, 180, label="backpack")]), NOW, FLAT, Level())
        self.assertEqual([(f["kind"], f["label"]) for f in book.listing()], [("person", "person"), ("clue", "backpack")])
        book.add_frame(frame(NOW + 1, [unsure(320, 180, label="backpack")]), NOW + 1, FLAT, Level())    # joins the bag
        book.add_frame(frame(NOW + 2, [unsure(320, 180)]), NOW + 2, FLAT, Level())                      # joins the person
        self.assertEqual([f["sightings"] for f in book.listing()], [2, 2])

    def test_different_clues_do_not_merge(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180, label="umbrella")]), NOW, FLAT, Level())
        book.add_frame(frame(NOW + 1, [unsure(320, 180, label="suitcase")]), NOW + 1, FLAT, Level())
        self.assertEqual([f["label"] for f in book.listing()], ["umbrella", "suitcase"])

    def test_the_colour_word(self):
        book = finds.FindBook()
        book.add_frame(frame(NOW, [unsure(320, 180, colour="Red"), unsure(320, 300, colour="<b>x</b>")]), NOW, FLAT, Level())
        self.assertEqual([f["colour"] for f in book.listing()], ["red", None])
        book.add_frame(frame(NOW + 1, [unsure(320, 300, colour="dark blue")]), NOW + 1, FLAT, Level())
        self.assertEqual(book.get(2).colour, "dark blue")              # the first colour it is given
        self.assertIsNone(finds.colour_word(7))


class Commands(unittest.TestCase):
    def test_look(self):
        for text in ("look 3", "Look again 3", "look at #3", "drone look 3!"):
            self.assertEqual(finds.parse_command(text), (finds.LOOK, 3), text)
        self.assertIsNone(finds.parse_command("look"))
        self.assertIsNone(finds.parse_command("look around 3"))

    def test_confirm_and_false(self):
        self.assertEqual(finds.parse_command("confirm 3"), (finds.CONFIRMED, 3))
        self.assertEqual(finds.parse_command("CONFIRM #3"), (finds.CONFIRMED, 3))
        self.assertEqual(finds.parse_command("  False 12. "), (finds.FALSE, 12))
        self.assertEqual(finds.parse_command("drone, confirmed 4"), (finds.CONFIRMED, 4))

    def test_anything_else_is_not_a_command(self):
        for text in ("confirm", "goto me", "confirm 3 people over there", "please confirm 3", "", None, "false -2"):
            self.assertIsNone(finds.parse_command(text), text)


class Fetch(unittest.TestCase):
    def test_a_quiet_or_broken_detector_is_none(self):
        def down(url, timeout):
            raise OSError("refused")
        self.assertIsNone(finds.fetch(opener=down))

    def test_its_answer_is_read(self):
        import io

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        self.assertEqual(finds.fetch(opener=lambda url, timeout: Answer(b'{"frames": [], "running": true}')),
                         {"frames": [], "running": True})
        self.assertIsNone(finds.fetch(opener=lambda url, timeout: Answer(b"[1]")))
        self.assertIsNone(finds.fetch(opener=lambda url, timeout: Answer(b"not json")))


if __name__ == "__main__":
    unittest.main()
