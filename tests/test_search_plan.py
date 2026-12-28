"""Checks for search_plan.py: lawnmower search patterns, sharing an area between drones, and coverage. Pure maths:
no simulator or internet needed.

    .venv/bin/python -m unittest discover tests
"""
import json
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import search_plan as sp  # noqa: E402
from geo import Flat  # noqa: E402

HERE = Flat(57.15, -2.10)                                  # near Aberdeen: shapes are drawn in metres around here


def shape(corners):
    """(lat, lon) corners from (east, north) metres."""
    return [HERE.latlon(e, n) for e, n in corners]


def metres(points):
    return [HERE.metres(lat, lon) for lat, lon in points]


RECT = [(0, 0), (400, 0), (400, 250), (0, 250)]
ROTATED = [(0, 0), (300, 173), (200, 346), (-100, 173)]            # a 346 x 200 m rectangle turned 30 degrees
TRIANGLE = [(0, 0), (400, 0), (100, 300)]
L_SHAPE = [(0, 0), (400, 0), (400, 120), (120, 120), (120, 400), (0, 400)]
U_SHAPE = [(0, 0), (300, 0), (300, 300), (200, 300), (200, 80), (100, 80), (100, 300), (0, 300)]


def distance_outside(p, corners):
    """0 if p is inside the polygon (metres), else its distance to the nearest edge."""
    if sp._inside(corners, p):
        return 0.0
    best = math.inf
    for a, b in zip(corners, corners[1:] + corners[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)))
        best = min(best, math.dist(p, (a[0] + t * dx, a[1] + t * dy)))
    return best


def legs_inside(test, waypoints, corners):
    """Every straight leg between waypoints stays within 1 m of the outline: checked every 2 m along it."""
    pts = metres(waypoints)
    for a, b in zip(pts, pts[1:]):
        steps = max(1, int(math.dist(a, b) / 2))
        for s in range(steps + 1):
            t = s / steps
            p = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            test.assertLessEqual(distance_outside(p, corners), 1.0, (a, b))


def fly(coverage, waypoints, height_m, step_m=2.0):
    """Fly straight between the waypoints in 2 m steps, nose pointing the way it goes, marking what the camera sees."""
    for (a, o), (b, q) in zip(waypoints, waypoints[1:]):
        (x0, y0), (x1, y1) = HERE.metres(a, o), HERE.metres(b, q)
        length = math.hypot(x1 - x0, y1 - y0)
        heading = math.degrees(math.atan2(x1 - x0, y1 - y0))
        steps = max(1, int(length / step_m))
        for s in range(steps + 1):
            t = s / steps
            coverage.see(*HERE.latlon(x0 + t * (x1 - x0), y0 + t * (y1 - y0)), heading, height_m)


class Footprint(unittest.TestCase):
    def test_camera_numbers(self):
        # bottom row PITCH + half the vertical view down; middle row PITCH down (45 deg: 0.44 and 1.0 heights ahead)
        pitch, half_v = math.radians(sp.PITCH_DEG), math.atan(math.tan(0.6) * 180 / 320)
        self.assertAlmostEqual(sp.NEAR_AHEAD, 1 / math.tan(pitch + half_v), places=3)
        self.assertAlmostEqual(sp.FAR_AHEAD, 1 / math.tan(pitch), places=6)
        self.assertAlmostEqual(sp.FAR_HALF, math.tan(0.6) / math.sin(pitch), places=6)
        self.assertLess(sp.NEAR_HALF, sp.FAR_HALF)

    def test_corners_ahead_of_a_north_facing_drone(self):
        corners = metres(sp.footprint(*HERE.latlon(0, 0), 0, 40))
        nl, nr, fr, fl = corners
        self.assertAlmostEqual(nl[1], sp.NEAR_AHEAD * 40, delta=0.2)
        self.assertAlmostEqual(fl[1], sp.FAR_AHEAD * 40, delta=0.2)
        self.assertLess(nl[0], 0)                          # left is west when facing north
        self.assertGreater(nr[0], 0)
        self.assertAlmostEqual(nr[0] - nl[0], 2 * sp.NEAR_HALF * 40, delta=0.2)
        self.assertAlmostEqual(fr[0] - fl[0], 2 * sp.FAR_HALF * 40, delta=0.2)

    def test_heading_east_turns_it(self):
        corners = metres(sp.footprint(*HERE.latlon(0, 0), 90, 30))
        for e, n in corners:
            self.assertGreater(e, sp.NEAR_AHEAD * 30 - 0.5)   # all of it ahead, to the east
        self.assertGreater(corners[0][1], 0)               # near-left is north when facing east

    def test_bad_height(self):
        with self.assertRaises(ValueError):
            sp.footprint(*HERE.latlon(0, 0), 0, 5)


class Spacing(unittest.TestCase):
    def test_grows_with_height(self):
        widths = [sp.spacing_for(h) for h in (10, 20, 40, 60)]
        self.assertEqual(widths, sorted(widths))
        self.assertLess(widths[0], widths[-1])

    def test_is_the_near_width_less_overlap(self):
        self.assertAlmostEqual(sp.spacing_for(30, 0.2), 2 * sp.NEAR_HALF * 30 * 0.8)

    def test_clamped(self):
        self.assertEqual(sp.spacing_for(120, 0), sp.MAX_SPACING_M)
        self.assertGreaterEqual(sp.spacing_for(10, 0.85), sp.MIN_SPACING_M)

    def test_plan_spacing_grows_with_height(self):
        low, high = sp.plan(shape(RECT), 20), sp.plan(shape(RECT), 50)
        self.assertLess(low["spacing_m"], high["spacing_m"])
        self.assertGreater(len(low["lines"]), len(high["lines"]))

    def test_bad_overlap(self):
        for o in (-0.1, 0.95):
            with self.assertRaises(ValueError):
                sp.plan(shape(RECT), 30, o)


class Plans(unittest.TestCase):
    def check_plan(self, corners, height, min_coverage=0.95):
        p = sp.plan(shape(corners), height)
        self.assertEqual(set(p), {"waypoints", "lines", "spacing_m", "length_m", "est_minutes"})
        self.assertGreaterEqual(len(p["waypoints"]), 2)
        for w in metres(p["waypoints"]):
            self.assertLessEqual(distance_outside(w, corners), 1.0, w)
        legs_inside(self, p["waypoints"], corners)
        c = sp.Coverage(shape(corners), 5)
        fly(c, p["waypoints"], height)
        self.assertGreaterEqual(c.fraction(), min_coverage)
        flown = sum(math.dist(a, b) for a, b in zip(metres(p["waypoints"]), metres(p["waypoints"])[1:]))
        self.assertAlmostEqual(p["length_m"], flown, delta=1.0)
        self.assertGreater(p["est_minutes"], p["length_m"] / sp.CRUISE_MS / 60)   # turns cost time too
        return p

    def test_rectangle_lines_run_the_long_way(self):
        p = self.check_plan(RECT, 30)
        for a, b in (metres(line) for line in p["lines"]):
            self.assertAlmostEqual(a[1], b[1], delta=0.5)  # east-west lines across a 400 x 250 m field
            self.assertGreater(abs(b[0] - a[0]), 390)
        self.assertEqual(len(p["lines"]), math.ceil(250 / p["spacing_m"]))

    def test_lines_alternate_direction(self):
        p = sp.plan(shape(RECT), 30)
        signs = [math.copysign(1, b[0] - a[0]) for a, b in (metres(line) for line in p["lines"])]
        self.assertTrue(all(s != t for s, t in zip(signs, signs[1:])))

    def test_rotated_rectangle_follows_its_long_side(self):
        p = self.check_plan(ROTATED, 30)
        a, b = metres(p["lines"][0])
        angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180
        self.assertAlmostEqual(angle, 30, delta=1)         # the 346 m side points 30 degrees north of east
        self.assertEqual(len(p["lines"]), math.ceil(200 / p["spacing_m"]))

    def test_triangle(self):
        self.check_plan(TRIANGLE, 30)

    def test_concave_l_and_u(self):
        self.check_plan(L_SHAPE, 30)
        p = self.check_plan(U_SHAPE, 25)
        # the U's arms are cut by lines across them: each piece is its own pass, no pass crosses the gap
        for line in p["lines"]:
            mid = tuple((a + b) / 2 for a, b in zip(*metres(line)))
            self.assertLessEqual(distance_outside(mid, U_SHAPE), 1.0)

    def test_direction_and_closing_corner_do_not_matter(self):
        base = sp.plan(shape(RECT), 30)
        for corners in (RECT[::-1], RECT + RECT[:1]):
            other = sp.plan(shape(corners), 30)
            self.assertAlmostEqual(other["length_m"], base["length_m"], delta=1)
            self.assertEqual(len(other["lines"]), len(base["lines"]))

    def test_accepts_lists_from_json(self):
        p = sp.plan([list(c) for c in shape(RECT)], 30)
        self.assertGreater(len(p["lines"]), 1)

    def test_more_height_means_less_flying(self):
        self.assertGreater(sp.plan(shape(RECT), 20)["est_minutes"], sp.plan(shape(RECT), 60)["est_minutes"])


class RandomShapes(unittest.TestCase):
    """Jagged star shapes (concave, many corners), fixed seeds so a failure repeats."""

    def test_stay_inside_and_see_it_all(self):
        tried = 0
        for seed in range(15):
            rng = random.Random(seed)
            angles = sorted(rng.uniform(0, 2 * math.pi) for _ in range(rng.randint(5, 14)))
            corners = [(r * math.cos(a), r * math.sin(a)) for a in angles for r in [rng.uniform(80, 400)]]
            if abs(sp._area(corners)) < 40000:
                continue
            tried += 1
            height = rng.choice((20, 35, 50))
            p = sp.plan(shape(corners), height)
            for w in metres(p["waypoints"]):
                self.assertLessEqual(distance_outside(w, corners), 1.0, f"seed {seed}")
            legs_inside(self, p["waypoints"], corners)
            c = sp.Coverage(shape(corners), 5)
            fly(c, p["waypoints"], height)
            self.assertGreaterEqual(c.fraction(), 0.95, f"seed {seed}")
        self.assertGreater(tried, 8)


class Refusals(unittest.TestCase):
    def refused(self, corners, height=30):
        with self.assertRaises(ValueError) as e:
            sp.plan(corners, height)
        self.assertTrue(str(e.exception))
        return str(e.exception)

    def test_tiny(self):
        self.assertIn("small", self.refused(shape([(0, 0), (5, 0), (5, 5), (0, 5)])))

    def test_huge(self):
        self.assertIn("big", self.refused(shape([(0, 0), (2500, 0), (2500, 2000), (0, 2000)])))

    def test_degenerate(self):
        self.refused(shape([(0, 0), (100, 0), (200, 0)]))          # all in a line
        self.refused(shape([(0, 0), (100, 0)]))
        self.refused(shape([(0, 0), (0, 0), (0, 0)]))
        self.refused([])
        self.refused([(57.1, "x"), (1, 2), (3, 4)])
        self.refused([(95, 0), (95, 1), (96, 0)])
        self.refused("not a shape")

    def test_crossed_edges(self):
        self.assertIn("cross", self.refused(shape([(0, 0), (100, 100), (100, 0), (0, 100)])))

    def test_heights(self):
        for h in (9, 121, -5, float("nan")):
            self.refused(shape(RECT), h)


class Split(unittest.TestCase):
    def check_split(self, corners, n, height=25):
        plans = sp.split(shape(corners), n, height)
        self.assertEqual(len(plans), n)
        whole = sp.Coverage(shape(corners), 5)
        for p in plans:
            for w in metres(p["waypoints"]):
                self.assertLessEqual(distance_outside(w, corners), 1.0)
            legs_inside(self, p["waypoints"], corners)
            fly(whole, p["waypoints"], height)
        self.assertGreaterEqual(whole.fraction(), 0.95)           # together they search all of it
        return plans

    def test_lengths_similar(self):
        plans = self.check_split(RECT, 2)
        a, b = (p["length_m"] for p in plans)
        self.assertLess(abs(a - b) / max(a, b), 0.35)

    def test_pieces_have_equal_areas(self):
        for corners, n in ((RECT, 2), (TRIANGLE, 3), (L_SHAPE, 3), (U_SHAPE, 2)):
            flat, m = sp._flatten(shape(corners))
            d = sp._sweep_direction(m)
            nrm = (-d[1], d[0])
            plans = self.check_split(corners, n)
            # each strip's passes (hops may go round corners) sit inside its own band across the shape; measure the band's area
            bands = []
            for p in plans:
                vs = [x * nrm[0] + y * nrm[1] for line in p["lines"] for x, y in (flat.metres(*w) for w in line)]
                bands.append((min(vs), max(vs)))
            bands.sort()
            self.assertTrue(all(b0[1] < b1[0] for b0, b1 in zip(bands, bands[1:])))   # no overlapping strips
            total = sp._area(m)
            cuts = [sp._area(sp._clip(m, nrm, -1e9, (b0[1] + b1[0]) / 2)) for b0, b1 in zip(bands, bands[1:])]
            areas = [b - a for a, b in zip([0.0] + cuts, cuts + [total])]
            for a in areas:
                self.assertAlmostEqual(a / total, 1 / n, delta=0.12)

    def test_one_drone_is_the_plain_plan(self):
        one = sp.split(shape(RECT), 1, 30)[0]
        self.assertAlmostEqual(one["length_m"], sp.plan(shape(RECT), 30)["length_m"], delta=1)

    def test_bad_counts(self):
        for n in (0, -1, 2.5, True, 99):
            with self.assertRaises(ValueError):
                sp.split(shape(RECT), n, 30)

    def strip_areas(self, corners, n, weights):
        plans = sp.split(shape(corners), n, 25, weights=weights)
        flat, _ = sp._flatten(shape(corners))
        return [sp._area([flat.metres(*p) for p in plan["strip"]]) for plan in plans]

    def test_weighted_strips_follow_the_battery_left(self):
        for corners, weights in ((RECT, [10, 30]), (TRIANGLE, [3, 1, 2]), (L_SHAPE, [20, 5, 5]), (U_SHAPE, [1, 2])):
            areas = self.strip_areas(corners, len(weights), weights)
            for a, w in zip(areas, weights):
                self.assertAlmostEqual(a / sum(areas), w / sum(weights), delta=0.02)

    def test_no_weights_or_equal_weights_are_the_old_equal_split(self):
        plain = sp.split(shape(RECT), 3, 25)
        self.assertEqual([p["strip"] for p in plain], [p["strip"] for p in sp.split(shape(RECT), 3, 25, weights=[7, 7, 7])])
        for a in self.strip_areas(RECT, 3, None):
            self.assertAlmostEqual(a, 400 * 250 / 3, delta=400 * 250 * 0.01)

    def test_bad_weights(self):
        for w in ([1], [1, 0], [1, -2], [1, float("nan")], [1, float("inf")], [1, 2, 3]):
            with self.assertRaises(ValueError):
                sp.split(shape(RECT), 2, 30, weights=w)


class CoverageGrid(unittest.TestCase):
    def test_starts_empty_and_fills(self):
        c = sp.Coverage(shape(RECT), 10)
        self.assertEqual(c.fraction(), 0)
        self.assertEqual(len(c.cells), 40 * 25)
        c.see(*HERE.latlon(200, 0), 0, 40)
        self.assertGreater(c.fraction(), 0)
        for lat, lon in c.seen_cells():
            e, n = HERE.metres(lat, lon)
            self.assertGreater(n, sp.NEAR_AHEAD * 40 - 10)          # only ahead of the drone
            self.assertLess(n, sp.FAR_AHEAD * 40 + 10)

    def test_looking_away_sees_nothing(self):
        c = sp.Coverage(shape(RECT), 5)
        c.see(*HERE.latlon(200, -1), 180, 40)              # on the south edge, facing south: all outside
        self.assertEqual(c.fraction(), 0)

    def test_on_the_ground_sees_nothing(self):
        c = sp.Coverage(shape(RECT), 5)
        c.see(*HERE.latlon(200, 100), 0, 1)
        self.assertEqual(c.fraction(), 0)

    def test_concave_gap_is_not_counted(self):
        c = sp.Coverage(shape(U_SHAPE), 5)
        for i, j in c.cells:
            x, y = c._centre(i, j)
            e, n = HERE.metres(*c.flat.latlon(x, y))
            self.assertFalse(100 < e < 200 and n > 82, (e, n))

    def test_round_trip(self):
        c = sp.Coverage(shape(L_SHAPE), 5)
        fly(c, sp.plan(shape(L_SHAPE), 30)["waypoints"][:4], 30)
        d = c.to_dict()
        back = sp.Coverage.from_dict(json.loads(json.dumps(d)))
        self.assertEqual(back.seen, c.seen)
        self.assertEqual(back.cells, c.cells)
        self.assertAlmostEqual(back.fraction(), c.fraction())
        self.assertEqual(back.seen_cells(), c.seen_cells())

    def test_bad_cell_size(self):
        with self.assertRaises(ValueError):
            sp.Coverage(shape(RECT), 0)


if __name__ == "__main__":
    unittest.main()
