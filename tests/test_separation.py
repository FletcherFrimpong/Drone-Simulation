"""Checks for keeping the drones apart: separation.py's closest-approach maths and its decisions (who holds, a pilot
never held, drones on the ground ignored, one hold per conflict), steer.py's own last word on such a hold, and the
SEARCH ALL transit heights (search_run.py's first waypoint, fleet_tasking.py's offsets). No simulator or network.

    .venv/bin/python -m unittest discover tests
"""
import asyncio
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import fleet  # noqa: E402
import fleet_tasking  # noqa: E402
import geo  # noqa: E402
import search_run as sr  # noqa: E402
import separation as sep  # noqa: E402
import tak_tasking as tt  # noqa: E402
from tests.test_drones import AIR as FLEET_AIR, NOW as TASK_NOW, PHONE, search_shape  # noqa: E402
from tests.test_search import SQUARE, Drone, FakeCoverage, fake_plan  # noqa: E402

CENTRE = geo.Flat(35.68, 139.76)
NOW = 1798300000.0


def tel(east, north, up, ve=0.0, vn=0.0, climb=0.0, **change):
    """A drone's /status "tel" at (east, north) m from CENTRE, `up` m above sea level, moving at (ve, vn, climb)."""
    lat, lon = CENTRE.latlon(east, north)
    return {"lat": lat, "lon": lon, "amsl": up, "height": up - 10, "ve": ve, "vn": vn, "climb": climb,
            "armed": True, "in_air": True, "mode": "HOLD", "steering": False, **change}


def status(t, steering=False):
    return {"tel": t, "steering": steering}


class Maths(unittest.TestCase):
    def test_closest_approach_head_on(self):
        t, across, updown, dist = sep.closest_approach((20, 0, 0), (-10, 0, 0))     # b 20 m east, coming at 10 m/s
        self.assertAlmostEqual(t, 2.0)
        self.assertAlmostEqual(across, 0.0)
        self.assertAlmostEqual(dist, 0.0)

    def test_closest_approach_passing_by_and_in_height(self):
        t, across, updown, dist = sep.closest_approach((-10, 6, 3), (5, 0, 0))
        self.assertAlmostEqual(t, 2.0)
        self.assertAlmostEqual(across, 6.0)
        self.assertAlmostEqual(updown, 3.0)
        self.assertAlmostEqual(dist, 45 ** 0.5)

    def test_closest_approach_is_kept_within_the_horizon(self):
        self.assertEqual(sep.closest_approach((100, 0, 0), (-10, 0, 0))[0], 5.0)      # nearest at 10 s: 5 s is as far as it looks
        self.assertEqual(sep.closest_approach((10, 0, 0), (5, 0, 0))[0], 0.0)         # parting: nearest now
        self.assertEqual(sep.closest_approach((10, 0, 0), (0, 0, 0))[:2], (0.0, 10.0))  # both still

    def test_first_conflict_is_a_flat_cylinder(self):
        self.assertAlmostEqual(sep.first_conflict((20, 0, 0), (-4, 0, 0)), 3.0)       # within 8 m after 3 s
        self.assertIsNone(sep.first_conflict((30, 0, 0), (-4, 0, 0)))                 # 22 m to go: not in 5 s
        self.assertIsNone(sep.first_conflict((20, 0, 5), (-10, 0, 0)))                # right over: 5 m higher
        self.assertIsNone(sep.first_conflict((20, 9, 0), (-10, 0, 0)))                # passing 9 m to one side
        self.assertEqual(sep.first_conflict((3, 0, 1), (0, 0, 0)), 0.0)               # too close now
        # climbing past: across already close, in height only from 1 s (6 m - 2 m/s * 1 s = 4 m)
        self.assertAlmostEqual(sep.first_conflict((5, 0, 6), (0, 0, -2)), 1.0)

    def test_the_live_test_two_drones_climbing_together(self):
        # parked 5 m apart, both climbing at 2 m/s, b drifting 1 m/s towards a: they came within 3.5 m in the live test
        a, b = tel(0, 0, 30, climb=2), tel(5, 0, 31, ve=-1, climb=2)
        [c] = sep.Monitor().check({0: status(a), 1: status(b)}, NOW)
        self.assertEqual((c.a, c.b, c.hold), (0, 1, 1))


class Decisions(unittest.TestCase):
    def setUp(self):
        self.m = sep.Monitor()

    def head_on(self, **b):
        """Drone 0 flying east at 4 m/s, drone 1 20 m east of it flying west: 8 m apart in about 1.5 s."""
        return {0: status(tel(0, 0, 40, ve=4)), 1: status(tel(20, 0, 40, ve=-4, **b), b.get("steering", False))}

    def test_the_higher_number_holds(self):
        [c] = self.m.check(self.head_on(), NOW)
        self.assertEqual((c.hold, c.why), (1, "it gives way"))
        self.assertAlmostEqual(c.t, 2.5)
        self.assertIn("X500-2 told to hold", c.message((True, "{}")))

    def test_a_pilot_is_never_held_the_other_one_is(self):
        [c] = self.m.check(self.head_on(steering=True), NOW)
        self.assertEqual(c.hold, 0)
        self.assertIn("a pilot is steering", c.why)
        both = {0: status(tel(0, 0, 40, ve=4), True), 1: status(tel(20, 0, 40, ve=-4), True)}
        [c] = sep.Monitor().check(both, NOW)
        self.assertIsNone(c.hold)
        self.assertIn("Neither was held", c.message())

    def test_a_landing_or_returning_drone_is_not_held(self):
        for mode in ("LAND", "RETURN"):
            [c] = sep.Monitor().check(self.head_on(mode=mode), NOW)
            self.assertEqual(c.hold, 0, mode)

    def test_a_drone_already_still_is_not_the_one_held(self):
        s = {0: status(tel(0, 0, 40, ve=6)), 1: status(tel(20, 0, 40))}       # drone 0 flies into a hovering drone 1
        [c] = self.m.check(s, NOW)
        self.assertEqual(c.hold, 0)

    def test_drones_on_the_ground_are_ignored(self):
        for change in ({"in_air": False}, {"armed": False}):
            s = self.head_on(**change)
            self.assertEqual(sep.Monitor().check(s, NOW), [], change)
        self.assertEqual(self.m.check({0: status(tel(0, 0, 40, ve=4)), 1: None}, NOW), [])   # a cockpit not answering
        self.assertEqual(self.m.check({0: status(tel(0, 0, 40, ve=4)), 1: status(None)}, NOW), [])

    def test_side_by_side_and_steady_is_not_a_conflict(self):
        # just after a take-off: 5 m apart, both climbing alike. Not getting nearer: nothing to do
        s = {0: status(tel(0, 0, 15, climb=2)), 1: status(tel(5, 0, 15, climb=2))}
        self.assertEqual(self.m.check(s, NOW), [])

    def test_well_apart_or_one_above_the_other(self):
        self.assertEqual(self.m.check({0: status(tel(0, 0, 40)), 1: status(tel(100, 0, 40, ve=-5))}, NOW), [])
        self.assertEqual(self.m.check({0: status(tel(0, 0, 40)), 1: status(tel(10, 0, 50, ve=-5))}, NOW), [])

    def test_one_hold_per_conflict_until_they_part(self):
        self.assertEqual(len(self.m.check(self.head_on(), NOW)), 1)
        self.assertEqual(self.m.check(self.head_on(), NOW + 0.25), [])                  # the same conflict: once
        near = {0: status(tel(0, 0, 40, ve=4)), 1: status(tel(12, 0, 40, ve=-4))}
        self.assertEqual(self.m.check(near, NOW + 1), [])                                 # still under 15 m
        apart = {0: status(tel(0, 0, 40)), 1: status(tel(16, 0, 40))}
        self.assertEqual(self.m.check(apart, NOW + 5), [])                                # parted: watched again
        self.assertEqual(len(self.m.check(self.head_on(), NOW + 6)), 1)

    def test_landing_also_rearms_but_a_silent_cockpit_does_not(self):
        self.m.check(self.head_on(), NOW)
        self.m.check({0: status(tel(0, 0, 40)), 1: None}, NOW + 1)
        self.assertEqual(self.m.check(self.head_on(), NOW + 2), [])
        self.m.check({0: status(tel(0, 0, 40)), 1: status(tel(5, 0, 10, in_air=False))}, NOW + 3)
        self.assertEqual(len(self.m.check(self.head_on(), NOW + 4)), 1)

    def test_three_drones_each_pair_on_its_own(self):
        s = {0: status(tel(0, 0, 40, ve=4)), 1: status(tel(20, 0, 40, ve=-4)), 2: status(tel(0, 300, 40))}
        self.assertEqual([(c.a, c.b) for c in self.m.check(s, NOW)], [(0, 1)])


class Acting(unittest.TestCase):
    def test_act_holds_warns_and_records(self):
        conflict = sep.Conflict(0, 1, 2.0, 3.0, 0.5, 1, "it gives way")
        sent, said = [], []
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "separation.log"
            asyncio.run(sep.act(conflict, lambda x: asyncio.sleep(0, said.append(x)), lambda text: f"<chat>{text}</chat>",
                                lambda n, path, body: sent.append((n, path, body)) or (True, "{}"), log))
            line = json.loads(log.read_text())
        self.assertEqual(sent, [(1, "/cmd", {"name": "hold", "by": "separation"})])
        self.assertIn("X500-2 told to hold", said[0])
        self.assertEqual((line["hold"], line["a"], line["b"]), (1, 0, 1))

    def test_nobody_held_sends_no_command(self):
        conflict = sep.Conflict(0, 1, 2.0, 3.0, 0.5, None, "both steered")
        sent, said = [], []
        with tempfile.TemporaryDirectory() as d:
            asyncio.run(sep.act(conflict, lambda x: asyncio.sleep(0, said.append(x)), str,
                                lambda *a: sent.append(a) or (True, ""), Path(d) / "s.log"))
        self.assertEqual(sent, [])
        self.assertIn("Neither was held", said[0])

    def test_a_refused_hold_is_said(self):
        c = sep.Conflict(0, 1, 2.0, 3.0, 0.5, 1, "it gives way")
        self.assertIn("did not take it", c.message((False, "409")))


class Now:
    """threading.Thread, but start() runs the target there and then."""

    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


class Cockpit(unittest.TestCase):
    """steer.py's own check on a hold sent by the separation monitor."""

    def setUp(self):
        import steer
        self.steer = steer
        self.commands = []
        for patch in (mock.patch.object(steer, "command", self.commands.append),
                      mock.patch.dict(steer.state, {"steering": False, "forced": False, "tel": tel(0, 0, 40)}),
                      mock.patch.dict(steer.turn, {"taking": False}),
                      # the command's thread run at once, so the test sees it
                      mock.patch.object(steer, "threading", types.SimpleNamespace(Thread=Now))):
            patch.start()
            self.addCleanup(patch.stop)

    def post(self, body):
        h = self.steer.Handler.__new__(self.steer.Handler)
        data = json.dumps(body).encode()
        h.headers = {"Host": "127.0.0.1:8091", "Content-Length": str(len(data))}
        h.path, h.rfile, h.wfile, h.code = "/cmd", io.BytesIO(data), io.BytesIO(), 200
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = h.end_headers = lambda *a: None
        h.do_POST()
        return h.code

    def test_an_airborne_unsteered_drone_holds(self):
        self.assertEqual(self.post({"name": "hold", "by": "separation"}), 200)
        self.assertEqual(self.commands, ["hold"])

    def test_never_over_a_pilot_or_on_the_ground(self):
        self.steer.state["steering"] = True
        self.assertEqual(self.post({"name": "hold", "by": "separation"}), 409)
        self.steer.state.update(steering=False, tel=tel(0, 0, 10, in_air=False))
        self.assertEqual(self.post({"name": "hold", "by": "separation"}), 409)
        self.steer.state["tel"] = tel(0, 0, 30, mode="LAND")
        self.assertEqual(self.post({"name": "hold", "by": "separation"}), 409)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.post({"name": "hold"}), 200)          # the pilot's own Hold is not this check's business
        self.assertEqual(self.commands, ["hold"])


class Transit(unittest.TestCase):
    """SEARCH ALL: drone n flies to its first waypoint n * 5 m higher, then searches at the search height."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.drone, self.t = Drone(), [NOW]
        self.run = sr.Runner(self.drone.fly, self.drone.check, lambda: self.drone.n, self.drone.hold,
                             log=Path(self.dir.name) / "s.log", plan=fake_plan, coverage=FakeCoverage,
                             clock=lambda: self.t[0])

    def fly_all(self, offset):
        ok, s = self.run.request(SQUARE, 40.0, "kwaw", transit_offset_m=offset)
        self.assertTrue(ok, s)
        self.assertTrue(self.run.approve("cockpit", s["id"])[0])
        for _ in range(20):
            self.t[0] += 0.5
            self.run.step(self.drone.tel)
            if self.run.current["state"] != "FLYING":
                break
            self.drone.arrive()
            self.drone.tel["height"] = self.drone.goals[-1]["alt"]
        self.assertEqual(self.run.current["state"], "DONE")
        return [g["alt"] for g in self.drone.goals]

    def test_only_the_first_goal_is_higher(self):
        self.assertEqual(self.fly_all(10.0), [50.0] + [40.0] * 5)

    def test_no_offset_flies_as_before(self):
        self.assertEqual(self.fly_all(0.0), [40.0] * 6)

    def test_kept_to_the_highest_goto(self):
        ok, s = self.run.request(SQUARE, 110.0, "kwaw", transit_offset_m=30.0)
        self.assertEqual(self.run._goal(self.run.current)["alt"], sr.HIGH)

    def test_approve_checks_the_first_waypoint_at_its_transit_height(self):
        checked = []
        self.run.check = lambda goal: checked.append(goal["alt"])
        ok, s = self.run.request(SQUARE, 40.0, "kwaw", transit_offset_m=5.0)
        self.run.approve("cockpit", s["id"])
        self.assertEqual(checked, [45.0])

    def test_the_request_carries_it_and_bad_values_are_refused(self):
        body = {"polygon": [list(c) for c in SQUARE], "height": 40, "by": "kwaw"}
        self.assertEqual(sr.read_request(body)["transit_offset_m"], 0.0)
        self.assertEqual(sr.read_request({**body, "transit_offset_m": 5})["transit_offset_m"], 5.0)
        for bad in (-1, 31, float("nan"), "x"):
            with self.assertRaises(ValueError):
                sr.read_request({**body, "transit_offset_m": bad})

    def test_search_all_gives_each_drone_its_offset_and_execute_sends_it(self):
        t = fleet_tasking.FleetTasker({"kwaw"}, geo.Flat(57.1553, -2.078), fleet=[fleet.drone(0), fleet.drone(1)])
        tels = {0: FLEET_AIR, 1: {**FLEET_AIR, "lat": FLEET_AIR["lat"] + 0.0005}}
        got = t.handle(search_shape("SEARCH ALL 25"), "kwaw", tels, {}, TASK_NOW, {PHONE: (57.156, -2.0785)})
        self.assertEqual([(n, out.task.transit_offset_m) for n, out in got], [(0, 0.0), (1, 5.0)])
        sent = {}

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout=3):
            sent.update(json.loads(req.data))
            return Answer(b'{"ok": true}')
        self.assertTrue(tt.execute(got[1][1].task, opener=opener)[0])
        self.assertEqual(sent["transit_offset_m"], 5.0)


if __name__ == "__main__":
    unittest.main()
