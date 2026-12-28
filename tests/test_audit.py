"""Checks for the audit log (audit.py), the role chain (roles.py) and where they hook into steer.py, picture.py,
search_run.py and tak_tasking.py. No simulator, phone or network needed (picture.py's own server runs on a spare port)."""
import asyncio
import contextlib
import http.client
import io
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import audit  # noqa: E402
import roles  # noqa: E402
import search_run as sr  # noqa: E402
import tak_tasking as tt  # noqa: E402

SQUARE = [(35.6800, 139.7600), (35.6800, 139.7610), (35.6808, 139.7610), (35.6808, 139.7600)]


class Logged(unittest.TestCase):
    """A test whose audit log is a fresh file of its own (audit.LOG patched), never the real audit.log."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.log = Path(self.dir.name) / "audit.log"
        patcher = mock.patch.object(audit, "LOG", self.log)
        patcher.start()
        self.addCleanup(patcher.stop)

    def lines(self, kind=None):
        return audit.read(kinds=[kind] if kind else None, path=self.log)


class Record(Logged):
    def test_one_json_line_per_event(self):
        audit.record("command", drone=0, name="land", by="Kwaw")
        audit.record("task", drone=1, sender="ama", ok=False, reason="Refused: too fast")
        first, second = (json.loads(t) for t in self.log.read_text().splitlines())
        self.assertEqual((first["kind"], first["name"], first["by"], first["drone"]), ("command", "land", "Kwaw", 0))
        self.assertTrue(first["time"].endswith("Z"))
        self.assertAlmostEqual(first["t"], time.time(), delta=5)
        self.assertEqual((second["sender"], second["ok"]), ("ama", False))

    def test_values_are_kept_plain_and_short(self):
        line = audit.record("x", text="a" * 5000, nan=float("nan"), obj=object(), track=[(1.0, 2.0)] * 80, t=5, kind="y")
        self.assertEqual(len(line["text"]), audit.LONGEST)
        self.assertIsNone(line["nan"])
        self.assertIsInstance(line["obj"], str)
        self.assertEqual(len(line["track"]), 50)
        self.assertEqual(line["kind"], "x")                 # a field cannot pretend to be the time or the kind
        self.assertNotEqual(line["t"], 5)
        json.loads(self.log.read_text())                     # still one valid line

    def test_nothing_is_written_until_started(self):
        with mock.patch.object(audit, "LOG", None):
            self.assertEqual(audit.record("command", name="land")["name"], "land")
        self.assertFalse(self.log.exists())
        with mock.patch.object(audit, "LOG", None):
            audit.start(self.log)
            audit.record("command", name="hold")
        self.assertEqual(self.lines()[0]["name"], "hold")

    def test_never_raises_and_says_so_once(self):
        err = io.StringIO()
        with mock.patch.object(audit, "LOG", Path(self.dir.name)), mock.patch.object(audit, "_complained", False), \
                contextlib.redirect_stderr(err):          # a folder, not a file: every write fails
            self.assertIsNone(audit.record("command", name="land"))
            self.assertIsNone(audit.record("command", name="hold"))
        self.assertEqual(err.getvalue().count("audit log"), 1)

    def test_many_threads_never_mix_lines(self):
        def write(k):
            for i in range(50):
                audit.record("tick", who=k, i=i, pad="x" * 300)
        threads = [threading.Thread(target=write, args=(k,)) for k in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.lines("tick")), 400)

    def test_read_picks_by_time_and_kind_and_skips_broken_lines(self):
        self.log.write_text("\n".join([json.dumps({"t": 10, "kind": "a"}), "{broken", json.dumps({"t": 20, "kind": "b"}),
                                       json.dumps([1, 2]), json.dumps({"t": 30, "kind": "a"})]) + "\n")
        self.assertEqual([e["t"] for e in audit.read()], [10, 20, 30])
        self.assertEqual([e["t"] for e in audit.read(since=15)], [20, 30])
        self.assertEqual([e["t"] for e in audit.read(kinds=["a"])], [10, 30])
        self.assertEqual([e["t"] for e in audit.read(last=1)], [30])
        self.assertEqual(audit.read(path=Path(self.dir.name) / "none.log"), [])


class FindMarks(Logged):
    def test_marks_are_recorded_whoever_makes_them(self):
        found = SimpleNamespace(drone=1, lat=35.68, lon=139.76, kind="clue")
        hub = SimpleNamespace(mark=lambda n, state, by, now: (found, ["cot"]) if n == 3 else (None, []))
        audit.watch_marks(hub)
        self.assertEqual(hub.mark(3, "confirmed", "kwaw", 1.0), (found, ["cot"]))     # the hub's answer passes through
        self.assertEqual(hub.mark(9, "false", "Cockpit", 1.0), (None, []))           # no such find: nothing recorded
        [line] = self.lines("find")
        self.assertEqual((line["n"], line["state"], line["by"], line["drone"], line["find_kind"]), (3, "confirmed", "kwaw", 1, "clue"))


class Roles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.file = Path(self.dir.name) / "roles.txt"
        self.file.write_text("# the role chain\nkwaw requester approver\nama   requester  # field team\n"
                             "inspector Approver\nnobody pilot\n")
        patcher = mock.patch.object(roles, "ROLES", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reading_the_file(self):
        self.assertEqual(roles.load(), {"kwaw": {"requester", "approver"}, "ama": {"requester"}, "inspector": {"approver"},
                                        "nobody": set()})
        self.assertEqual(roles.requesters(), {"kwaw", "ama"})
        self.assertIsNone(roles.approve_refusal("inspector"))
        self.assertIn("approver", roles.approve_refusal("ama"))
        self.assertIn("approver", roles.approve_refusal(""))

    def test_no_file_changes_nothing(self):
        with mock.patch.object(roles, "ROLES", Path(self.dir.name) / "missing.txt"):
            self.assertIsNone(roles.load())
            self.assertIsNone(roles.requesters())
            self.assertIsNone(roles.approve_refusal("anyone"))
            taskers = Path(self.dir.name) / "taskers.txt"
            taskers.write_text("kwaw\newurabena\n")
            with mock.patch.object(tt, "TASKERS", taskers):
                self.assertEqual(tt.load_taskers(taskers), {"kwaw", "ewurabena"})

    def test_requesters_replace_the_tasking_list(self):
        self.assertEqual(tt.load_taskers(), {"kwaw", "ama"})
        taskers = Path(self.dir.name) / "taskers.txt"           # a list named on purpose (a test) is still read as it is
        taskers.write_text("inspector\n")
        self.assertEqual(tt.load_taskers(taskers), {"inspector"})

    def test_an_approver_only_cannot_task_from_a_phone(self):
        task = tt.Task("hold", "inspector")
        tel = {"armed": True, "in_air": True, "lat": 35.68, "lon": 139.76, "height": 30, "amsl": 70, "battery": 80}
        ok, reason = tt.check(task, tel, False, tt.load_taskers(), None)
        self.assertFalse(ok)
        self.assertIn("tasking list", reason)
        self.assertTrue(tt.check(tt.Task("hold", "ama"), tel, False, tt.load_taskers(), None)[0])


def fake_plan(polygon, height):
    return {"waypoints": [(35.6801, 139.7601), (35.6807, 139.7609)], "lines": [[(35.6801, 139.7601), (35.6807, 139.7609)]],
            "spacing_m": 20, "length_m": 100, "est_minutes": 1.0}


class Approvals(Logged):
    """search_run.post: the operator's name becomes approved_by / ended_by; with roles.txt only an approver approves."""

    def setUp(self):
        super().setUp()
        self.runner = sr.Runner(lambda goal, expected=None: None, lambda goal: None, lambda: 0, drone=1,
                                log=Path(self.dir.name) / "s.log", plan=fake_plan, coverage=lambda *a, **k: None)
        sr.post(self.runner, "/search/request", {"polygon": [list(c) for c in SQUARE], "height": 30, "by": "ama"})
        self.sid = self.runner.current["id"]
        patcher = mock.patch.object(roles, "ROLES", Path(self.dir.name) / "roles.txt")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_without_roles_anyone_at_the_cockpit_approves(self):
        self.assertEqual(sr.post(self.runner, "/search/approve", {"id": self.sid}), {"ok": True, "said": "approved"})
        self.assertEqual(self.runner.current["approved_by"], "cockpit")

    def test_the_operators_name_is_kept(self):
        sr.post(self.runner, "/search/approve", {"id": self.sid, "by": "  Kwaw  "})
        sr.post(self.runner, "/search/stop", {"id": self.sid, "by": "Ama"})
        self.assertEqual((self.runner.current["approved_by"], self.runner.current["ended_by"]), ("Kwaw", "Ama"))
        states = [(e["state"], e["by"], e["approved_by"], e["drone"]) for e in self.lines("search")]
        self.assertEqual(states, [("requested", "ama", None, 1), ("approved", "ama", "Kwaw", 1), ("stopped", "ama", "Kwaw", 1)])

    def test_with_roles_only_an_approver_approves(self):
        (Path(self.dir.name) / "roles.txt").write_text("kwaw requester approver\nama requester\n")
        said = sr.post(self.runner, "/search/approve", {"id": self.sid, "by": "ama"})
        self.assertIn("approver", said["error"])
        self.assertEqual(self.runner.current["state"], sr.PENDING)
        self.assertIn("approver", sr.post(self.runner, "/search/approve", {"id": self.sid})["error"])    # no name given
        self.assertEqual(sr.post(self.runner, "/search/approve", {"id": self.sid, "by": "kwaw"})["ok"], True)
        self.assertEqual(self.runner.current["approved_by"], "kwaw")
        refused = self.lines("search_approve_refused")
        self.assertEqual([(e["by"], e["drone"]) for e in refused], [("ama", 1), ("cockpit", 1)])

    def test_refuse_and_stop_need_no_role(self):
        (Path(self.dir.name) / "roles.txt").write_text("kwaw requester approver\n")
        self.assertEqual(sr.post(self.runner, "/search/refuse", {"id": self.sid, "by": "ama"}), {"ok": True, "said": "refused"})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class PictureHooks(Logged):
    @classmethod
    def setUpClass(cls):
        import picture
        cls.picture_mod = picture
        cls.picture = picture.Picture(geoid=0.0)
        cls.port = free_port()
        picture.serve_listing(cls.picture, cls.port)

    def ask(self, path, host="127.0.0.1:8092", origin=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", path, headers={"Host": host, **({"Origin": origin} if origin else {})})
        r = c.getresponse()
        return r.status, r.getheader("Access-Control-Allow-Origin"), r.read()

    def test_audit_lists_the_last_lines(self):
        for i in range(205):
            audit.record("tick", i=i)
        status, allow, body = self.ask("/audit")
        lines = json.loads(body)["audit"]
        self.assertEqual((status, len(lines), lines[0]["i"], lines[-1]["i"]), (200, 200, 5, 204))
        self.assertIsNone(allow)
        self.assertEqual(self.ask("/audit", origin="http://localhost:8091")[1], "http://localhost:8091")
        self.assertIsNone(self.ask("/audit", origin="http://evil.example")[1])

    def test_audit_is_for_this_mac_only(self):
        self.assertEqual(self.ask("/audit", host="evil.example:8092")[0], 403)

    def test_every_phone_task_decision_is_recorded(self):
        task = tt.Task("goto", "ama", callsign="Ama", said="GOTO 40", via="marker", lat=35.68, lon=139.76)
        refused = tt.Outcome(tt.Task("land", "eve", callsign="Eve", said="land"), False, "Refused: eve is not on the list.", "<reply/>")
        accepted = tt.Outcome(task, True, "Flying there.", "<reply/>", 40.0)
        self.picture.tasker = mock.Mock(handle=mock.Mock(return_value=[(0, refused), (1, accepted)]))
        writer = mock.Mock()
        try:
            with mock.patch.object(tt, "execute", return_value=(True, "{}")):
                asyncio.run(self.picture.task("<event/>", "ama", writer))
        finally:
            self.picture.tasker = None
        got = [(e["drone"], e["sender"], e["callsign"], e["task"], e["ok"], e["reason"]) for e in self.lines("task")]
        self.assertEqual(got, [(0, "eve", "Eve", "land", False, "Refused: eve is not on the list."),
                               (1, "ama", "Ama", "goto", True, "Flying there.")])
        self.assertNotIn("<reply/>", self.log.read_text())

    def test_find_marks_from_the_cockpit_are_recorded(self):
        found = SimpleNamespace(drone=0, lat=35.68, lon=139.76, kind="person")
        hub = SimpleNamespace(mark=lambda n, state, by, now: (found, []))
        audit.watch_marks(hub)
        hub.mark(2, "false", "Cockpit", time.time())
        self.assertEqual(self.lines("find")[0]["by"], "Cockpit")
        self.assertEqual(self.picture.finds.mark.__qualname__, "watch_marks.<locals>.mark")    # picture.Picture wraps its own hub


class SteerHooks(Logged):
    """steer.py's commands, gotos, battery swaps and the sticks, called as the browser and picture.py would."""

    def setUp(self):
        super().setUp()
        import steer
        self.steer = steer
        for name, value in (("command", lambda name: None), ("px4", lambda *a: ""), ("borrow", lambda *a: None)):
            patcher = mock.patch.object(steer, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(steer.state, {"tel": None, "ours": True, "forced": False, "steering": False})
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, path, body, origin="http://localhost:8091"):
        port = self.steer.PORT
        h = self.steer.Handler.__new__(self.steer.Handler)
        data = json.dumps(body).encode()
        h.headers = {"Host": f"127.0.0.1:{port}", "Content-Length": str(len(data)), **({"Origin": origin.replace("8091", str(port))} if origin else {})}
        h.path, h.rfile, h.wfile, h.code = path, io.BytesIO(data), io.BytesIO(), 200
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = h.end_headers = lambda *a: None
        h.do_POST()
        return h.code

    def test_commands_name_who_asked(self):
        self.assertEqual(self.call("/cmd", {"name": "land", "by": "Kwaw"}), 200)
        self.call("/cmd", {"name": "hold"})
        self.call("/cmd", {"name": "home"}, origin=None)        # picture.py: a phone's task, recorded there by name
        got = [(e["name"], e["by"], e["drone"]) for e in self.lines("command")]
        self.assertEqual(got, [("land", "Kwaw", self.steer.ME["n"]), ("hold", "cockpit", self.steer.ME["n"]),
                               ("home", "phone (picture.py)", self.steer.ME["n"])])

    def test_gotos_and_their_refusals(self):
        self.assertEqual(self.call("/goto", {"lat": 35.68, "lon": 139.76, "alt": 40, "by": "ama"}, origin=None), 409)
        [line] = self.lines("goto_refused")
        self.assertEqual((line["by"], line["reason"], line["alt"]), ("ama", "the drone is not flying", 40.0))
        tel = {"armed": True, "in_air": True, "amsl": 50.0, "height": 30.0, "lat": 35.68, "lon": 139.76}
        with mock.patch.dict(self.steer.state, {"tel": tel}), mock.patch.object(self.steer, "goto_refusal", return_value=None):
            self.assertEqual(self.call("/goto", {"lat": 35.68, "lon": 139.76, "alt": 40, "by": "ama"}, origin=None), 200)
        self.assertEqual(self.lines("goto")[0]["by"], "ama")

    def test_battery_swaps(self):
        with mock.patch.object(self.steer.pack, "swap"):
            self.assertEqual(self.call("/cmd", {"name": "battery", "by": "Kwaw"}), 200)
        self.assertEqual(self.lines("battery_swap")[0]["by"], "Kwaw")
        self.assertEqual(self.lines("command"), [])

    def test_the_sticks_once_per_take_over(self):
        with mock.patch.object(self.steer.time, "sleep"), mock.patch.dict(self.steer.turn, {"n": 7, "taking": True}):
            self.steer.take_control(7)
            self.steer.take_control(6)                         # a newer command came first: no take-over, no line
        self.assertEqual(len(self.lines("sticks")), 1)


if __name__ == "__main__":
    unittest.main()
