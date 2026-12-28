"""Checks for "look again" (look_again.py): the circle round a possible find, the nose pointing in, the refusals,
giving way to any other command or the autopilot, finishing after N laps, and steer.py's /look endpoints.
No simulator or network needed.

    .venv/bin/python -m unittest discover tests
"""
import io
import json
import math
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import geo  # noqa: E402
import look_again as la  # noqa: E402
import search_run as sr  # noqa: E402

NOW = 1798300000.0
SPOT = (57.1553, -2.078)
FLAT = geo.Flat(*SPOT)
HERE = FLAT.latlon(0, 200)          # the drone: 200 m north of the spot
AIR = {"lat": HERE[0], "lon": HERE[1], "height": 30.0, "armed": True, "in_air": True, "mode": "HOLD", "amsl": 37.6,
       "heading": 180.0}


def angle_gap(a, b):
    return abs((a - b + 180) % 360 - 180)


class Drone:
    """A stand-in for steer.py: records gotos, can refuse them, counts commands, and can be told to arrive."""

    def __init__(self):
        self.goals, self.refuse, self.n, self.holds, self.cleared = [], None, 0, 0, []
        self.too_low = 0.0          # clear() refuses routes below this height
        self.tel = dict(AIR)

    def fly(self, goal, expected):
        if expected != self.n:
            return la.TOOK_OVER
        if self.refuse:
            return self.refuse
        self.goals.append(goal)
        self.n += 1
        return None

    def check(self, goal):
        return self.refuse

    def clear(self, points, alt):
        self.cleared.append((points, alt))
        return "leg 1 passes too close to the ground (3 m clear): search higher" if alt < self.too_low else None

    def hold(self):
        self.holds += 1

    def arrive(self):
        g = self.goals[-1]
        self.tel.update(lat=g["lat"], lon=g["lon"], height=g["alt"])


class Geometry(unittest.TestCase):
    def test_circle_points_lie_on_the_circle_evenly(self):
        pts = la.circle(SPOT, 20.0, start=0.0, points=12)
        self.assertEqual(len(pts), 12)
        for k, (lat, lon, _) in enumerate(pts):
            e, n = FLAT.metres(lat, lon)
            self.assertAlmostEqual(math.hypot(e, n), 20.0, delta=0.01)
            self.assertAlmostEqual(math.degrees(math.atan2(e, n)) % 360, 30.0 * k, delta=0.01)   # clockwise from north

    def test_the_nose_points_at_the_centre(self):
        for lat, lon, yaw in la.circle(SPOT, 15.0, start=17.0):
            self.assertLess(angle_gap(yaw, la.bearing((lat, lon), SPOT)), 0.01)
        north = la.circle(SPOT, 15.0, start=0.0)[0]
        self.assertAlmostEqual(north[2], 180.0)                  # north of the spot it faces south
        east = la.circle(SPOT, 15.0, start=90.0)[0]
        self.assertAlmostEqual(east[2], 270.0)                   # east of it, west

    def test_bearing(self):
        self.assertAlmostEqual(la.bearing(SPOT, FLAT.latlon(10, 0)), 90.0, places=3)
        self.assertAlmostEqual(la.bearing(SPOT, FLAT.latlon(0, -10)), 180.0, places=3)

    def test_route_starts_nearest_the_drone_and_flies_whole_laps(self):
        here = FLAT.latlon(100, 0)                               # due east of the spot
        r = la.route(SPOT, 15.0, 2, here)
        self.assertEqual(len(r), 1 + 2 * la.POINTS_PER_LAP)
        self.assertAlmostEqual(la.bearing(SPOT, r[0][:2]), 90.0, places=2)
        self.assertEqual(r[-1], r[0])                            # two full laps end where they began
        self.assertEqual(r[la.POINTS_PER_LAP], r[0])
        self.assertEqual(la.route(SPOT, 15.0, 1, None)[0], la.circle(SPOT, 15.0)[0])   # unknown position: north


class Reading(unittest.TestCase):
    def test_defaults_and_ranges(self):
        self.assertEqual(la.read({"lat": 1, "lon": 2}), (1.0, 2.0, "?", 15.0, 2))
        self.assertEqual(la.read({"lat": 1, "lon": 2, "by": "kwaw", "radius": 30, "laps": 3.0}), (1.0, 2.0, "kwaw", 30.0, 3))
        self.assertIn("radius", la.read({"lat": 1, "lon": 2, "radius": 5}))
        self.assertIn("radius", la.read({"lat": 1, "lon": 2, "radius": 61}))
        self.assertIn("laps", la.read({"lat": 1, "lon": 2, "laps": 6}))
        self.assertIn("laps", la.read({"lat": 1, "lon": 2, "laps": 0}))
        for bad in ({"lon": 2}, {"lat": "x", "lon": 2}, {"lat": 91, "lon": 2}, {"lat": float("nan"), "lon": 2},
                    {"lat": 1, "lon": 2, "laps": 1.5}, {"lat": 1, "lon": 2, "laps": True}, {"lat": 1, "lon": 2, "laps": "2"}):
            with self.assertRaises((ValueError, TypeError, KeyError)):
                la.read(bad)


class Flying(unittest.TestCase):
    def setUp(self):
        self.drone, self.t, self.searching = Drone(), [NOW], [False]
        self.run = la.Runner(self.drone.fly, self.drone.check, lambda: self.drone.n, clear=self.drone.clear,
                             hold=self.drone.hold, searching=lambda: self.searching[0], clock=lambda: self.t[0])

    def start(self, **kw):
        return self.run.start(*SPOT, "kwaw", tel=self.drone.tel, **kw)

    def step(self, seconds=0.5):
        self.t[0] += seconds
        self.run.step(self.drone.tel)

    def test_nothing_yet(self):
        self.assertEqual(self.run.status(), {"drone": 0, "state": "none"})

    def test_flies_to_the_circle_then_n_laps_then_done(self):
        ok, said = self.start(radius=15.0, laps=2)
        self.assertTrue(ok, said)
        self.assertIn("30 m", said)                              # at the drone's own height
        first = self.drone.goals[0]
        self.assertAlmostEqual(la.bearing(SPOT, (first["lat"], first["lon"])), 0.0, delta=0.01)   # nearest point: north
        self.assertEqual(first["alt"], 30.0)
        self.assertAlmostEqual(first["yaw"], 180.0)
        st = self.run.status()
        self.assertEqual((st["state"], st["lap"], st["centre"]), ("flying", 0, list(SPOT)))
        laps_seen = set()
        for _ in range(2 * la.POINTS_PER_LAP):
            self.drone.arrive()
            self.step()
            laps_seen.add(self.run.status()["lap"])
            g = self.drone.goals[-1]
            self.assertAlmostEqual(math.hypot(*FLAT.metres(g["lat"], g["lon"])), 15.0, delta=0.01)
            self.assertLess(angle_gap(g["yaw"], la.bearing((g["lat"], g["lon"]), SPOT)), 0.01)
        self.assertEqual(laps_seen, {1, 2})
        self.assertEqual(len(self.drone.goals), 1 + 2 * la.POINTS_PER_LAP)
        self.drone.arrive()
        self.step()
        st = self.run.status()
        self.assertEqual((st["state"], st["lap"]), ("done", 2))
        self.assertEqual(self.drone.holds, 0)
        self.step()
        self.assertEqual(len(self.drone.goals), 1 + 2 * la.POINTS_PER_LAP)   # nothing more is sent

    def test_at_least_15_m_and_climbs_when_the_route_is_too_low(self):
        self.drone.tel["height"] = 8.0
        ok, said = self.start()
        self.assertTrue(ok, said)
        self.assertEqual(self.drone.goals[0]["alt"], 15.0)
        self.drone.too_low = 27.0                                 # the ground near the spot needs 27 m or more
        ok, said = self.start()
        self.assertTrue(ok, said)
        self.assertEqual(self.drone.goals[-1]["alt"], 30.0)
        self.assertEqual(self.drone.cleared[-1][0][0], (self.drone.tel["lat"], self.drone.tel["lon"]))   # from here
        self.drone.too_low = 500.0
        ok, said = self.start()
        self.assertFalse(ok)
        self.assertIn("ground", said)

    def test_refusals(self):
        self.searching[0] = True
        self.assertEqual(self.start(), (False, la.SEARCHING))
        self.searching[0] = False
        self.drone.refuse = "the battery is too low"
        ok, said = self.start()
        self.assertFalse(ok)
        self.assertIn("battery", said)
        self.drone.refuse = None
        for mode in ("RETURN", "LAND", "TAKE OFF"):
            self.drone.tel["mode"] = mode
            ok, said = self.start()
            self.assertFalse(ok)
            self.assertIn(mode.lower(), said)
        self.drone.tel = {}
        self.assertFalse(self.start()[0])
        self.assertEqual(self.drone.goals, [])
        self.assertEqual(self.run.status()["state"], "none")

    def test_another_command_ends_it_and_is_never_overridden(self):
        self.assertTrue(self.start()[0])
        self.drone.n += 1                                         # a Land, Hold, goto or battery fly-home
        self.drone.arrive()
        self.step()
        st = self.run.status()
        self.assertEqual((st["state"], st["reason"]), ("stopped", la.TOOK_OVER))
        self.assertEqual((len(self.drone.goals), self.drone.holds), (1, 0))   # no more gotos, and no Hold over it

    def test_a_command_racing_the_next_point_wins(self):
        self.assertTrue(self.start()[0])
        self.drone.arrive()
        real = self.drone.fly

        def land_first(goal, expected):                           # a Land lands inside the send, under steer's lock
            self.drone.n += 1
            return real(goal, expected)
        self.run.fly = land_first
        self.step()
        self.assertEqual(self.run.status()["state"], "stopped")
        self.assertEqual((len(self.drone.goals), self.drone.holds), (1, 0))

    def test_the_autopilot_returning_or_landing_ends_it(self):
        for mode in ("RETURN", "LAND"):
            self.assertTrue(self.start()[0])
            self.drone.tel["mode"] = mode
            self.step()
            st = self.run.status()
            self.assertEqual(st["state"], "stopped")
            self.assertIn(mode.lower(), st["reason"])
            self.drone.tel["mode"] = "HOLD"
        self.assertEqual(self.drone.holds, 0)

    def test_the_sticks_end_it_without_a_hold(self):
        self.assertTrue(self.start()[0])
        self.drone.refuse = "a pilot is steering"
        self.step()
        self.assertEqual(self.run.status()["reason"], "the pilot took over")
        self.assertEqual(self.drone.holds, 0)

    def test_low_battery_mid_look_stops_and_holds(self):
        self.assertTrue(self.start()[0])
        self.drone.refuse = "the battery is too low"
        self.step()
        st = self.run.status()
        self.assertEqual((st["state"], st["reason"]), ("stopped", "the battery is too low"))
        self.assertEqual(self.drone.holds, 1)

    def test_a_point_not_reached_stops_and_holds(self):
        self.assertTrue(self.start()[0])
        self.step(la.STUCK + 1)
        self.assertEqual(self.run.status()["state"], "stopped")
        self.assertIn("no nearer", self.run.status()["reason"])
        self.assertEqual(self.drone.holds, 1)

    def test_the_cockpits_stop(self):
        self.assertEqual(self.run.stop(), (False, "no look is flying"))
        self.assertTrue(self.start()[0])
        self.assertEqual(self.run.stop(), (True, "stopped"))
        self.assertEqual((self.run.status()["state"], self.drone.holds), ("stopped", 1))


class Request(unittest.TestCase):
    def opener(self, answer=None, fail=None):
        sent = {}

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def open_(req, timeout):
            sent.update(url=req.full_url, body=json.loads(req.data), timeout=timeout)
            if fail:
                raise fail
            return Reply(json.dumps(answer).encode())
        return open_, sent

    def test_posts_to_the_drones_cockpit(self):
        import drones
        opener, sent = self.opener({"ok": True, "said": "circling"})
        self.assertEqual(la.request(1, 1.5, 2.5, "kwaw", opener=opener), (True, "circling"))
        self.assertEqual(sent["url"], drones.cockpit(1) + "/look")
        self.assertEqual(sent["body"], {"lat": 1.5, "lon": 2.5, "by": "kwaw", "radius": 15, "laps": 2})

    def test_refusals_and_failures(self):
        opener, _ = self.opener({"error": la.SEARCHING})
        self.assertEqual(la.request(0, 1, 2, "kwaw", opener=opener), (False, la.SEARCHING))
        opener, _ = self.opener(fail=OSError("connection refused"))
        ok, said = la.request(0, 1, 2, "kwaw", opener=opener)
        self.assertFalse(ok)
        self.assertIn("connection refused", said)


class Endpoints(unittest.TestCase):
    """steer.py's /look endpoints and look_goto, through its real goto_refusal and command counter."""

    def setUp(self):
        import steer
        self.steer = steer
        here = steer.HERE_MAP.latlon(0, 100)
        self.spot = steer.HERE_MAP.latlon(0, 0)
        tel = {**AIR, "lat": here[0], "lon": here[1]}
        for patcher in (mock.patch.object(steer, "GROUND", None),
                        mock.patch.dict(steer.state, {"tel": tel, "steering": False, "forced": False, "ours": False}),
                        mock.patch.dict(steer.turn, {"n": 5, "taking": False}),
                        mock.patch.object(steer, "LOOK", la.Runner(steer.look_goto, steer.LOOK.check, steer.LOOK.turn,
                                                                   steer.LOOK.clear, searching=steer.LOOK.searching)),
                        mock.patch.object(steer, "SEARCH", mock.Mock(current=None))):
            patcher.start()
            self.addCleanup(patcher.stop)
        steer.state.pop("goto", None)

    def call(self, method, path, body=None):
        h = self.steer.Handler.__new__(self.steer.Handler)
        data = json.dumps(body).encode() if body is not None else b""
        h.headers = {"Host": f"127.0.0.1:{self.steer.PORT}", "Content-Length": str(len(data))}
        h.path, h.rfile, h.wfile, h.code = path, io.BytesIO(data), io.BytesIO(), 200
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = h.end_headers = lambda *a: None
        getattr(h, f"do_{method}")()
        return h.code, (json.loads(h.wfile.getvalue()) if h.code == 200 else None)

    def test_look_sends_a_goto_with_the_nose_in(self):
        self.assertEqual(self.call("GET", "/look"), (200, {"drone": self.steer.ME["n"], "state": "none"}))
        code, answer = self.call("POST", "/look", {"lat": self.spot[0], "lon": self.spot[1], "by": "kwaw"})
        self.assertEqual(code, 200)
        self.assertTrue(answer["ok"], answer)
        lat, lon, amsl, yaw = self.steer.state["goto"]
        self.assertAlmostEqual(yaw, 180.0)                       # the drone is north of the spot: it faces south
        self.assertAlmostEqual(amsl, AIR["amsl"])                 # at its own height
        self.assertEqual(self.steer.turn["n"], 6)                 # one more command
        code, st = self.call("GET", "/look")
        self.assertEqual((st["state"], st["lap"], st["radius"], st["laps"]), ("flying", 0, 15.0, 2))
        self.steer.turn["n"] += 1                                 # a Hold pressed in the cockpit
        self.steer.LOOK.step(self.steer.state["tel"])
        self.assertEqual(self.call("GET", "/look")[1]["reason"], la.TOOK_OVER)

    def test_look_goto_refuses_a_stale_turn(self):
        goal = {"lat": self.spot[0], "lon": self.spot[1], "alt": 30.0, "yaw": 90.0}
        self.assertEqual(self.steer.look_goto(goal, 4), la.TOOK_OVER)
        self.assertNotIn("goto", self.steer.state)
        self.steer.state["steering"] = True
        self.assertEqual(self.steer.look_goto(goal, 5), "a pilot is steering")
        self.assertNotIn("goto", self.steer.state)

    def test_refused_while_a_search_flies(self):
        self.steer.SEARCH.current = {"state": sr.FLYING}
        code, answer = self.call("POST", "/look", {"lat": self.spot[0], "lon": self.spot[1]})
        self.assertEqual((code, answer), (200, {"error": la.SEARCHING}))
        self.assertNotIn("goto", self.steer.state)

    def test_bad_bodies(self):
        self.assertEqual(self.call("POST", "/look", {"lat": "north"})[0], 400)
        code, answer = self.call("POST", "/look", {"lat": self.spot[0], "lon": self.spot[1], "radius": 100})
        self.assertIn("radius", answer["error"])

    def test_stop(self):
        self.assertIn("error", self.call("POST", "/look/stop", {})[1])
        self.call("POST", "/look", {"lat": self.spot[0], "lon": self.spot[1]})
        self.assertEqual(self.call("POST", "/look/stop", {})[1], {"ok": True, "said": "stopped"})


if __name__ == "__main__":
    unittest.main()
