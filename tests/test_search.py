"""Checks for "search this area": a SEARCH shape drawn in iTAK (tak_tasking.py), the search's states and flying
(search_run.py), steer.py's /search endpoints and the phones' pictures (tak_search.py). The planner itself
(search_plan.py) is replaced by a fake here: it has its own tests. No simulator, phone or network needed.

    .venv/bin/python -m unittest discover tests
"""
import io
import json
import math
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import geo  # noqa: E402
import search_run as sr  # noqa: E402
import tak_search  # noqa: E402
import tak_tasking as tt  # noqa: E402

NOW = 1798300000.0
T = tt.stamp(NOW - 2)
PHONE = "23131970-4D02-4092-A30A-8A49EBD04AA0"
CENTRE = geo.Flat(57.1553, -2.078)
AIR = {"lat": 57.1553, "lon": -2.078, "east": 0.0, "north": 0.0, "height": 40.0, "armed": True, "in_air": True,
       "battery": 80, "mode": "HOLD", "amsl": 47.6, "heading": 90.0}
SQUARE = [CENTRE.latlon(e, n) for e, n in ((0, 0), (100, 0), (100, 60), (0, 60))]


def fake_plan(polygon, height_m, overlap=0.2):
    """Three east-west passes over the square, as search_plan.plan would give them (waypoints = line ends in order)."""
    lines = [[CENTRE.latlon(0, n), CENTRE.latlon(100, n)] if i % 2 == 0 else [CENTRE.latlon(100, n), CENTRE.latlon(0, n)]
             for i, n in enumerate((10, 30, 50))]
    return dict(waypoints=[p for line in lines for p in line], lines=lines, spacing_m=20.0, length_m=340.0, est_minutes=1.5)


class FakeCoverage:
    def __init__(self, polygon, cell_m=5):
        self.seen = []

    def see(self, lat, lon, heading_deg, height_m):
        self.seen.append((lat, lon))

    def fraction(self):
        return min(1.0, len(self.seen) / 10)

    def seen_cells(self):
        return [CENTRE.latlon(e, 10) for e in range(0, 50, 5)][:len(self.seen)]


def shape(kind, name, inside, uid="7c1e7d1a-3f7b-4fb8-9d0e-5a0c8b1c2d3e", point=(57.1556, -2.0775), t=T, owner=True):
    """A drawn shape as iTAK / ATAK send it: the corners as <link point>, the name in <contact callsign>."""
    who = (f'<link uid="{PHONE}" production_time="{t}" type="a-f-G-U-C" parent_callsign="Kwaw" relation="p-p"/>'
           if owner else f'<creator uid="{PHONE}" callsign="Kwaw" time="{t}" type="a-f-G-U-C"/>')
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<event version="2.0" uid="{uid}" type="{kind}" time="{t}" start="{t}" stale="{tt.stamp(NOW + 86400)}" how="h-e">'
            f'<point lat="{point[0]}" lon="{point[1]}" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail>{inside}<contact callsign="{name}"/>{who}<archive/>'
            f'<strokeColor value="-1"/><strokeWeight value="4.0"/><fillColor value="-1761607681"/><labels_on value="true"/>'
            f'</detail></event>')


def corners(points, space=""):
    return "".join(f'<link point="{lat},{space}{lon},12.3"/>' for lat, lon in points)


class Shapes(unittest.TestCase):
    def parse(self, xml, sender="kwaw"):
        return tt.parse_task(xml, sender, NOW)

    def test_a_free_shape_named_search_is_a_search_at_20_m(self):
        closed = SQUARE + [SQUARE[0]]                                # iTAK closes a polygon by repeating corner 1
        task = self.parse(shape("u-d-f", "SEARCH", corners(closed, " ") + '<closed value="true"/>'))
        self.assertEqual((task.kind, task.height, task.via, task.reply_to, task.callsign), ("search", 20.0, "shape", PHONE, "Kwaw"))
        self.assertEqual(len(task.polygon), 4)
        self.assertAlmostEqual(task.polygon[1][1], SQUARE[1][1], places=6)

    def test_the_height_comes_from_the_name(self):
        for name, height in (("SEARCH 60", 60.0), ("search 25m", 25.0), ("Search north field 35", 35.0)):
            self.assertEqual(self.parse(shape("u-d-r", name, corners(SQUARE))).height, height, name)

    def test_a_rectangle(self):
        task = self.parse(shape("u-d-r", "SEARCH 50", corners(SQUARE)))
        self.assertEqual((task.kind, len(task.polygon), task.height), ("search", 4, 50.0))

    def test_a_circle_becomes_a_24_sided_shape_of_its_radius(self):
        centre = (57.1556, -2.0775)
        task = self.parse(shape("u-d-c-c", "SEARCH", '<shape><ellipse major="80" minor="80" angle="360"/></shape>', point=centre))
        self.assertEqual((task.kind, len(task.polygon)), ("search", 24))
        flat = geo.Flat(*centre)
        for lat, lon in task.polygon:
            self.assertAlmostEqual(math.hypot(*flat.metres(lat, lon)), 80.0, delta=0.1)

    def test_an_ellipse_follows_its_angle(self):
        task = self.parse(shape("u-d-c-c", "SEARCH", '<shape><ellipse major="100" minor="20" angle="90"/></shape>'))
        flat = geo.Flat(57.1556, -2.0775)
        east, north = flat.metres(*task.polygon[0])                  # the first corner is the end of the major axis
        self.assertAlmostEqual(east, 100.0, delta=0.1)
        self.assertAlmostEqual(north, 0.0, delta=0.1)

    def test_an_unknown_drawing_named_search_is_refused_with_a_reason(self):
        task = self.parse(shape("u-d-c-e", "SEARCH", corners(SQUARE)))
        self.assertEqual(task.kind, "unknown")
        self.assertIn("free shape, a rectangle or a circle", task.problem)
        ok, reason = tt.check(task, AIR, False, {"kwaw"}, CENTRE)
        self.assertFalse(ok)
        self.assertIn("u-d-c-e", reason)
        self.assertEqual(self.parse(shape("u-d-f", "SEARCH", corners(SQUARE[:2]))).kind, "unknown")     # a line

    def test_other_drawings_and_the_drones_own_are_not_tasks(self):
        self.assertIsNone(self.parse(shape("u-d-f", "Car park", corners(SQUARE))))
        self.assertIsNone(self.parse(shape("u-d-f", "Researched", corners(SQUARE))))
        self.assertIsNone(self.parse(shape("u-d-f", "SEARCH plan", corners(SQUARE), uid=tt.DRONE_UID + ".search.plan")))
        self.assertIsNone(self.parse(shape("u-d-f", "SEARCH", corners(SQUARE), t=tt.stamp(NOW - 600))))   # a replay

    def test_atak_creator_names_who_to_answer(self):
        task = self.parse(shape("u-d-f", "SEARCH", corners(SQUARE), owner=False))
        self.assertEqual((task.reply_to, task.callsign), (PHONE, "Kwaw"))

    def test_a_shape_with_hundreds_of_corners_is_thinned(self):
        ring = [CENTRE.latlon(80 * math.sin(a / 50), 80 * math.cos(a / 50)) for a in range(300)]
        self.assertLessEqual(len(self.parse(shape("u-d-f", "SEARCH", corners(ring))).polygon), sr.MAX_CORNERS)


class Permission(unittest.TestCase):
    def search(self, sender="kwaw", polygon=SQUARE, height=40.0):
        return tt.Task("search", sender, "Kwaw", PHONE, height=height, polygon=list(polygon), said="SEARCH")

    def test_the_same_rules_as_goto(self):
        self.assertTrue(tt.check(self.search(), AIR, False, {"kwaw"}, CENTRE)[0])
        ok, reason = tt.check(self.search(sender="mallory"), AIR, False, {"kwaw"}, CENTRE)
        self.assertIn("not on the drone's tasking list", reason)
        ok, reason = tt.check(self.search(), AIR, True, {"kwaw"}, CENTRE)
        self.assertFalse(ok)
        self.assertIn("cockpit", reason)                                         # the pilot always wins
        self.assertFalse(tt.check(self.search(), {**AIR, "in_air": False}, False, {"kwaw"}, CENTRE)[0])
        self.assertFalse(tt.check(self.search(), {**AIR, "battery": 10}, False, {"kwaw"}, CENTRE)[0])
        self.assertFalse(tt.check(self.search(height=200), AIR, False, {"kwaw"}, CENTRE)[0])

    def test_an_area_past_the_fence_or_out_of_reach_is_refused(self):
        edge = [CENTRE.latlon(e, n) for e, n in ((0, 9600), (50, 9600), (50, 9650))]
        ok, reason = tt.check(self.search(polygon=edge), AIR, False, {"kwaw"}, CENTRE, tt.Policy(max_range=20000))
        self.assertIn("fence", reason)
        far_away = [CENTRE.latlon(e, n) for e, n in ((2500, 0), (2600, 0), (2600, 100))]
        self.assertIn("away", tt.check(self.search(polygon=far_away), AIR, False, {"kwaw"}, CENTRE)[1])

    def test_the_sender_hears_the_plans_size_and_that_it_waits(self):
        t = tt.Tasker(allowed={"kwaw"}, centre=CENTRE)
        with mock.patch.object(tt.search_plan, "plan", side_effect=fake_plan):
            out = t.handle(shape("u-d-f", "SEARCH 40", corners(SQUARE)), "kwaw", AIR, False, NOW)
        self.assertTrue(out.ok, out.reason)
        self.assertEqual(out.reason, "Search 'SEARCH 40' planned: 3 passes, 340 m, about 2 min at 40 m. Waiting for approval in the cockpit.")
        ev = ET.fromstring(out.reply)
        self.assertEqual(ev.find("detail/__chat/chatgrp").get("uid1"), PHONE)
        self.assertEqual(t.claimed, (None, 0.0))                     # a search does not fly, so it claims nothing
        # the same shape again (a phone reconnecting) is one task; edited a second later, it is too fast
        with mock.patch.object(tt.search_plan, "plan", side_effect=fake_plan):
            self.assertIsNone(t.handle(shape("u-d-f", "SEARCH 40", corners(SQUARE)), "kwaw", AIR, False, NOW + 1))
            fast = t.handle(shape("u-d-f", "SEARCH 40", corners(SQUARE), t=tt.stamp(NOW - 1)), "kwaw", AIR, False, NOW + 1)
        self.assertIn("Too fast", fast.reason)

    def test_a_plan_too_long_or_impossible_is_refused(self):
        t = tt.Tasker(allowed={"kwaw"}, centre=CENTRE)
        long = dict(fake_plan(SQUARE, 40), est_minutes=45.0)
        with mock.patch.object(tt.search_plan, "plan", return_value=long):
            self.assertIn("45 min", t.handle(shape("u-d-f", "SEARCH", corners(SQUARE)), "kwaw", AIR, False, NOW).reason)
        with mock.patch.object(tt.search_plan, "plan", side_effect=ValueError("sliver")):
            out = tt.Tasker(allowed={"kwaw"}, centre=CENTRE).handle(shape("u-d-f", "SEARCH", corners(SQUARE)), "kwaw", AIR, False, NOW)
        self.assertFalse(out.ok)
        self.assertIn("can't plan", out.reason)

    def test_execute_asks_steer_to_hold_it_for_approval(self):
        sent = {}

        def opener(req, timeout):
            sent.update(url=req.full_url, body=json.loads(req.data))
            return io.BytesIO(b'{"error": "a search is already flying: stop it in the cockpit first"}' if sent.get("busy") else b'{"ok": true}')
        ok, _ = tt.execute(self.search(), opener=opener)
        self.assertTrue(ok)
        self.assertEqual(sent["url"], "http://127.0.0.1:8091/search/request")
        self.assertEqual(sent["body"]["height"], 40.0)
        self.assertEqual(sent["body"]["by"], "kwaw")
        self.assertEqual(len(sent["body"]["polygon"]), 4)
        sent["busy"] = True
        ok, said = tt.execute(self.search(), opener=opener)
        self.assertFalse(ok)
        self.assertIn("already flying", said)


class Drone:
    """A stand-in for steer.py: records gotos, can refuse them, counts commands, and can be told to arrive."""

    def __init__(self):
        self.goals, self.refuse, self.n, self.holds = [], None, 0, 0
        self.tel = dict(AIR)

    def fly(self, goal, expected=None):
        if expected is not None and expected != self.n:
            return sr.TOOK_OVER
        if self.refuse:
            return self.refuse
        self.goals.append(goal)
        self.n += 1
        return None

    def check(self, goal):
        return self.refuse

    def hold(self):
        self.holds += 1

    def arrive(self):
        self.tel.update(lat=self.goals[-1]["lat"], lon=self.goals[-1]["lon"])


class States(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.log = Path(self.dir.name) / "searches.log"
        self.drone, self.t = Drone(), [NOW]
        self.run = sr.Runner(self.drone.fly, self.drone.check, lambda: self.drone.n, self.drone.hold, log=self.log,
                             plan=fake_plan, coverage=FakeCoverage, clock=lambda: self.t[0])

    def tearDown(self):
        self.dir.cleanup()

    def ask(self):
        ok, s = self.run.request(SQUARE, 40.0, "kwaw", "SEARCH 40", PHONE, "Kwaw")
        self.assertTrue(ok, s)
        return s

    def step(self, seconds=0.5):
        self.t[0] += seconds
        self.run.step(self.drone.tel)

    def state(self):
        return self.run.status(self.drone.tel)["search"]

    def test_a_request_waits_and_nothing_flies_until_approved(self):
        s = self.ask()
        self.assertEqual((s["state"], s["progress"]["passes"], s["progress"]["waypoints"]), ("PENDING", 3, 6))
        for _ in range(10):
            self.step()
        self.assertEqual(self.drone.goals, [])

    def test_approve_then_fly_every_waypoint_in_order_to_done(self):
        sid = self.ask()["id"]
        self.assertTrue(self.run.approve("cockpit", sid)[0])
        self.step()
        self.assertEqual(self.state()["state"], "FLYING")
        passes = []
        while self.state()["state"] == "FLYING":
            passes.append(self.state()["progress"]["pass"])
            self.drone.arrive()
            self.step()
        s = self.state()
        self.assertEqual(s["state"], "DONE")
        self.assertEqual(len(self.drone.goals), 6)
        self.assertEqual([(g["lat"], g["lon"]) for g in self.drone.goals], fake_plan(SQUARE, 40)["waypoints"])
        self.assertTrue(all(g["alt"] == 40.0 for g in self.drone.goals))
        self.assertEqual(passes, [1, 1, 2, 2, 3, 3])
        self.assertEqual((s["approved_by"], s["by"]), ("cockpit", "kwaw"))
        self.assertGreater(s["progress"]["covered"], 0)
        log = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual([x["event"] for x in log], ["requested", "approved", "flying", "done"])
        self.assertEqual(self.run.status()["history"][0]["state"], "DONE")

    def test_it_does_not_move_on_until_within_3_m(self):
        self.ask()
        self.run.approve()
        self.step()
        goal = self.drone.goals[-1]
        self.drone.tel.update(lat=goal["lat"] + 5 / 111320, lon=goal["lon"])        # 5 m short
        self.step()
        self.assertEqual(len(self.drone.goals), 1)
        self.drone.tel.update(lat=goal["lat"] + 2 / 111320)                          # 2 m: there
        self.step()
        self.assertEqual(len(self.drone.goals), 2)

    def test_refuse_and_a_newer_request_replace_a_pending_one(self):
        first = self.ask()["id"]
        second = self.ask()["id"]
        self.assertEqual(self.run.history[-1]["state"], "REFUSED")
        self.assertFalse(self.run.approve("cockpit", first)[0])                     # the card showed an old one
        self.assertTrue(self.run.refuse("cockpit", second)[0])
        self.assertEqual(self.state()["state"], "REFUSED")
        self.assertFalse(self.run.approve()[0])

    def test_approve_is_refused_while_the_drone_could_not_fly_it(self):
        self.ask()
        self.drone.refuse = "the drone is not flying"
        ok, said = self.run.approve()
        self.assertFalse(ok)
        self.assertIn("not flying", said)
        self.assertEqual(self.state()["state"], "PENDING")

    def test_stop_holds_the_drone(self):
        self.ask()
        self.run.approve()
        self.step()
        self.assertTrue(self.run.stop()[0])
        self.assertEqual((self.state()["state"], self.state()["ended_by"], self.drone.holds), ("STOPPED", "cockpit", 1))
        self.step()
        self.assertEqual(len(self.drone.goals), 1)

    def test_the_pilots_sticks_stop_it_without_a_hold(self):
        self.ask()
        self.run.approve()
        self.step()
        self.drone.refuse = "a pilot is steering"
        self.step()
        s = self.state()
        self.assertEqual((s["state"], s["reason"], self.drone.holds), ("STOPPED", "the pilot took over", 0))

    def test_another_command_stops_it(self):
        self.ask()
        self.run.approve()
        self.step()
        self.drone.n += 1                                   # the cockpit's Land, a phone's hold, a goto...
        self.step()
        self.assertEqual(self.state()["state"], "STOPPED")
        self.assertIn("another command", self.state()["reason"])

    def test_low_battery_or_a_refused_waypoint_fails_it(self):
        self.ask()
        self.run.approve()
        self.step()
        self.drone.refuse = "the battery is too low"
        self.step()
        self.assertEqual((self.state()["state"], self.state()["reason"]), ("FAILED", "the battery is too low"))
        self.assertEqual(self.drone.holds, 1)

    def test_a_drone_that_gets_no_nearer_fails_it(self):
        self.ask()
        self.run.approve()
        self.step()
        self.step(200)
        self.assertEqual(self.state()["state"], "FAILED")
        self.assertIn("no nearer", self.state()["reason"])
        self.assertEqual(self.drone.holds, 1)

    def test_a_land_just_after_approve_wins_and_nothing_is_flown(self):
        self.ask()
        self.run.approve()
        self.drone.n += 1                         # the pilot presses Land before the first waypoint goes
        self.step()
        self.assertEqual(self.drone.goals, [])
        self.assertEqual((self.state()["state"], self.drone.holds), ("STOPPED", 0))

    def test_a_command_between_the_check_and_the_send_wins(self):
        self.ask()
        self.run.approve()
        fly = self.drone.fly

        def land_first(goal, expected=None):      # a Land lands inside the send: steer.py's lock sees the new count
            self.drone.n += 1
            return fly(goal, expected)
        self.run.fly = land_first
        self.step()
        self.assertEqual(self.drone.goals, [])
        self.assertEqual((self.state()["state"], self.drone.holds), ("STOPPED", 0))

    def test_the_autopilots_own_return_or_land_ends_it_without_a_hold(self):
        for mode in ("RETURN", "LAND"):
            self.ask()
            self.run.approve()
            self.step()
            self.drone.tel["mode"] = mode
            self.step()
            self.assertEqual(self.state()["state"], "STOPPED", mode)
            self.assertIn(mode.lower(), self.state()["reason"])
            self.assertEqual(self.drone.holds, 0)
            self.drone.tel["mode"] = "HOLD"
            self.run.step(self.drone.tel)

    def test_approve_checks_the_whole_route_including_the_hop_there(self):
        seen = []

        def clear(points, alt):
            seen.append((points, alt))
            return "leg 2 passes too close to the ground (3 m clear): search higher"
        self.run.clear = clear
        self.ask()
        self.run.step(self.drone.tel)              # where the drone is
        ok, said = self.run.approve()
        self.assertFalse(ok)
        self.assertIn("too close to the ground", said)
        points, alt = seen[0]
        self.assertEqual(points[0], (AIR["lat"], AIR["lon"]))
        self.assertEqual(len(points), 1 + len(self.state()["plan"]["waypoints"]))
        self.assertEqual((alt, self.state()["state"]), (40.0, "PENDING"))

    def test_approve_is_refused_while_returning(self):
        self.ask()
        self.drone.tel["mode"] = "RETURN"
        self.run.step(self.drone.tel)              # the runner learns the mode from its loop
        ok, said = self.run.approve()
        self.assertFalse(ok)
        self.assertIn("return", said)

    def test_only_one_search_flies_at_a_time(self):
        self.ask()
        self.run.approve()
        ok, said = self.run.request(SQUARE, 40.0, "ewurabena")
        self.assertFalse(ok)
        self.assertIn("already flying", said)

    def test_a_plan_too_long_is_not_kept(self):
        self.run._plan = lambda p, h: dict(fake_plan(p, h), est_minutes=60)
        self.assertFalse(self.run.request(SQUARE, 40.0, "kwaw")[0])
        self.assertIsNone(self.run.status()["search"])

    def test_the_loop_survives_a_bad_step(self):
        calls = []

        class Boom:
            def step(self, tel):
                calls.append(tel)
                if len(calls) == 1:
                    raise RuntimeError("bug")
                raise SystemExit
        with mock.patch("traceback.print_exc"), mock.patch.object(sr.time, "sleep"):
            with self.assertRaises(SystemExit):
                sr.loop(Boom(), lambda: AIR)
        self.assertEqual(len(calls), 2)


class Remaining(unittest.TestCase):
    """What a search ended early still had to fly, for another drone to take over (relief.py)."""

    setUp, tearDown, ask, step, state = States.setUp, States.tearDown, States.ask, States.step, States.state

    def fly_to_waypoint(self, k):
        """Approve, then fly until waypoint k (0-based) is the one being flown to."""
        self.ask()
        self.run.approve()
        self.step()
        for _ in range(k):
            self.drone.arrive()
            self.step()
        self.assertEqual(self.state()["progress"]["index"], k)

    def test_a_low_battery_mid_leg_leaves_the_rest_of_that_leg_and_the_later_passes(self):
        self.fly_to_waypoint(3)                                  # on pass 2, flying its far end
        self.drone.tel.update(lat=CENTRE.latlon(50, 30)[0], lon=CENTRE.latlon(50, 30)[1], battery=14)
        self.drone.refuse = "the battery is too low"
        self.step()
        s = self.state()
        wps = fake_plan(SQUARE, 40)["waypoints"]
        self.assertEqual(s["state"], "FAILED")
        self.assertEqual(s["remaining"], [CENTRE.latlon(50, 30), *wps[3:]])     # from where it stopped, then the rest
        self.assertEqual(s["remaining_lanes"], 2)

    def test_the_battery_guards_fly_home_leaves_lanes_too(self):
        self.fly_to_waypoint(2)
        self.drone.tel["battery"] = 6                            # critical: the guard's command took over
        self.drone.n += 1
        self.step()
        s = self.state()
        self.assertEqual((s["state"], s["remaining_lanes"]), ("STOPPED", 2))
        self.assertEqual(s["remaining"], fake_plan(SQUARE, 40)["waypoints"][2:])   # crossing to pass 2: no extra point

    def test_a_fly_home_soon_after_another_command_leaves_lanes(self):
        self.fly_to_waypoint(4)
        self.drone.n += 1                                        # the cockpit's Fly home: a command, then RETURN
        self.step()
        self.assertEqual(self.state()["remaining"], [])          # not yet known to be going home
        self.drone.tel["mode"] = "RETURN"
        self.step()
        self.assertEqual((self.state()["remaining_lanes"], len(self.state()["remaining"])), (1, 2))

    def test_nothing_is_left_for_others_when_it_ends_for_other_reasons(self):
        self.fly_to_waypoint(2)
        self.run.stop()                                          # the cockpit's own Stop, battery fine
        self.step()
        self.drone.tel["mode"] = "LAND"
        self.step()
        self.assertEqual((self.state()["remaining"], self.state()["remaining_lanes"]), ([], 0))

    def test_nothing_left_before_it_flew_or_when_done(self):
        self.ask()
        self.drone.tel["battery"] = 10
        self.run.refuse()
        self.assertEqual(self.state()["remaining"], [])
        self.drone.tel["battery"] = 80
        self.fly_to_waypoint(0)
        while self.state()["state"] == "FLYING":
            self.drone.arrive()
            self.step()
        self.assertEqual((self.state()["state"], self.state()["remaining"]), ("DONE", []))

    def test_a_relief_request_flies_exactly_its_waypoints(self):
        points = [CENTRE.latlon(50, 30), CENTRE.latlon(0, 30), CENTRE.latlon(0, 50), CENTRE.latlon(100, 50)]
        said = sr.post(self.run, "/search/request", {"polygon": SQUARE, "height": 40, "by": "relief",
                                                     "name": "RELIEF SEARCH 40", "waypoints": points})
        self.assertEqual(said["search"]["state"], "PENDING")      # it still waits for Approve
        self.assertEqual(said["search"]["plan"]["waypoints"], points)
        for _ in range(4):
            self.step()
        self.assertEqual(self.drone.goals, [])
        self.run.approve()
        self.step()
        while self.state()["state"] == "FLYING":
            self.drone.arrive()
            self.step()
        self.assertEqual([(g["lat"], g["lon"]) for g in self.drone.goals], points)

    def test_approving_a_relief_checks_its_whole_route(self):
        seen = []
        self.run.clear = lambda pts, alt: seen.append(pts) or "leg 2 passes too close to the ground (3 m clear): search higher"
        points = [CENTRE.latlon(50, 30), CENTRE.latlon(0, 30)]
        self.run.step(self.drone.tel)
        self.run.request(SQUARE, 40.0, "relief", waypoints=points)
        ok, said = self.run.approve()
        self.assertFalse(ok)
        self.assertIn("too close", said)
        self.assertEqual(seen[0], [(AIR["lat"], AIR["lon"]), *points])

    def test_bad_waypoint_lists_are_refused(self):
        far = CENTRE.latlon(5000, 0)
        for wps in ([], "x", [[1]], [[float("nan"), 0]], [[91, 0]], [far], [[0, 0]] * (sr.MAX_WAYPOINTS + 1)):
            with self.assertRaises((ValueError, TypeError)):
                sr.read_request({"polygon": SQUARE, "height": 40, "waypoints": wps})


class Patches(unittest.TestCase):
    def test_a_swath_of_cells_is_one_rectangle(self):
        cells = [CENTRE.latlon(e, n) for e in range(0, 100, 5) for n in range(0, 20, 5)]
        out = sr.patches(cells, 5)
        self.assertEqual(len(out), 1)
        sw, ne = CENTRE.metres(*out[0][0]), CENTRE.metres(*out[0][2])
        self.assertAlmostEqual(sw[0], -2.5, delta=0.01)
        self.assertAlmostEqual(ne[1], 17.5, delta=0.01)

    def test_never_more_than_the_most(self):
        cells = [CENTRE.latlon(e, n) for e in range(0, 400, 5) for n in range(0, 400, 5) if (e // 5 + n // 5) % 3]
        self.assertLessEqual(len(sr.patches(cells, 5, most=24)), 24)
        self.assertEqual(sr.patches([], 5), [])


class Endpoints(unittest.TestCase):
    """steer.py's /search endpoints, called as the browser and picture.py would, without a server."""

    def setUp(self):
        import steer
        self.steer, self.drone = steer, Drone()
        self.dir = tempfile.TemporaryDirectory()
        runner = sr.Runner(self.drone.fly, self.drone.check, lambda: self.drone.n, log=Path(self.dir.name) / "s.log",
                           plan=fake_plan, coverage=FakeCoverage)
        patcher = mock.patch.object(steer, "SEARCH", runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)
        no_roles = mock.patch("roles.ROLES", Path(self.dir.name) / "no_roles.txt")   # roles.py: not this Mac's own roles.txt
        no_roles.start()
        self.addCleanup(no_roles.stop)

    def call(self, method, path, body=None, host="127.0.0.1:8091", origin=None):
        h = self.steer.Handler.__new__(self.steer.Handler)
        data = json.dumps(body).encode() if body is not None else b""
        h.headers = {"Host": host, "Content-Length": str(len(data)), **({"Origin": origin} if origin else {})}
        h.path, h.rfile, h.wfile, h.code = path, io.BytesIO(data), io.BytesIO(), 200
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = h.end_headers = lambda *a: None
        getattr(h, f"do_{method}")()
        return h.code, (json.loads(h.wfile.getvalue()) if h.code == 200 else None)

    def request(self, **change):
        return {"polygon": [list(c) for c in SQUARE], "height": 40, "by": "kwaw", "name": "SEARCH 40",
                "reply_to": PHONE, "callsign": "Kwaw", **change}

    def test_request_approve_and_status(self):
        code, answer = self.call("POST", "/search/request", self.request())
        self.assertEqual(code, 200)
        sid = answer["search"]["id"]
        code, status = self.call("GET", "/search")
        self.assertEqual((status["search"]["state"], status["search"]["plan"]["waypoints"][0]), ("PENDING", list(fake_plan(SQUARE, 40)["waypoints"][0])))
        self.assertEqual(self.call("POST", "/search/approve", {"id": sid}, origin="http://localhost:8091")[1], {"ok": True, "said": "approved"})
        self.assertEqual(self.call("POST", "/search/approve", {"id": sid})[1]["error"], "the search is approved")
        self.assertEqual(self.call("POST", "/search/stop", {"id": sid})[1]["said"], "stopped")

    def test_other_websites_and_hosts_are_turned_away(self):
        self.assertEqual(self.call("POST", "/search/approve", {}, origin="https://evil.example")[0], 403)
        self.assertEqual(self.call("POST", "/search/request", self.request(), host="evil.example:8091")[0], 403)
        self.assertEqual(self.call("GET", "/search", host="attacker.example")[0], 403)

    def test_malformed_requests_are_refused(self):
        for bad in (self.request(polygon=[[57.1, -2.0], [57.2, -2.0]]),               # two corners
                    self.request(polygon=[[57.1, -2.0], [57.2, -2.0], ["x", -2.1]]),
                    self.request(polygon=[[57.1, -2.0], [57.2, -2.0], [95, -2.1]]),     # off the Earth
                    self.request(polygon=[[57.1, -2.0], [57.2, -2.0], [57.2, -2.1]]),   # 11 km across
                    self.request(height=500), self.request(height=float("nan")),
                    self.request(polygon="everywhere"), self.request(polygon=[[57.1, -2.0]] * 65)):
            self.assertEqual(self.call("POST", "/search/request", bad)[0], 400, bad)
        self.assertEqual(self.call("POST", "/search/launch", {})[0], 400)
        self.assertEqual(self.call("POST", "/search/approve", {"id": 7})[0], 400)


class Phones(unittest.TestCase):
    def status(self, state="FLYING", sid="s1", covered=None, **more):
        s = {"id": sid, "name": "SEARCH 40", "state": state, "reason": more.pop("reason", ""), "by": "kwaw", "reply_to": PHONE,
             "callsign": "Kwaw", "approved_by": "cockpit", "height": 40.0, "polygon": SQUARE,
             "plan": {"waypoints": fake_plan(SQUARE, 40)["waypoints"], "lines": fake_plan(SQUARE, 40)["lines"]},
             "progress": {"pass": 1, "passes": 3, "covered": 0.42, "minutes_left": 1.0}}
        cover = covered if covered is not None else [[CENTRE.latlon(0, 0), CENTRE.latlon(20, 0), CENTRE.latlon(20, 20), CENTRE.latlon(0, 20)]]
        return {"search": s, "covered": cover, "cells": []}

    def kinds(self, events):
        return [(ET.fromstring(e).get("type"), ET.fromstring(e).get("uid")) for e in events]

    def test_plan_covered_news_and_tidy_up(self):
        shapes = {}
        feed = tak_search.Feed(shapes)
        first = feed.update(self.status("PENDING"), AIR, 50.3, NOW)
        self.assertEqual(self.kinds(first), [("u-d-f", tt.DRONE_UID + ".search.plan")])
        plan = ET.fromstring(first[0])
        self.assertEqual(len(plan.findall("detail/link")), 6)
        hae = float(plan.find("detail/link").get("point").split(",")[2])
        self.assertAlmostEqual(hae, 47.6 - 40.0 + 50.3 + 40.0, places=1)           # ground + geoid + search height
        self.assertEqual(feed.update(self.status("PENDING"), AIR, 50.3, NOW + 1), [])  # nothing new

        flying = feed.update(self.status("FLYING"), AIR, 50.3, NOW + 2)
        kinds = self.kinds(flying)
        self.assertEqual(kinds[0][0], "b-t-f")                                       # "approved", to the person who asked
        self.assertIn("approved by cockpit", ET.fromstring(flying[0]).find("detail/remarks").text)
        self.assertEqual(ET.fromstring(flying[0]).find("detail/__chat/chatgrp").get("uid1"), PHONE)
        self.assertIn(("u-d-f", tt.DRONE_UID + ".search.covered.0"), kinds)
        patch = ET.fromstring([e for e in flying if ".covered.0" in e][0])
        self.assertEqual(int(patch.find("detail/fillColor").get("value")) >> 24 & 255, 60)   # see-through
        self.assertEqual(len(patch.findall("detail/link")), 5)                       # closed

        ended = feed.update(self.status("DONE", covered=[]), AIR, 50.3, NOW + 10)
        kinds = self.kinds(ended)
        self.assertEqual(kinds[0][0], "b-t-f")
        self.assertIn("done: 42% covered", ET.fromstring(ended[0]).find("detail/remarks").text)
        self.assertEqual(sorted(k for k, _ in kinds[1:]), ["t-x-d-d", "t-x-d-d"])
        self.assertEqual(shapes, {})
        self.assertEqual(feed.update(self.status("DONE", covered=[]), AIR, 50.3, NOW + 11), [])   # said once

    def test_a_restarted_hub_does_not_repeat_old_news(self):
        feed = tak_search.Feed({})
        self.assertEqual(feed.update(self.status("STOPPED", reason="stopped by cockpit"), AIR, 50.3, NOW), [])
        self.assertEqual(feed.update(None, AIR, 50.3, NOW), [])                      # steer.py not answering

    def test_fetch(self):
        self.assertEqual(tak_search.fetch(opener=lambda url, timeout: io.BytesIO(b'{"search": null}')), {"search": None})

        def down(url, timeout):
            raise OSError("refused")
        self.assertIsNone(tak_search.fetch(opener=down))


if __name__ == "__main__":
    unittest.main()
