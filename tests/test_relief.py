"""Checks for the relief handoff (relief.py): which drone may take over a search that ended for low battery, that it
is only ever asked (never approved), never asked twice, and what the phones hear. No simulator or network needed.

    .venv/bin/python -m unittest discover tests
"""
import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))
import relief  # noqa: E402

NOW = 1798300000.0
UP = {"armed": True, "in_air": True, "mode": "HOLD", "battery": 80, "lat": 57.1553, "lon": -2.078}
LEFT = [(57.1554, -2.078), (57.1554, -2.077), (57.1556, -2.077), (57.1556, -2.078)]


def ended(state="FAILED", sid="s1", remaining=LEFT, lanes=2, at=NOW - 5):
    return {"id": sid, "state": state, "name": "SEARCH 40", "polygon": [(57.155, -2.079), (57.155, -2.076), (57.156, -2.076)],
            "height": 40.0, "reply_to": "PHONE", "callsign": "Kwaw", "remaining": list(remaining),
            "remaining_lanes": lanes, "times": {"ended": at}}


def fleet_now(low="ended", others=None):
    """Drone 0 with a search ended for low battery; drones 1.. as given ({n: (tel, search, steering)})."""
    out = {0: {"tel": {**UP, "battery": 14, "mode": "RETURN"}, "steering": False, "search": ended() if low == "ended" else low, "callsign": "X500"}}
    for n, (tel, search, steering) in (others or {1: (UP, None, False)}).items():
        out[n] = {"tel": tel, "steering": steering, "search": search, "callsign": f"X500-{n + 1}"}
    return out


class Eligible(unittest.TestCase):
    def test_who_may_take_over(self):
        self.assertIsNone(relief.free(UP, None))
        self.assertIsNone(relief.free(UP, {"state": "DONE"}))
        self.assertIsNone(relief.free({**UP, "battery": 50}, None))
        for tel, search, steering, why in (
                ({**UP, "in_air": False}, None, False, "not flying"),
                ({**UP, "armed": False}, None, False, "not flying"),
                ({**UP, "mode": "RETURN"}, None, False, "return"),
                ({**UP, "mode": "LAND"}, None, False, "land"),
                (UP, None, True, "pilot"),
                (UP, {"state": "PENDING"}, False, "search of its own"),
                (UP, {"state": "FLYING"}, False, "search of its own"),
                ({**UP, "battery": 49}, None, False, "battery"),
                ({**UP, "battery": None}, None, False, "battery"),
                (None, None, False, "not flying")):
            self.assertIn(why, relief.free(tel, search, steering))


class Decide(unittest.TestCase):
    def test_a_free_drone_is_asked_once(self):
        r = relief.Relief()
        [(kind, frm, to, s)] = r.decide(fleet_now(), NOW)
        self.assertEqual((kind, frm, to, s["id"]), ("ask", 0, 1, "s1"))
        self.assertEqual(r.decide(fleet_now(), NOW + 3), [])                 # the next look: already handed over

    def test_the_fullest_free_drone_is_chosen(self):
        others = {1: (UP, None, False), 2: ({**UP, "battery": 95}, None, False), 3: ({**UP, "battery": 99}, {"state": "FLYING"}, False)}
        [(_, _, to, _)] = relief.Relief().decide(fleet_now(others=others), NOW)
        self.assertEqual(to, 2)

    def test_two_searches_never_go_to_the_same_drone(self):
        both = fleet_now(others={1: ({**UP, "battery": 10, "mode": "RETURN"}, ended(sid="s2"), False), 2: (UP, None, False)})
        got = relief.Relief().decide(both, NOW)
        self.assertEqual([(k, frm, to) for k, frm, to, _ in got], [("ask", 0, 2), ("none", 1, None)])

    def test_no_drone_free_is_said_once_then_a_drone_that_frees_up_gets_it(self):
        r = relief.Relief()
        busy = fleet_now(others={1: ({**UP, "battery": 30}, None, False)})
        self.assertEqual([k for k, *_ in r.decide(busy, NOW)], ["none"])
        self.assertEqual(r.decide(busy, NOW + 3), [])
        [(kind, _, to, _)] = r.decide(fleet_now(), NOW + 6)
        self.assertEqual((kind, to), ("ask", 1))

    def test_only_searches_that_ended_with_lanes_left(self):
        r = relief.Relief()
        for s in (ended(state="DONE"), ended(state="FLYING"), ended(remaining=[]), ended(state="REFUSED"), None):
            self.assertEqual(r.decide(fleet_now(low=s), NOW), [])

    def test_an_old_ending_is_let_be(self):
        self.assertEqual(relief.Relief().decide(fleet_now(low=ended(at=NOW - relief.WAIT - 1)), NOW), [])


class Asking(unittest.TestCase):
    def test_the_request_is_the_rest_of_the_search_and_waits_for_approve(self):
        body = relief.Relief.body(ended())
        self.assertEqual(body["waypoints"], [list(p) for p in LEFT])
        self.assertEqual((body["height"], body["by"], body["name"]), (40.0, "relief", "RELIEF SEARCH 40"))
        self.assertNotIn("approve", json.dumps(body).lower())
        self.assertLess(len(json.dumps(relief.Relief.body(ended(remaining=LEFT * 250)))), 65536)   # fits steer.py's limit

    def test_the_cockpits_answer(self):
        with mock.patch("drones.send_task", return_value=(True, '{"ok": true, "search": {"state": "PEND')):
            self.assertEqual(relief.request(1, {}), (True, ""))
        with mock.patch("drones.send_task", return_value=(True, '{"error": "a search is already flying"}')):
            self.assertEqual(relief.request(1, {}), (False, "a search is already flying"))
        with mock.patch("drones.send_task", return_value=(False, "not answering")):
            self.assertEqual(relief.request(1, {}), (False, "not answering"))

    def test_what_the_phones_hear(self):
        m = relief.Relief.message
        self.assertEqual(m("ask", "X500", "X500-2", ended(lanes=3)), "X500-2 can take over X500's remaining 3 lanes: approve in its cockpit")
        self.assertIn("could not", m("ask", "X500", "X500-2", ended(lanes=1), "busy"))
        self.assertIn("1 lane unsearched and no drone is free", m("none", "X500", None, ended(lanes=1)))

    def test_watch_asks_one_drone_and_tells_everyone(self):
        said, asked = [], []
        searches = {"http://127.0.0.1:8091": {"search": ended(at=time.time())}, "http://127.0.0.1:8101": {"search": None}}
        status = {0: {"tel": {**UP, "battery": 14, "mode": "RETURN"}}, 1: {"tel": UP}}
        fleet = [{"n": 0, "callsign": "X500 (sim)"}, {"n": 1, "callsign": "X500-2 (sim)"}]

        async def say(text):
            said.append(text)

        async def run():
            with mock.patch("drones.enabled", return_value=fleet), \
                 mock.patch("drones.cockpit", side_effect=lambda n: ("http://127.0.0.1:8091", "http://127.0.0.1:8101")[n]), \
                 mock.patch.object(relief, "EVERY", 0):
                task = asyncio.ensure_future(relief.Relief().watch(say, status=status.get, fetch=searches.get,
                                                                   ask=lambda n, body: asked.append((n, body)) or (True, "")))
                await asyncio.sleep(0.3)                                    # several looks
                task.cancel()
        with mock.patch("builtins.print"):
            asyncio.run(run())
        self.assertEqual([n for n, _ in asked], [1])                         # asked once, however many looks
        self.assertEqual(said, ["X500-2 can take over X500's remaining 2 lanes: approve in its cockpit"])


if __name__ == "__main__":
    unittest.main()
