"""Checks for the probability of detection (pod.py), how a search records it (search_run.py) and the cleared sectors
it leaves on the phones (tak_search.py). No simulator, phone or network needed.

    .venv/bin/python -m unittest tests.test_pod
"""
import json
import math
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))
import pod  # noqa: E402
import search_plan  # noqa: E402
import search_run as sr  # noqa: E402
import tak_search  # noqa: E402
import tak_tasking as tt  # noqa: E402
from test_search import AIR, CENTRE, NOW, SQUARE, FakeCoverage, fake_plan  # noqa: E402


class Maths(unittest.TestCase):
    def test_known_values(self):
        h = 20.0
        w = pod.sweep_width(h)
        self.assertAlmostEqual(pod.estimate(h, w, 1.0), 1 - math.exp(-1))            # C = 1: 0.632
        self.assertAlmostEqual(pod.estimate(h, w / 2, 1.0), 1 - math.exp(-2))        # C = 2: 0.865
        self.assertAlmostEqual(pod.estimate(h, w, 0.5), 0.5 * (1 - math.exp(-1)))    # half the area seen
        self.assertAlmostEqual(pod.coverage_factor(h, w / 3), 3.0)
        # low enough that the whole counted width is within 30 m: W is the trapezoid's far width
        self.assertAlmostEqual(pod.sweep_width(10.0), 2 * search_plan.FAR_HALF * 10.0)
        # at the edge of range the nearest point straight ahead is exactly 30 m away
        edge = 30.0 / math.sqrt(1 + search_plan.NEAR_AHEAD ** 2)
        self.assertGreater(pod.sweep_width(edge * 0.999), 0)
        self.assertEqual(pod.sweep_width(edge * 1.001), 0.0)

    def test_our_plans(self):
        # with the planner's own spacing (20% overlap): good low down, nothing above the camera's detection range
        good = pod.estimate(20.0, search_plan.spacing_for(20.0), 1.0)
        self.assertTrue(0.7 < good < 0.85, good)
        self.assertEqual(pod.estimate(40.0, search_plan.spacing_for(40.0), 1.0), 0.0)
        self.assertAlmostEqual(pod.overlap(20.0, search_plan.spacing_for(20.0)), 0.2)
        self.assertLess(pod.overlap(20.0, 40.0), 0)                                  # gaps between the strips

    def test_limits(self):
        self.assertEqual(pod.estimate(20.0, 15.0, 0.0), 0.0)
        self.assertEqual(pod.estimate(120.0, 15.0, 1.0), 0.0)                        # far too high
        self.assertEqual(pod.sweep_width(0.0), 0.0)
        self.assertEqual(pod.sweep_width(20.0, detect_range_m=0), 0.0)
        self.assertTrue(0.97 < pod.estimate(10.0, 5.0, 1.0) < 1.0)                   # closest lines: never certain
        self.assertGreater(pod.estimate(10.0, 0.01, 1.0), 0.999)
        self.assertEqual(pod.estimate(20.0, 15.0, 2.0), pod.estimate(20.0, 15.0, 1.0))   # clamped
        self.assertEqual(pod.estimate(20.0, 15.0, -1.0), 0.0)
        for bad in ((20.0, 0.0, 1.0), (20.0, -5.0, 1.0), (float("nan"), 15.0, 1.0), (20.0, 15.0, None), ("20", 15.0, 1.0)):
            with self.assertRaises(ValueError, msg=bad):
                pod.estimate(*bad)
        with self.assertRaises(ValueError):
            pod.overlap(0.0, 15.0)

    def test_monotonic(self):
        heights = [h / 2 for h in range(10, 80)]                                     # 5 m to 39.5 m
        pods = [pod.estimate(h, 15.0, 1.0) for h in heights]
        widths = [pod.sweep_width(h) for h in heights]
        peak = widths.index(max(widths))
        self.assertTrue(all(a <= b + 1e-12 for a, b in zip(widths[:peak], widths[1:peak + 1])))   # grows with height
        self.assertTrue(all(a >= b - 1e-12 for a, b in zip(widths[peak:], widths[peak + 1:])))    # until range bites
        self.assertEqual(widths[-1], 0.0)
        self.assertEqual(pods.index(max(pods)), peak)
        spacing = [pod.estimate(20.0, s, 1.0) for s in range(5, 100, 5)]            # wider lines: lower POD
        self.assertTrue(all(a > b for a, b in zip(spacing, spacing[1:])))
        seen = [pod.estimate(20.0, 20.0, f / 10) for f in range(11)]                # more seen: higher POD
        self.assertTrue(all(a < b for a, b in zip(seen, seen[1:])))
        ranges = [pod.sweep_width(20.0, r) for r in range(20, 60, 2)]                # better camera: wider sweep
        self.assertTrue(all(a <= b for a, b in zip(ranges, ranges[1:])))

    def test_cumulative_and_grade(self):
        self.assertAlmostEqual(pod.cumulative(0.5, 0.5), 0.75)
        self.assertAlmostEqual(pod.cumulative(0.78, 0.6), 1 - 0.22 * 0.4)
        self.assertEqual(pod.cumulative(), 0.0)
        self.assertAlmostEqual(pod.cumulative(0.3), 0.3)
        self.assertEqual(pod.cumulative(1.0, 0.2), 1.0)
        self.assertGreaterEqual(pod.cumulative(0.4, 0.4), 0.4)
        self.assertEqual([pod.grade(p) for p in (0.95, 0.8, 0.79, 0.5, 0.49, 0.0)],
                         ["good", "good", "fair", "fair", "poor", "poor"])


class Recorded(unittest.TestCase):
    """search_run keeps the POD with a search that flew, in its record, its log line and GET /search."""

    def setUp(self):
        self.log = Path(tempfile.mkdtemp()) / "searches.log"
        self.t, self.turn = [NOW], [0]

        def fly(goal, expected):
            self.turn[0] += 1
        self.run = sr.Runner(fly, lambda goal: None, lambda: self.turn[0], drone=0, log=self.log,
                             plan=fake_plan, coverage=FakeCoverage, clock=lambda: self.t[0])

    def fly(self, n):
        for _ in range(n):
            self.t[0] += 1
            self.run.step(dict(AIR, height=20.0))

    def test_pod_while_flying_and_when_stopped(self):
        ok, rec = self.run.request(SQUARE, 20.0, "kwaw")
        self.assertTrue(ok)
        self.assertIsNone(rec["pod"])
        self.assertAlmostEqual(rec["pod_expected"], pod.estimate(20.0, 20.0, 1.0), places=3)
        self.assertAlmostEqual(rec["overlap"], round(pod.overlap(20.0, 20.0), 2))
        self.run.approve()
        self.fly(5)
        live = self.run.status()["search"]
        self.assertEqual(live["state"], "FLYING")
        self.assertAlmostEqual(live["pod"], pod.estimate(20.0, 20.0, live["progress"]["covered"]), places=3)
        self.run.stop()
        s = self.run.status()
        self.assertEqual(s["search"]["state"], "STOPPED")
        self.assertAlmostEqual(s["search"]["pod"], live["pod"] + 0.0, delta=0.1)
        self.assertEqual(s["history"][0]["pod"], s["search"]["pod"])
        last = json.loads(self.log.read_text().splitlines()[-1])
        self.assertEqual(last["event"], "stopped")
        self.assertEqual((last["pod"], last["spacing_m"], last["overlap"]), (s["search"]["pod"], 20.0, s["search"]["overlap"]))

    def test_no_pod_when_it_never_flew(self):
        self.run.request(SQUARE, 20.0, "kwaw")
        self.run.refuse()
        self.assertIsNone(self.run.status()["search"]["pod"])
        self.run.request(SQUARE, 20.0, "kwaw")
        self.run.approve()
        self.run.stop()                                                             # approved, never flew
        self.assertIsNone(self.run.status()["search"]["pod"])
        self.assertNotIn("pod", json.loads(self.log.read_text().splitlines()[-1]))


class Cleared(unittest.TestCase):
    """The cleared sector a finished search leaves on the phones."""

    def status(self, state="DONE", sid="s1", p=0.78, polygon=SQUARE, ended=NOW):
        s = {"id": sid, "name": "SEARCH 20", "state": state, "reason": "stopped by cockpit", "by": "kwaw",
             "reply_to": "PHONE-1", "callsign": "Kwaw", "approved_by": "cockpit", "height": 20.0, "polygon": polygon,
             "plan": {"waypoints": fake_plan(SQUARE, 20)["waypoints"], "lines": [], "spacing_m": 14.0},
             "progress": {"index": 6, "waypoints": 6, "pass": 3, "passes": 3, "covered": 0.97, "minutes_left": 0.0},
             "times": {"started": ended - 100, "ended": ended}, "pod": p, "overlap": 0.2}
        return {"search": s, "covered": [], "cells": []}

    def feed(self, shapes=None, uid=tt.DRONE_UID):
        return tak_search.Feed(self.shapes if shapes is None else shapes, uid, cleared=self.cleared)

    def setUp(self):
        self.shapes, self.cleared = {}, {}

    def sector(self, events):
        found = [ET.fromstring(e) for e in events if ".search.cleared." in e and "t-x-d-d" not in e]
        self.assertEqual(len(found), 1)
        return found[0]

    def test_sector_after_a_search(self):
        feed = self.feed()
        feed.said = ("s1", "start")                                                 # it was flying
        out = feed.update(self.status(), AIR, 50.3, NOW)
        chat = ET.fromstring(out[0]).find("detail/remarks").text
        self.assertIn("done: 100% flown, 97% covered, POD 0.78, lines 14 m apart (20% overlap)", chat)
        sector = self.sector(out)
        self.assertEqual(sector.get("type"), "u-d-f")
        self.assertEqual(sector.get("uid"), tt.DRONE_UID + ".search.cleared.s1")
        self.assertEqual(sector.find("detail/contact").get("callsign"), "Cleared 78% POD")
        links = sector.findall("detail/link")
        self.assertEqual(len(links), len(SQUARE) + 1)
        self.assertEqual(links[0].get("point"), links[-1].get("point"))            # closed
        fill = int(sector.find("detail/fillColor").get("value")) & 0xFFFFFFFF
        self.assertEqual((fill >> 16 & 255, fill >> 8 & 255, fill & 255), (255, 176, 46))   # amber
        self.assertEqual(tt.parse_time(sector.get("stale")) - tt.parse_time(sector.get("time")), 12 * 3600)
        self.assertIn(sector.get("uid"), self.shapes)                               # late joiners get it
        self.assertEqual(feed.update(self.status(), AIR, 50.3, NOW + 5), [])        # drawn once, kept
        self.assertIn(sector.get("uid"), self.shapes)
        # twelve hours on, it comes off
        gone = feed.update(self.status(), AIR, 50.3, NOW + 12 * 3600 + 1)
        self.assertEqual([ET.fromstring(e).get("type") for e in gone], ["t-x-d-d"])
        self.assertEqual(self.shapes, {})

    def test_colours(self):
        for p, rgb in ((0.85, (60, 200, 90)), (0.6, (255, 176, 46)), (0.2, (255, 90, 77))):
            xml = tak_search.cleared_area(SQUARE, p, 50.0, NOW, "x")
            stroke = int(ET.fromstring(xml).find("detail/strokeColor").get("value")) & 0xFFFFFFFF
            self.assertEqual((stroke >> 16 & 255, stroke >> 8 & 255, stroke & 255), rgb, p)

    def test_none_for_a_search_that_never_flew_or_ended_long_ago(self):
        self.assertEqual([e for e in self.feed().update(self.status("REFUSED"), AIR, 50.3, NOW) if "cleared" in e], [])
        self.assertEqual([e for e in self.feed().update(self.status(p=None, sid="s2"), AIR, 50.3, NOW) if "cleared" in e], [])
        old = self.status(sid="s3", ended=NOW - 13 * 3600)
        self.assertEqual(self.feed().update(old, AIR, 50.3, NOW), [])
        self.assertEqual(self.shapes, {})

    def test_the_same_area_again_adds_up_and_replaces(self):
        self.feed().update(self.status(sid="s1", p=0.6), AIR, 50.3, NOW)
        out = self.feed(uid="drone-1").update(self.status(sid="s2", p=0.5), AIR, 50.3, NOW + 60)   # another drone
        kinds = [(ET.fromstring(e).get("type"), ET.fromstring(e).get("uid")) for e in out]
        self.assertIn(("t-x-d-d", tt.DRONE_UID + ".search.cleared.s1.delete." + str(int(NOW + 60))), kinds)
        sector = self.sector(out)
        self.assertEqual(sector.find("detail/contact").get("callsign"), "Cleared 80% POD")   # 1 - 0.4 x 0.5
        self.assertEqual(list(self.shapes), ["drone-1.search.cleared.s2"])

    def test_a_different_area_is_left_alone(self):
        self.feed().update(self.status(sid="s1"), AIR, 50.3, NOW)
        far = [CENTRE.latlon(e + 500, n) for e, n in ((0, 0), (100, 0), (100, 60), (0, 60))]
        most = [CENTRE.latlon(e, n) for e, n in ((40, 0), (140, 0), (140, 60), (40, 60))]   # 60% over the first
        self.feed().update(self.status(sid="s2", polygon=far), AIR, 50.3, NOW + 1)
        self.assertEqual(len(self.shapes), 2)
        out = self.feed().update(self.status(sid="s3", p=0.9, polygon=most), AIR, 50.3, NOW + 2)
        self.assertEqual(self.sector(out).find("detail/contact").get("callsign"), "Cleared 90% POD")   # not added up
        self.assertEqual(sorted(u.rsplit(".", 1)[1] for u in self.shapes), ["s2", "s3"])   # s1 mostly covered: replaced

    def test_place_change_forgets(self):
        self.feed().update(self.status(sid="s1"), AIR, 50.3, NOW)
        self.shapes.clear()                                                         # picture.py's place change
        self.feed().update({"search": None}, AIR, 50.3, NOW + 1)
        self.assertEqual(self.cleared, {})

    def test_share(self):
        self.assertAlmostEqual(tak_search.share(SQUARE, SQUARE), 1.0)
        half = [CENTRE.latlon(e, n) for e, n in ((50, 0), (150, 0), (150, 60), (50, 60))]
        self.assertAlmostEqual(tak_search.share(SQUARE, half), 0.5, delta=0.1)


if __name__ == "__main__":
    unittest.main()
