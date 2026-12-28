"""routes.py: waypoint routes from the command view, each leg a /goto to the drone's own cockpit. No simulator: the
cockpits and picture.py are a fake opener, and the clock is a number the tests move on."""
import io
import json
import os
import sys
import unittest
import unittest.mock
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import map_objects  # noqa: E402
import routes  # noqa: E402
import search_run  # noqa: E402

A, B, C = (35.6800, 139.7580), (35.6805, 139.7580), (35.6805, 139.7587)
WPS = [{"lat": B[0], "lon": B[1], "alt": 25}, {"lat": C[0], "lon": C[1], "alt": 30}]


class World:
    """Fake steer.py cockpits (/status, /search, /look, /goto, /cmd) and picture.py (/objects, /objects/delete)."""

    def __init__(self):
        self.me = {"auto": True, "steering": False, "last": "", "refuse": None,
                   "tel": {"lat": A[0], "lon": A[1], "height": 20, "in_air": True, "mode": "HOLD"}}
        self.search, self.look = None, "none"
        self.asked, self.objects = [], {}

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        body = json.loads(req.data) if not isinstance(req, str) and req.data else None
        port, path = int(url.split(":")[2].split("/")[0]), "/" + url.split("/", 3)[3]
        self.asked.append((port, path, body))
        if port == 8092:
            if path == "/objects":
                uid, kind, _ = map_objects.check(body["xml"])      # what picture.py checks
                self.objects[uid] = body["xml"]
            else:
                self.objects.pop(body["uid"], None)
            return io.BytesIO(b'{"ok": true}')
        me = self.me
        if path == "/status":
            answer = {k: me[k] for k in ("auto", "steering", "last", "tel")}
        elif path == "/search":
            answer = {"search": self.search}
        elif path == "/look":
            answer = {"state": self.look}
        elif path == "/goto":
            if me["refuse"]:
                me["last"] = f"goto: refused, {me['refuse']}"
                raise urllib.error.HTTPError(url, 409, me["refuse"], {}, None)
            me["last"] = f"goto from {body['by']}: {body['alt']:.0f} m up"
            answer = {}
        else:
            me["last"] = f"{body['name']}: sent"
            answer = {}
        return io.BytesIO(json.dumps(answer).encode())

    def at(self, point, height):
        self.me["tel"] = {**self.me["tel"], "lat": point[0], "lon": point[1], "height": height}

    def gotos(self):
        return [(b["lat"], b["lon"], b["alt"]) for _, p, b in self.asked if p == "/goto"]

    def cmds(self):
        return [b["name"] for _, p, b in self.asked if p == "/cmd"]


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


class RouteTests(unittest.TestCase):
    def setUp(self):
        patch = unittest.mock.patch.dict(os.environ, {"DRONES": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.w, self.clock = World(), Clock()
        self.r = routes.Routes(opener=self.w, clock=self.clock, thread=False)

    def start(self, **extra):
        return self.r.start({"drone": 0, "name": "PATROL", "waypoints": WPS, "by": "Kwaw", **extra})

    def test_it_flies_each_waypoint_in_turn_and_holds_at_the_end(self):
        ok, said = self.start()
        self.assertTrue(ok, said)
        self.assertEqual(self.w.gotos(), [(B[0], B[1], 25.0)])
        self.assertIn("cmd.route.", next(iter(self.w.objects)))           # on the phones
        self.r.step()                                                        # not there yet: nothing new
        self.assertEqual(len(self.w.gotos()), 1)
        self.w.at(B, 25)
        self.r.step()
        self.assertEqual(self.w.gotos()[-1], (C[0], C[1], 30.0))
        self.assertEqual(self.r.status(0)["index"], 1)
        self.w.at(C, 31)
        self.r.step()
        st = self.r.status(0)
        self.assertEqual((st["state"], st["total"]), (routes.DONE, 2))
        self.assertEqual(self.w.cmds(), [])                                  # hold: no command, it holds there anyway
        self.assertEqual(self.w.objects, {})                                 # and off the phones

    def test_a_loop_starts_again_at_the_first_waypoint(self):
        self.assertTrue(self.start(loop=True)[0])
        self.w.at(B, 25)
        self.r.step()
        self.w.at(C, 30)
        self.r.step()
        st = self.r.status(0)
        self.assertEqual((st["state"], st["index"], st["lap"]), (routes.FLYING, 0, 2))
        self.assertEqual(self.w.gotos()[-1], (B[0], B[1], 25.0))

    def test_end_home_sends_it_home(self):
        self.assertTrue(self.start(end="home")[0])
        self.w.at(B, 25)
        self.r.step()
        self.w.at(C, 30)
        self.r.step()
        self.assertEqual(self.w.cmds(), ["home"])
        self.assertEqual(self.r.status(0)["state"], routes.DONE)

    def test_a_refused_leg_stops_the_route_with_the_cockpits_reason(self):
        self.assertTrue(self.start()[0])
        self.w.me["refuse"] = "the battery is too low"
        self.w.at(B, 25)
        self.r.step()
        st = self.r.status(0)
        self.assertEqual(st["state"], routes.STOPPED)
        self.assertEqual(st["reason"], "waypoint 2 refused: the battery is too low")
        self.assertEqual(self.w.objects, {})

    def test_a_refused_first_leg_comes_straight_back(self):
        self.w.me["refuse"] = "the drone is not flying"
        ok, said = self.start()
        self.assertFalse(ok)
        self.assertIn("the drone is not flying", said)

    def test_manual_stops_it_and_a_manual_drone_is_refused(self):
        self.assertTrue(self.start()[0])
        self.w.me["auto"] = False
        self.r.step()
        self.assertEqual((self.r.status(0)["state"], self.r.status(0)["reason"]), (routes.STOPPED, "it was set to MANUAL"))
        ok, said = self.start()
        self.assertFalse(ok)
        self.assertIn("MANUAL", said)

    def test_the_sticks_a_search_or_another_command_stop_it(self):
        for spoil, reason in ((lambda w: w.me.update(steering=True), "a pilot took the sticks"),
                              (lambda w: setattr(w, "search", {"state": "FLYING"}), "it is searching"),
                              (lambda w: w.me.update(last="land: sent"), "another command took over: land: sent")):
            self.setUp()
            self.assertTrue(self.start()[0])
            spoil(self.w)
            self.r.step()
            self.assertEqual(self.r.status(0)["reason"], reason)

    def test_the_autopilots_ack_of_our_own_goto_does_not_stop_it(self):
        self.assertTrue(self.start()[0])
        self.w.me["last"] = "goto: on its way"
        self.r.step()
        self.assertEqual(self.r.status(0)["state"], routes.FLYING)

    def test_no_nearer_for_too_long_stops_it(self):
        self.assertTrue(self.start()[0])
        self.clock.t += search_run.STUCK + 1
        self.r.step()
        self.assertIn("no nearer", self.r.status(0)["reason"])

    def test_stop_holds_the_drone(self):
        self.assertTrue(self.start()[0])
        self.assertTrue(self.r.stop(0, "Kwaw")[0])
        self.assertEqual(self.w.cmds(), ["hold"])
        self.assertEqual(self.r.status(0)["state"], routes.STOPPED)
        self.assertFalse(self.r.stop(0, "Kwaw")[0])

    def test_bad_routes_are_refused(self):
        for bad in ({"waypoints": []}, {"waypoints": [{"lat": 95, "lon": 0}]}, {"waypoints": [{"lat": 1, "lon": 1, "alt": 500}]},
                    {"waypoints": WPS, "end": "moon"}, {"waypoints": WPS, "drone": 7},
                    {"waypoints": [WPS[0], {"lat": B[0] + 0.1, "lon": B[1]}]}):
            self.assertFalse(self.r.start({"drone": 0, **bad})[0], bad)
        self.assertEqual(self.w.gotos(), [])

    def test_a_leg_too_near_the_ground_is_refused_up_front(self):
        self.r.clear = lambda pts, alt, tel: "leg 1 passes too close to the ground (2 m clear): search higher" if alt < 30 else None
        ok, said = self.start()
        self.assertFalse(ok)
        self.assertEqual(said, "leg 1 passes too close to the ground (2 m clear): fly it higher")


class Cot(unittest.TestCase):
    def test_the_route_is_atak_route_cot_that_map_objects_accepts(self):
        route = {"id": "abc123", "name": "PATROL", "drone_name": "X500", "loop": True,
                 "waypoints": [(B[0], B[1], 25.0), (C[0], C[1], 30.0)]}
        uid, kind, xml = map_objects.check(routes.cot(route, 1798300000.0))
        self.assertEqual((uid, kind), ("cmd.route.abc123", "b-m-r"))
        ev = ET.fromstring(xml)
        links = ev.findall("detail/link")
        self.assertEqual([(lk.get("type"), lk.get("relation")) for lk in links], [("b-m-p-w", "c")] * 2)
        self.assertEqual(links[1].get("point").split(",")[:2], [f"{C[0]:.7f}", f"{C[1]:.7f}"])
        self.assertIsNotNone(ev.find("detail/link_attr").get("color"))


if __name__ == "__main__":
    unittest.main()
