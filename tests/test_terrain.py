"""Checks for terrain.py (a search that follows the ground) and its use in search_run.py and steer.py, over made-up
ground: level, a steady slope, a ridge, a valley, a mountain. No simulator or network needed.

    .venv/bin/python -m unittest discover tests
"""
import math
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
import geo  # noqa: E402
import ground  # noqa: E402
import search_run as sr  # noqa: E402
import terrain  # noqa: E402

CENTRE = geo.Flat(57.1553, -2.078)
BASE = 100.0                  # the take-off spot's height above sea level, at the centre


def made_up(shape, outer=1000.0, step=10.0):
    """A ground.Ground whose height above sea level at (east, north) is shape(east, north), and ground(lat, lon) for it."""
    line = np.arange(-outer, outer + step / 2, step)
    east, north = np.meshgrid(line, line)
    g = ground.Ground(np.vectorize(shape)(east, north), step=step, outer=outer)
    return g, lambda lat, lon: g.height(*CENTRE.metres(lat, lon))


def level(e, n):
    return BASE


def slope(e, n):              # rising 1 m for every 10 m east
    return BASE + 0.1 * e


def ridge(e, n):              # 40 m high at 300 m east, its sides rising 1 m in 2.5 m (steeper than the drone climbs)
    return BASE + max(0.0, 40 - abs(e - 300) * 0.4)


def valley(e, n):             # 50 m deep at 300 m east, sides falling 1 m in 8 m (gentler than the drone descends)
    return BASE - max(0.0, 50 - abs(e - 300) * 0.125)


def bumps(e, n):              # rolling ground: 8 m up and down every 200 m
    return BASE + 8 * math.sin(e / 200 * 2 * math.pi)


def east_line(*easts):
    return [CENTRE.latlon(e, 0.0) for e in easts]


def flown(points, shape, every=1.0):
    """Along the straight legs between the waypoints, every metre: (metres along, height above take-off, ground above
    take-off), as the drone would fly them."""
    out, along = [], 0.0
    for (la0, lo0, a0), (la1, lo1, a1) in zip(points, points[1:]):
        (e0, n0), (e1, n1) = CENTRE.metres(la0, lo0), CENTRE.metres(la1, lo1)
        length = math.hypot(e1 - e0, n1 - n0)
        k = max(1, math.ceil(length / every))
        for j in range(k + 1):
            t = j / k
            out.append((along + length * t, a0 + (a1 - a0) * t, shape(e0 + (e1 - e0) * t, n0 + (n1 - n0) * t) - BASE))
        along += length
    return out


class Follow(unittest.TestCase):
    def assert_rules(self, points, shape, height):
        """Clear of the ground everywhere, within the height limits, never climbing or descending faster than CLIMB."""
        for _, alt, g in flown(points, shape):
            self.assertGreaterEqual(alt - terrain.ON_LEGS - g, terrain.CLEAR - 1e-6)
            self.assertTrue(terrain.LOW - 1e-6 <= alt <= terrain.HIGH + 1e-6, alt)
        for (la0, lo0, a0), (la1, lo1, a1) in zip(points, points[1:]):
            run = sr.metres((la0, lo0), (la1, lo1))
            if run > 0.01:
                self.assertLessEqual(abs(a1 - a0) / run, terrain.CLIMB + 1e-6)

    def test_level_ground_is_flown_exactly_as_planned(self):
        route = east_line(0, 400, 400, 0)
        _, fn = made_up(level)
        points = terrain.follow(route, 30, fn, BASE)
        self.assertEqual(len(points), 4)
        for (lat, lon, alt), (la, lo) in zip(points, route):
            self.assertAlmostEqual(lat, la)
            self.assertAlmostEqual(lon, lo)
            self.assertAlmostEqual(alt, 30)

    def test_a_steady_slope_keeps_the_height_above_the_ground(self):
        _, fn = made_up(slope)
        points = terrain.follow(east_line(0, 500), 30, fn, BASE)
        self.assert_rules(points, slope, 30)
        for _, alt, g in flown(points, slope):
            self.assertAlmostEqual(alt - g, 30, delta=terrain.SLACK)
        self.assertAlmostEqual(points[-1][2], 80)                  # 50 m higher ground at the far end

    def test_a_steep_ridge_is_climbed_before_it_rises_and_crossed_at_the_search_height(self):
        _, fn = made_up(ridge)
        points = terrain.follow(east_line(0, 600), 30, fn, BASE)
        self.assert_rules(points, ridge, 30)
        path = flown(points, ridge)
        crest = min(path, key=lambda p: abs(p[0] - 300))
        self.assertAlmostEqual(crest[1] - crest[2], 30, delta=0.5)     # over the top at the search height
        foot = min(path, key=lambda p: abs(p[0] - 200))                 # where the ground starts to rise
        self.assertGreater(foot[1] - foot[2], 45)                       # already well on the way up
        self.assertTrue(any(p[0] < 200 and p[1] > 31 for p in path))     # the climb began before the rise
        self.assertAlmostEqual(path[-1][1], 30, delta=0.01)             # and back down on the far side

    def test_a_deep_valley_never_takes_it_under_the_lowest_goto_height(self):
        _, fn = made_up(valley)
        points = terrain.follow(east_line(-200, 800), 20, fn, BASE)
        self.assert_rules(points, valley, 20)
        path = flown(points, valley)
        self.assertLessEqual(min(alt for _, alt, _ in path), terrain.LOW + terrain.SLACK)   # down to the lowest
        # on the way down the valley's side it follows: 20 m above ground where take-off's LOW allows
        side = min(path, key=lambda p: abs(p[0] - 140))                # 60 m east: ground 5 m under take-off
        self.assertAlmostEqual(side[2], -5, delta=0.01)
        self.assertAlmostEqual(side[1] - side[2], 20, delta=terrain.SLACK)
        bottom = min(path, key=lambda p: abs(p[0] - 500))                # the valley floor: higher than asked
        self.assertAlmostEqual(bottom[1] - bottom[2], terrain.LOW + 50, delta=terrain.SLACK)

    def test_rolling_ground_gets_waypoints_between_the_corners(self):
        _, fn = made_up(bumps)
        points = terrain.follow(east_line(0, 800), 25, fn, BASE)
        self.assert_rules(points, bumps, 25)
        self.assertGreater(len(points), 8)
        for _, alt, g in flown(points, bumps):
            self.assertLessEqual(alt - g, 25 + 2 * terrain.SLACK + 2)     # never far above the asked height

    def test_ground_too_high_to_clear_is_refused_and_merely_high_ground_is_flown_at_the_limit(self):
        _, fn = made_up(lambda e, n: BASE + (130 if 200 <= e <= 400 else 0))
        with self.assertRaises(terrain.Refused) as caught:
            terrain.follow(east_line(0, 600), 30, fn, BASE)
        self.assertIn("over the 120 m limit", str(caught.exception))
        hill = (lambda e, n: BASE + max(0.0, 100 - abs(e - 300) * 0.5))
        _, fn = made_up(hill)
        points = terrain.follow(east_line(0, 600), 40, fn, BASE)      # 40 m over a 100 m hill would need 140 m
        self.assert_rules(points, hill, 40)
        self.assertAlmostEqual(max(p[2] for p in points), terrain.HIGH)

    def test_ground_with_no_heights_is_refused(self):
        _, fn = made_up(level, outer=200)
        with self.assertRaises(terrain.Refused):
            terrain.follow(east_line(0, 400), 30, fn, BASE)          # past the grid's edge

    def test_the_rules_match_steers_goto_rules(self):
        import steer
        self.assertEqual((terrain.CLEAR, terrain.LOW, terrain.HIGH, terrain.ON_LEGS),
                         (steer.GOTO_CLEAR, steer.GOTO_LOW, steer.GOTO_HIGH, steer.ON_LEGS))
        if steer.GROUND is not None:                                  # the runner is handed the place's own ground
            lat, lon = steer.HERE_MAP.latlon(120.0, -80.0)
            self.assertEqual(steer.SEARCH.ground(lat, lon), steer.GROUND.height(120.0, -80.0))


def line_plan(polygon, height_m):
    """Two passes east and back over 0..500 m east, 10 and 30 m north (as search_plan.plan would give them)."""
    lines = [[CENTRE.latlon(0, 10), CENTRE.latlon(500, 10)], [CENTRE.latlon(500, 30), CENTRE.latlon(0, 30)]]
    return dict(waypoints=[p for line in lines for p in line], lines=lines, spacing_m=20.0, length_m=1020.0, est_minutes=4.0)


class Heights:
    """A coverage stand-in that remembers the heights it was given."""
    def __init__(self, polygon, cell_m=5):
        self.heights = []

    def see(self, lat, lon, heading_deg, height_m):
        self.heights.append(height_m)

    def fraction(self):
        return 0.5

    def seen_cells(self):
        return []


class Runner(unittest.TestCase):
    """search_run.Runner flying a search over the slope, with and without following the ground."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.goals, self.n, self.cleared = [], [0], []
        _, self.fn = made_up(slope)
        self.tel = {"lat": CENTRE.lat0, "lon": CENTRE.lon0, "height": 30.0, "amsl": BASE + 30.0, "armed": True,
                    "in_air": True, "mode": "HOLD", "heading": 90.0}

        def fly(goal, expected=None):
            self.goals.append(goal)
            self.n[0] += 1
        self.run = sr.Runner(fly, lambda goal: None, lambda: self.n[0], log=Path(self.dir.name) / "s.log",
                             plan=line_plan, coverage=Heights, clear=lambda p, a: self.cleared.append(a), ground=self.fn)
        self.square = [CENTRE.latlon(e, n) for e, n in ((0, 0), (500, 0), (500, 40), (0, 40))]

    def fly_it(self):
        self.assertTrue(self.run.approve()[0])
        for _ in range(500):
            self.run.step(self.tel)
            if self.run.current["state"] != sr.FLYING:
                break
            g = self.goals[-1]
            self.tel.update(lat=g["lat"], lon=g["lon"], height=g["alt"], amsl=BASE + g["alt"])
        self.assertEqual(self.run.current["state"], sr.DONE)

    def test_a_search_follows_the_ground_by_default(self):
        self.run.step(self.tel)                                       # the runner learns the take-off height
        ok, s = self.run.request(self.square, 30.0, "kwaw")
        self.assertTrue(ok, s)
        self.assertTrue(s["terrain"])
        self.fly_it()
        for g in self.goals:
            under = self.fn(g["lat"], g["lon"]) - BASE
            self.assertAlmostEqual(g["alt"] - under, 30, delta=terrain.SLACK + 0.01)
        self.assertGreater(max(g["alt"] for g in self.goals), 75)       # 50 m higher ground at the far end
        self.assertEqual(self.cleared, [])                              # terrain.py checked the clearance all along
        for h in self.run.cov.heights:                                  # the camera's real height above the ground
            self.assertAlmostEqual(h, 30, delta=terrain.SLACK + 0.01)
        self.assertTrue(self.run.history[-1]["terrain"])

    def test_terrain_false_keeps_one_height_above_take_off(self):
        self.run.step(self.tel)
        ask = sr.read_request({"polygon": [list(c) for c in self.square], "height": 30, "terrain": False})
        ok, s = self.run.request(**ask)
        self.assertFalse(s["terrain"])
        self.fly_it()
        self.assertTrue(all(g["alt"] == 30.0 for g in self.goals))
        self.assertEqual(len(self.goals), 4)
        self.assertEqual(self.cleared, [30.0])                          # steer.py's fixed-height path check

    def test_approve_waits_for_the_take_off_height(self):
        ok, _ = self.run.request(self.square, 30.0, "kwaw")             # no readings yet
        self.assertTrue(ok)
        ok, said = self.run.approve()
        self.assertFalse(ok)
        self.assertIn("not known yet", said)

    def test_a_search_over_ground_too_high_is_refused_at_once(self):
        _, fn = made_up(lambda e, n: BASE + (200 if e > 300 else 0))
        self.run.ground = fn
        self.run.step(self.tel)
        ok, said = self.run.request(self.square, 30.0, "kwaw")
        self.assertFalse(ok)
        self.assertIn("cannot follow the ground", said)
        self.assertIsNone(self.run.current)

    def test_no_ground_heights_means_one_height(self):
        self.run.ground = None
        self.run.step(self.tel)
        ok, s = self.run.request(self.square, 30.0, "kwaw")
        self.assertFalse(s["terrain"])

    def test_the_request_body_says_terrain_true_or_false(self):
        body = {"polygon": [list(c) for c in self.square], "height": 30}
        self.assertTrue(sr.read_request(body)["terrain"])
        self.assertFalse(sr.read_request({**body, "terrain": False})["terrain"])
        with self.assertRaises(ValueError):
            sr.read_request({**body, "terrain": "no"})


if __name__ == "__main__":
    unittest.main()
