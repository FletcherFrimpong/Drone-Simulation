"""The round-2 safety review's fixes: the SEARCH ALL climb covers the whole hop when following the ground, a Land or
Fly home just pressed is never undone by a separation hold, a look keeps a phone GOTO's limits, and Approve waits for
a look-again circle to finish."""
import unittest

import geo
import look_again
import search_run
import separation

C = geo.Flat(35.6789, 139.7591)
SQUARE = [C.latlon(e, n) for e, n in ((100, 0), (220, 0), (220, 80), (100, 80))]


def runner(**extra):
    return search_run.Runner(lambda goal, expected=None: None, lambda goal: None, lambda: 0, log="/dev/null", **extra)


class HopLift(unittest.TestCase):
    def test_following_the_ground_the_whole_hop_is_lifted(self):
        r = runner(ground=lambda lat, lon: 10.0)
        r.base, r.here = 10.0, C.latlon(0, 0)
        ok, s = r.request(SQUARE, 20, "t", transit_offset_m=10.0)
        self.assertTrue(ok, s)
        s = r.current
        self.assertIsNone(r._route(s, r.here))
        self.assertGreater(s["hop_end"], 0)                 # the hop starts at the drone, not the first waypoint
        for i in range(s["hop_end"] + 1):                   # every hop point, the first waypoint included, is lifted
            s["index"] = i
            self.assertAlmostEqual(r._goal(s)["alt"], s["route"][i][2] + 10.0, places=3)
        s["index"] = s["hop_end"] + 1                       # then back down to the search height
        self.assertAlmostEqual(r._goal(s)["alt"], s["route"][s["index"]][2], places=3)

    def test_at_one_height_only_the_first_waypoint_is_lifted(self):
        r = runner()
        ok, _ = r.request(SQUARE, 20, "t", transit_offset_m=5.0, terrain=False)
        self.assertTrue(ok)
        s = r.current
        self.assertEqual(s["hop_end"], 0)
        self.assertEqual(r._goal(s)["alt"], 25.0)
        s["index"] = 1
        self.assertEqual(r._goal(s)["alt"], 20.0)

    def test_the_lift_never_lowers_a_point_near_the_ceiling(self):
        r = runner()
        r.request(SQUARE, search_run.HIGH - 2, "t", transit_offset_m=10.0, terrain=False)
        self.assertEqual(r._goal(r.current)["alt"], search_run.HIGH)


class SeparationGivesWay(unittest.TestCase):
    TEL = {"armed": True, "in_air": True, "mode": "HOLD"}

    def test_a_land_just_pressed_is_not_undone(self):
        self.assertIn("land", separation.refusal(self.TEL, False, ("land", 100.0), now=102.0))
        self.assertIn("fly home", separation.refusal(self.TEL, False, ("home", 100.0), now=102.0))

    def test_after_the_grace_or_after_a_hold_it_may_hold(self):
        self.assertIsNone(separation.refusal(self.TEL, False, ("land", 100.0), now=110.0))
        self.assertIsNone(separation.refusal(self.TEL, False, ("hold", 100.0), now=101.0))
        self.assertIsNone(separation.refusal(self.TEL, False))


class LookLimits(unittest.TestCase):
    def setUp(self):
        self.r = look_again.Runner(fly=lambda goal, expected: None, check=lambda goal: None, turn=lambda: 0)
        self.tel = {"lat": C.latlon(0, 0)[0], "lon": C.latlon(0, 0)[1], "height": 20.0, "mode": "HOLD", "battery": 80}

    def test_low_battery_is_refused(self):
        ok, why = self.r.start(*C.latlon(50, 0), tel=self.tel | {"battery": 12})
        self.assertFalse(ok)
        self.assertIn("battery", why)

    def test_too_far_is_refused(self):
        ok, why = self.r.start(*C.latlon(3000, 0), tel=self.tel)
        self.assertFalse(ok)
        self.assertIn("km", why)


class ApproveWaitsForALook(unittest.TestCase):
    def test_approve_is_refused_while_a_look_flies(self):
        looking = [True]
        r = runner(looking=lambda: looking[0])
        ok, s = r.request(SQUARE, 20, "t", terrain=False)
        ok, why = r.approve("t", s["id"])
        self.assertFalse(ok)
        self.assertIn("look", why)
        self.assertEqual(r.current["state"], search_run.PENDING)


class ReliefSkipsTheHop(unittest.TestCase):
    def test_stopped_on_the_way_the_relief_starts_at_the_area(self):
        r = runner(ground=lambda lat, lon: 10.0)
        r.base, r.here = 10.0, C.latlon(0, 0)
        r.request(SQUARE, 20, "t")
        s = r.current
        r._route(s, r.here)
        s["index"] = 1 if s["hop_end"] > 1 else 0
        left = r._left(s)
        self.assertLess(search_run.metres(left[0], s["plan"]["waypoints"][0]), search_run.ARRIVED)


class CandidatesStayInTheCockpit(unittest.TestCase):
    def test_exports_and_share_pages_leave_out_candidates(self):
        import export
        listing = {"finds": [{"n": 1, "lat": 1.0, "lon": 2.0, "state": "candidate"},
                             {"n": 2, "lat": 1.0, "lon": 2.0, "state": "possible"},
                             {"n": 3, "lat": 1.0, "lon": 2.0, "state": "false"}]}
        self.assertEqual([f["n"] for f in export.live_finds(listing)], [2, 3])


if __name__ == "__main__":
    unittest.main()
