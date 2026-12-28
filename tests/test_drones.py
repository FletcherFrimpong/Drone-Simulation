"""Checks for flying several drones (fleet.py, drones.py, fleet_tasking.py and their parts of steer.py and picture.py):
each drone's cockpit on its own ports, each drone its own TAK contact and shapes, tasks routed to the right drone.
No simulator, phone or network needed (one test cockpit answers on a spare port of this Mac, for a moment).

    .venv/bin/python -m unittest discover tests
"""
import asyncio
import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import drones  # noqa: E402
import fleet  # noqa: E402
import fleet_tasking  # noqa: E402
import geo  # noqa: E402
import picture  # noqa: E402
import search_plan as sp  # noqa: E402
import tak_tasking as tt  # noqa: E402

HERE = Path(__file__).parent.parent
TWO = {"DRONES": "2"}
NOW = 1798300000.0
T = tt.stamp(NOW - 2)
PHONE = "23131970-4D02-4092-A30A-8A49EBD04AA0"
CENTRE = geo.Flat(57.1553, -2.078)
AIR = {"lat": 57.1553, "lon": -2.078, "east": 0.0, "north": 0.0, "height": 30.0, "armed": True, "in_air": True,
       "battery": 80, "mode": "HOLD", "amsl": 37.6, "heading": 90.0, "speed": 3.0}
# what a test steer.py prints about itself: its ports and hosts, the px4 command it builds, and where its MAVLink goes
PROBE = """
import json, subprocess, sys
from pathlib import Path
from unittest import mock
sys.path.insert(0, %r)
import steer
ran = []
with mock.patch.object(subprocess, "run", side_effect=lambda cmd, **kw: ran.append(cmd) or mock.Mock(stdout="", stderr="")):
    steer.px4("param", "show", "SIM_BAT_DRAIN")
went = []
def connect(address, **kw):
    went.append(address)
    raise SystemExit
with mock.patch.object(steer.mavutil, "mavlink_connection", side_effect=connect):
    try:
        steer.ground_station()
    except SystemExit:
        pass
print(json.dumps({"port": steer.PORT, "hosts": list(steer.HOSTS), "sys": steer.SYS, "px4": [Path(ran[0][0]).name, *ran[0][1:]],
                  "mavlink": went[0], "siblings": sorted(steer.SIBLINGS)}))
""" % str(HERE)


def steer_as(**env):
    """steer.py imported in a fresh Python with these environment settings (its ports are fixed when it loads)."""
    clean = {k: v for k, v in os.environ.items() if k not in ("DRONE", "DRONES")}
    out = subprocess.run([str(HERE / ".venv/bin/python"), "-c", PROBE], env={**clean, **env}, capture_output=True, text=True, timeout=60, cwd=HERE)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout.strip().splitlines()[-1])


class SteerPerDrone(unittest.TestCase):
    def test_drone_0_is_exactly_as_before(self):
        me = steer_as()
        self.assertEqual((me["port"], me["hosts"], me["sys"]), (8091, ["localhost:8091", "127.0.0.1:8091"], 1))
        self.assertEqual(me["px4"], ["px4-param", "show", "SIM_BAT_DRAIN"])        # no --instance: instance 0 as before
        self.assertEqual(me["mavlink"], "udpout:127.0.0.1:18570")
        self.assertEqual(me["siblings"], [])

    def test_drone_1_has_its_own_ports_instance_and_system_id(self):
        d = fleet.drone(1)
        me = steer_as(DRONE="1", DRONES="2")
        self.assertEqual(me["port"], d["cockpit_port"])
        self.assertEqual(me["hosts"], [f"localhost:{d['cockpit_port']}", f"127.0.0.1:{d['cockpit_port']}"])
        self.assertEqual(me["sys"], 2)
        self.assertEqual(me["px4"], ["px4-param", "--instance", "1", "show", "SIM_BAT_DRAIN"])    # first, as PX4's client wants
        self.assertEqual(me["mavlink"], f"udpout:127.0.0.1:{d['gcs_port']}")
        self.assertEqual(me["siblings"], ["http://127.0.0.1:8091", "http://localhost:8091"])


class Cors(unittest.TestCase):
    def test_the_allow_list_is_the_other_enabled_cockpits_only(self):
        with mock.patch.dict(os.environ, {"DRONES": "3"}):
            self.assertEqual(drones.sibling_origins(0), {f"http://{h}:{fleet.drone(n)['cockpit_port']}" for n in (1, 2) for h in ("localhost", "127.0.0.1")})
        with mock.patch.dict(os.environ, {"DRONES": "1"}):
            self.assertEqual(drones.sibling_origins(0), frozenset())

    def test_status_is_readable_by_a_sibling_cockpit_page_and_nobody_else(self):
        import steer
        with mock.patch.dict(os.environ, TWO), mock.patch.object(steer, "SIBLINGS", drones.sibling_origins(0)):
            server = ThreadingHTTPServer(("127.0.0.1", 0), steer.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def ask(path, origin=None):
                    c = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
                    c.request("GET", path, headers={"Host": "localhost:8091", **({"Origin": origin} if origin else {})})
                    r = c.getresponse()
                    return r.status, r.getheader("Access-Control-Allow-Origin"), r.read()
                sib = f"http://localhost:{fleet.drone(1)['cockpit_port']}"
                self.assertEqual(ask("/status", sib)[:2], (200, sib))
                self.assertIsNone(ask("/status", "http://evil.example")[1])
                self.assertIsNone(ask("/status", f"http://localhost:{fleet.drone(2)['cockpit_port']}")[1])   # not flown
                self.assertIsNone(ask("/status")[1])
                self.assertIsNone(ask("/fleet", sib)[1])                       # only /status is shared
                status, _, body = ask("/fleet")
                f = json.loads(body)
                self.assertEqual((status, f["me"], [d["n"] for d in f["drones"]]), (200, 0, [0, 1]))
                self.assertEqual(f["drones"][1]["cockpit_port"], fleet.drone(1)["cockpit_port"])
            finally:
                server.shutdown()


class PictureOfTwo(unittest.TestCase):
    def test_each_drone_is_its_own_contact(self):
        a = ET.fromstring(picture.drone_event(AIR, NOW, 50.3))
        d = fleet.drone(1)
        b = ET.fromstring(picture.drone_event(AIR, NOW, 50.3, d["callsign"], "", d["uid"]))
        self.assertEqual(a.get("uid"), "aberdeen-sim-x500")
        self.assertEqual(b.get("uid"), d["uid"])
        self.assertEqual(b.find("detail/contact").get("callsign"), d["callsign"])
        self.assertNotEqual(a.get("uid"), b.get("uid"))

    def test_no_phone_may_draw_for_a_drone(self):
        with mock.patch.dict(os.environ, TWO):
            p = picture.Picture(50.3, "aberdeen")
            for d in (fleet.drone(0), fleet.drone(1)):
                for uid in (d["uid"], d["uid"] + ".find.3", d["uid"] + ".search.plan"):
                    self.assertFalse(p.keep({"uid": uid, "stale": NOW + 60}), uid)
            self.assertTrue(p.keep({"uid": "aberdeen-sim-x500-phone", "stale": NOW + 60}))    # a look-alike name is fine
        self.assertEqual(set(p.fleet_search), {1})

    def test_the_hub_counts_the_drones_drone_0_says_are_up(self):
        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        two = json.dumps({"me": 0, "drones": [fleet.drone(0), fleet.drone(1)]}).encode()
        self.assertEqual(drones.flying(lambda req, timeout: Answer(two)), 2)

        def down(req, timeout):
            raise OSError("refused")
        self.assertEqual(drones.flying(down), 1)

    def test_each_drone_has_its_own_trail_home_and_route(self):
        with mock.patch.dict(os.environ, TWO):
            p = picture.Picture(50.3, "aberdeen")
        feed = p.fleet[1]
        tel = {**AIR, "home": [0.0, 0.0], "target": {"lat": 57.157, "lon": -2.079, "amsl": 60.0}}
        moved = {**tel, "lat": AIR["lat"] + 0.001}
        mine, theirs = [], []
        for t, now in ((tel, NOW), (moved, NOW + 5)):
            mine += p.drone_shapes(t, now)
            theirs += p.drone_shapes(t, now, feed)
        uids = lambda xs: {ET.fromstring(x).get("uid") for x in xs}
        self.assertTrue({"aberdeen-sim-x500.trail", "aberdeen-sim-x500.route", "aberdeen-sim-x500.goto"} <= uids(mine))
        self.assertTrue({f"{feed.uid}.trail", f"{feed.uid}.route", f"{feed.uid}.goto"} <= uids(theirs))
        self.assertIn("aberdeen-sim-x500.home", p.shapes)
        self.assertIn(f"{feed.uid}.home", p.shapes)
        self.assertNotIn(f"{feed.uid}.fence", p.shapes)                       # one fence, drone 0's
        trail = ET.fromstring(p.shapes[f"{feed.uid}.trail"][0])
        self.assertEqual(trail.find("detail/contact").get("callsign"), f"{feed.name} track")
        self.assertEqual(ET.fromstring(p.shapes["aberdeen-sim-x500.trail"][0]).find("detail/contact").get("callsign"), "X500 track")
        self.assertEqual(len(p.trail.points(NOW + 5)), 2)
        self.assertEqual(len(feed.trail.points(NOW + 5)), 2)

    def test_no_phone_may_speak_for_any_drone(self):
        p = picture.Picture(50.3)
        for d in map(fleet.drone, range(fleet.MAX)):
            ev = picture.entity_from(f'<event version="2.0" uid="{d["uid"]}" type="a-f-G-U-C" time="{T}" start="{T}" stale="{tt.stamp(NOW + 60)}">'
                                     '<point lat="57.1" lon="-2.1" hae="0" ce="1" le="1"/><detail/></event>', NOW)
            self.assertFalse(p.keep(ev))

    def test_entities_lists_every_drone(self):
        with mock.patch.dict(os.environ, TWO):
            p = picture.Picture(50.3, "aberdeen")
        p.tel, p.fleet[1].tel = AIR, None
        listed = p.drone_list()
        self.assertEqual([d["uid"] for d in listed], [fleet.drone(0)["uid"], fleet.drone(1)["uid"]])
        self.assertEqual([d["live"] for d in listed], [True, False])


def marker(name, dest="", t=T):
    extra = f'<marti><dest callsign="{dest}"/></marti>' if dest else ""
    return (f'<event version="2.0" uid="m-{name}-{dest}" type="b-m-p-s-m" time="{t}" start="{t}" stale="{tt.stamp(NOW + 600)}" how="h-g-i-g-o">'
            f'<point lat="57.1562" lon="-2.0790" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail><link uid="{PHONE}" type="a-f-G-U-C" parent_callsign="Kwaw" relation="p-p"/><contact callsign="{name}"/>{extra}</detail></event>')


def chat(text, to="All Chat Rooms", msg="m1", t=T):
    return (f'<event version="2.0" uid="GeoChat.{PHONE}.{to}.{msg}" type="b-t-f" how="h-g-i-g-o" time="{t}" start="{t}" stale="{tt.stamp(NOW + 120)}">'
            f'<point lat="57.155" lon="-2.08" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail><__chat chatroom="{to}" id="{to}" senderCallsign="Kwaw"><chatgrp uid0="{PHONE}" uid1="{to}" id="{to}"/></__chat>'
            f'<link uid="{PHONE}" type="a-f-G-U-C" relation="p-p"/><remarks to="{to}">{text}</remarks></detail></event>')


def search_shape(name="SEARCH 40", uid="7c1e7d1a-3f7b-4fb8-9d0e-5a0c8b1c2d3e", dest="", t=T):
    """A rectangle drawn in iTAK, named SEARCH: its corners as <link point>, its maker as the p-p link."""
    pts = "".join(f'<link point="{lat},{lon},12.3"/>' for lat, lon in (CENTRE.latlon(e, n) for e, n in ((0, 0), (100, 0), (100, 60), (0, 60))))
    extra = f'<marti><dest callsign="{dest}"/></marti>' if dest else ""
    return (f'<event version="2.0" uid="{uid}" type="u-d-r" time="{t}" start="{t}" stale="{tt.stamp(NOW + 86400)}" how="h-e">'
            f'<point lat="57.1556" lon="-2.0775" hae="9999999.0" ce="9999999.0" le="9999999.0"/>'
            f'<detail>{pts}<contact callsign="{name}"/>'
            f'<link uid="{PHONE}" production_time="{t}" type="a-f-G-U-C" parent_callsign="Kwaw" relation="p-p"/>{extra}</detail></event>')


class Routing(unittest.TestCase):
    def setUp(self):
        self.fleet = [fleet.drone(0), fleet.drone(1)]
        self.t = fleet_tasking.FleetTasker({"kwaw"}, CENTRE, fleet=self.fleet)
        self.tels = {0: AIR, 1: {**AIR, "lat": AIR["lat"] + 0.0005}}
        self.known = {PHONE: (57.1560, -2.0785), "Kwaw": (57.1560, -2.0785)}

    def go(self, xml, steering=None):
        return self.t.handle(xml, "kwaw", self.tels, steering or {}, NOW, self.known)

    def test_a_search_shape_from_a_phone_reaches_a_drone(self):
        [(n, out)] = self.go(search_shape())
        self.assertEqual((n, out.ok, out.task.kind), (0, True, "search"))
        [(n, out)] = self.go(search_shape(uid="other-shape", dest=fleet.drone(1)["callsign"]))
        self.assertEqual((n, out.task.kind), (1, "search"))

    def test_search_all_gives_each_drone_its_own_strip(self):
        got = self.go(search_shape("SEARCH ALL 25"))
        self.assertEqual([n for n, _ in got], [0, 1])
        for n, out in got:
            self.assertTrue(out.ok, out.reason)
            self.assertEqual((out.task.kind, out.task.height), ("search", 25.0))
            self.assertIn(f"strip {n + 1} of 2", out.task.said)
            self.assertEqual(ET.fromstring(out.reply).find("detail/__chat").get("senderCallsign"), self.fleet[n]["callsign"])
        a, b = (sorted(p[0] for p in out.task.polygon) for _, out in got)     # side by side, not on top of each other
        self.assertTrue(max(a) <= min(b) + 1e-6 or max(b) <= min(a) + 1e-6 or
                        max(p[1] for p in got[0][1].task.polygon) <= min(p[1] for p in got[1][1].task.polygon) + 1e-6 or
                        max(p[1] for p in got[1][1].task.polygon) <= min(p[1] for p in got[0][1].task.polygon) + 1e-6)
        self.assertEqual(self.go(search_shape("SEARCH ALL 25")), [])         # the same shape again: already done

    def test_search_all_gives_the_fuller_battery_the_bigger_strip(self):
        self.tels = {0: {**AIR, "battery": 90, "battery_min": 18.0}, 1: {**self.tels[1], "battery": 60, "battery_min": 6.0}}
        got = self.go(search_shape("SEARCH ALL 25"))
        flat = geo.Flat(*CENTRE.latlon(0, 0))
        area = [sp._area([flat.metres(*p) for p in out.task.polygon]) for _, out in got]
        self.assertAlmostEqual(area[0] / sum(area), 0.75, delta=0.03)           # minutes left: 18 vs 6

    def test_battery_weights(self):
        w = fleet_tasking.battery_weights
        self.assertEqual(w(self.fleet, {0: {"battery": 80, "battery_min": 16.0}, 1: {"battery": 40, "battery_min": 8.0}}), [16.0, 8.0])
        self.assertEqual(w(self.fleet, {0: {"battery": 80, "battery_min": 16.0}, 1: {"battery": 40}}), [80.0, 40.0])   # % if not all have minutes
        self.assertEqual(w(self.fleet, {0: {"battery": 100}, 1: {"battery": 2}}), [100.0, 20.0])     # a fifth at least
        self.assertIsNone(w(self.fleet, {0: {"battery": 80}, 1: None}))                               # unknown: equal shares
        self.assertIsNone(w(self.fleet, {0: {"battery": 0}, 1: {"battery": 0}}))

    def test_search_all_is_refused_for_someone_not_allowed(self):
        t = fleet_tasking.FleetTasker({"someone-else"}, CENTRE, fleet=self.fleet)
        [(n, out)] = t.handle(search_shape("SEARCH ALL"), "kwaw", self.tels, {}, NOW, self.known)
        self.assertEqual((n, out.ok), (0, False))

    def test_a_drones_own_drawings_are_never_tasks(self):
        for d in self.fleet:
            self.assertEqual(self.go(search_shape("SEARCH plan", uid=d["uid"] + ".search.plan")), [])

    def test_a_goto_marker_sent_to_nobody_goes_to_drone_0(self):
        [(n, out)] = self.go(marker("GOTO 40"))
        self.assertEqual((n, out.ok, out.task.kind, out.height), (0, True, "goto", 40.0))

    def test_send_to_a_drone_contact_goes_to_that_drone(self):
        [(n, out)] = self.go(marker("look here", dest=fleet.drone(1)["callsign"]))
        self.assertEqual((n, out.ok, out.task.via), (1, True, "send-to"))
        self.assertEqual(ET.fromstring(out.reply).find("detail/__chat").get("senderCallsign"), fleet.drone(1)["callsign"])

    def test_chat_by_name(self):
        for words, want, kind in (("drone2 goto me", 1, "goto"), ("drone 2 hold", 1, "hold"), ("x500-2 land", 1, "land"),
                                  ("X500 land", 0, "land"), ("drone land", 0, "land"), ("drone1 rtl", 0, "home")):
            with self.subTest(words):
                t = fleet_tasking.FleetTasker({"kwaw"}, CENTRE, fleet=self.fleet)
                [(n, out)] = t.handle(chat(words), "kwaw", self.tels, {}, NOW, self.known)
                self.assertEqual((n, out.task.kind, out.ok), (want, kind, True))
        [(n, out)] = self.go(chat("drone2 goto me", msg="m2"))
        self.assertEqual((out.task.lat, out.task.lon), self.known["Kwaw"])

    def test_a_message_straight_to_a_drone_is_for_that_drone(self):
        [(n, out)] = self.go(chat("land", to=fleet.drone(1)["uid"]))
        self.assertEqual((n, out.task.kind), (1, "land"))

    def test_people_chatting_is_not_a_task(self):
        self.assertEqual(self.go(chat("all good here")), [])
        self.assertEqual(self.go(chat("see you at the drone shed", msg="m3")), [])

    def test_all_goes_to_every_drone_and_each_answers_for_itself(self):
        for words, kind in (("all land", "land"), ("all rtl", "home"), ("all hold", "hold"), ("drones all come home", "home")):
            with self.subTest(words):
                t = fleet_tasking.FleetTasker({"kwaw"}, CENTRE, fleet=self.fleet)
                done = t.handle(chat(words, msg=words), "kwaw", self.tels, {1: True}, NOW, self.known)
                self.assertEqual([(n, o.task.kind) for n, o in done], [(0, kind), (1, kind)])
                self.assertEqual([o.ok for _, o in done], [True, False])         # a pilot steering drone 2 still wins
                self.assertEqual([ET.fromstring(o.reply).find("detail/__chat/chatgrp").get("uid0") for _, o in done],
                                 [fleet.drone(0)["uid"], fleet.drone(1)["uid"]])

    def test_all_is_not_held_up_by_the_rate_limit_but_still_needs_the_list(self):
        self.go(chat("drone hold", msg="a"))
        done = self.go(chat("all land", msg="b"))
        self.assertTrue(all(o.ok for _, o in done))
        stranger = self.t.handle(chat("all land", msg="c"), "eve", self.tels, {}, NOW, self.known)
        self.assertFalse(any(o.ok for _, o in stranger))
        self.assertEqual(self.go(chat("all land", msg="b")), [])                 # the same event twice is one task

    def test_safety_is_per_drone(self):
        [(n, out)] = self.go(marker("GOTO 40", dest=fleet.drone(1)["callsign"]), steering={1: True})
        self.assertEqual((n, out.ok), (1, False))
        [(n, out)] = self.go(marker("GOTO 40", t=tt.stamp(NOW - 1)), steering={1: True})
        self.assertEqual((n, out.ok), (0, True))

    def test_the_hub_sends_each_task_to_that_drones_cockpit(self):
        with mock.patch.dict(os.environ, TWO):
            p = picture.Picture(50.3, "aberdeen")
        p.tasker = self.t
        p.tel, p.fleet[1].tel = self.tels[0], self.tels[1]
        sent = []
        writer = mock.Mock()
        with mock.patch.object(tt, "execute", side_effect=lambda task, height, base: sent.append((base, task.kind)) or (True, "{}")):
            fresh = tt.stamp(time.time() - 1)          # the hub uses the real clock
            asyncio.run(p.task(chat("x500-2 land", t=fresh), "kwaw", writer))
            asyncio.run(p.task(chat("all hold", msg="h", t=fresh), "kwaw", writer))
        self.assertEqual(sent, [(drones.cockpit(1), "land"), (drones.cockpit(0), "hold"), (drones.cockpit(1), "hold")])
        self.assertEqual(writer.write.call_count, 3)


class SendTask(unittest.TestCase):
    def test_a_task_goes_to_drone_ns_own_cockpit(self):
        sent = {}

        def opener(req, timeout):
            sent.update(url=req.full_url, body=json.loads(req.data), method=req.get_method())
            return io.BytesIO(b"{}")
        ok, said = drones.send_task(1, "/goto", {"lat": 57.1, "lon": -2.1, "alt": 40, "by": "search"}, opener)
        self.assertTrue(ok)
        self.assertEqual((sent["url"], sent["method"]), (f"http://127.0.0.1:{fleet.drone(1)['cockpit_port']}/goto", "POST"))
        self.assertEqual(drones.cockpit(0), "http://127.0.0.1:8091")

    def test_a_refusal_is_reported_not_raised(self):
        def opener(req, timeout):
            raise OSError("connection refused")
        ok, said = drones.send_task(1, "/cmd", {"name": "land"}, opener)
        self.assertFalse(ok)
        self.assertIn("connection refused", said)


if __name__ == "__main__":
    unittest.main()
