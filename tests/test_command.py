"""command.py and launcher.py: the command view's actions, searches drawn on its map, and launching a drone. No
simulator: the drones' cockpits are a fake opener that answers like steer.py."""
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import command  # noqa: E402
import fleet  # noqa: E402
import launcher  # noqa: E402

SQUARE = [[35.6812, 139.7572], [35.6812, 139.7587], [35.6802, 139.7587], [35.6802, 139.7572]]


class Cockpits:
    """Fake steer.py cockpits on 127.0.0.1:<port>: /status, /search/request, /search/approve, /cmd, /goto, /mode."""

    def __init__(self, drones):
        self.drones = drones           # n -> {"auto": bool, "tel": {...}}
        self.asked = []

    def __call__(self, req, timeout=None):
        url = req if isinstance(req, str) else req.full_url
        body = json.loads(req.data) if not isinstance(req, str) and req.data else None
        port = int(url.split(":")[2].split("/")[0])
        n = next(d["n"] for d in fleet.DRONES_ALL if d["cockpit_port"] == port)
        path = "/" + url.split("/", 3)[3]
        self.asked.append((n, path, body))
        me = self.drones[n]
        if path == "/status":
            answer = {"tel": me["tel"], "auto": me["auto"], "steering": False, "last": ""}
        elif path == "/search/request":
            answer = {"error": "it is set to MANUAL"} if not me["auto"] else {"ok": True, "search": {"id": f"s{n}"}}
        elif path == "/search/approve":
            answer = {"ok": True}
        elif path == "/cmd" and body["name"] == "takeoff":
            me["tel"] = {**me["tel"], "in_air": True, "height": 10}
            answer = {}
        else:
            answer = {}
        return io.BytesIO(json.dumps(answer).encode())


fleet.DRONES_ALL = [fleet.drone(n) for n in range(fleet.MAX)]


def tel(battery=90, in_air=True):
    return {"lat": 35.68, "lon": 139.758, "height": 20 if in_air else 0, "in_air": in_air, "battery": battery}


class Search(unittest.TestCase):
    def mission(self, cockpits):
        return command.Mission(opener=cockpits, sleep=lambda s: None)

    def test_one_drone_gets_the_whole_area_asked_and_approved(self):
        c = Cockpits({0: {"auto": True, "tel": tel()}, 1: {"auto": True, "tel": tel()}})
        with unittest.mock.patch.dict(os.environ, {"DRONES": "2"}):
            ok, said = self.mission(c).start({"polygon": SQUARE, "drones": [1], "by": "Kwaw"}, wait=True)
        self.assertTrue(ok, said)
        asked = [(n, p) for n, p, _ in c.asked if p != "/status"]
        self.assertEqual(asked, [(1, "/search/request"), (1, "/search/approve")])
        self.assertEqual([b for n, p, b in c.asked if p == "/search/approve"][0]["by"], "Kwaw")

    def test_all_splits_into_strips_and_grounded_drones_take_off_first(self):
        c = Cockpits({0: {"auto": True, "tel": tel()}, 1: {"auto": True, "tel": tel(in_air=False)}})
        m = self.mission(c)
        with unittest.mock.patch.dict(os.environ, {"DRONES": "2"}):
            ok, said = m.start({"polygon": SQUARE, "drones": "all"}, wait=True)
        self.assertTrue(ok, said)
        paths = [(n, p) for n, p, _ in c.asked if p != "/status"]
        self.assertEqual(paths[0], (1, "/cmd"))                                    # drone 1 takes off first
        requests = [b for n, p, b in c.asked if p == "/search/request"]
        self.assertEqual(len(requests), 2)
        self.assertNotEqual(requests[0]["polygon"], requests[1]["polygon"])       # one strip each
        self.assertEqual([r["transit_offset_m"] for r in requests], [0.0, 5.0])  # different hop heights
        self.assertEqual(m.status()["state"], "done")

    def test_a_manual_drone_is_refused_and_all_leaves_it_out(self):
        c = Cockpits({0: {"auto": True, "tel": tel()}, 1: {"auto": False, "tel": tel()}})
        with unittest.mock.patch.dict(os.environ, {"DRONES": "2"}):
            ok, said = self.mission(c).start({"polygon": SQUARE, "drones": [1]})
            self.assertFalse(ok)
            self.assertIn("MANUAL", said)
            c2 = Cockpits({0: {"auto": True, "tel": tel()}, 1: {"auto": False, "tel": tel()}})
            ok, _ = self.mission(c2).start({"polygon": SQUARE, "drones": "all"}, wait=True)
        self.assertTrue(ok)
        self.assertEqual({n for n, p, _ in c2.asked if p == "/search/request"}, {0})

    def test_bad_areas_are_refused(self):
        c = Cockpits({0: {"auto": True, "tel": tel()}})
        self.assertFalse(self.mission(c).start({"polygon": SQUARE[:2], "drones": [0]})[0])
        self.assertFalse(self.mission(c).start({"polygon": SQUARE, "drones": [7]})[0])


class Act(unittest.TestCase):
    def test_goto_and_modes_go_to_that_drones_cockpit(self):
        c = Cockpits({0: {"auto": True, "tel": tel()}})
        self.assertTrue(command.act({"drone": 0, "do": "goto", "lat": 35.68, "lon": 139.75, "alt": 25}, opener=c)[0])
        self.assertTrue(command.act({"drone": 0, "do": "manual"}, opener=c)[0])
        self.assertEqual([(p, b.get("alt"), b.get("auto")) for _, p, b in c.asked],
                         [("/goto", 25.0, None), ("/mode", None, False)])

    def test_unknown_actions_and_drones_are_refused(self):
        c = Cockpits({0: {"auto": True, "tel": tel()}})
        self.assertFalse(command.act({"drone": 0, "do": "selfdestruct"}, opener=c)[0])
        self.assertFalse(command.act({"drone": 3, "do": "hold"}, opener=c)[0])
        self.assertFalse(command.act({"drone": 0, "do": "goto"}, opener=c)[0])
        self.assertEqual(c.asked, [])


class Launch(unittest.TestCase):
    def test_a_launch_starts_the_drone_then_its_cockpit_and_raises_the_count(self):
        runs, popens, counts = [], [], []
        ok_run = lambda args, **kw: (runs.append(args), unittest.mock.Mock(returncode=0, stdout="", stderr=""))[1]   # noqa: E731
        lnch = launcher.Launcher(run=ok_run, popen=lambda args, **kw: popens.append((args, kw["env"]["DRONE"])),
                                 count=lambda: 2, set_count=counts.append)
        with unittest.mock.patch.dict(os.environ, {}, clear=False), unittest.mock.patch.object(launcher, "HERE", Path(tempfile.mkdtemp())):
            (launcher.HERE / "start_drone.sh").write_text("")
            ok, said = lnch.launch(wait=True)
        self.assertTrue(ok, said)
        self.assertEqual(runs[0], ["./start_drone.sh", "2"])
        self.assertEqual(counts, [3])
        self.assertEqual(popens[0][1], "2")
        self.assertEqual(lnch.status()["state"], launcher.READY)

    def test_no_more_than_the_mac_can_fly(self):
        lnch = launcher.Launcher(count=lambda: fleet.MAX)
        self.assertFalse(lnch.launch()[0])

    def test_a_failed_start_says_so_and_keeps_the_count(self):
        counts = []
        bad = lambda args, **kw: unittest.mock.Mock(returncode=1, stdout="drone 2 did not get ready", stderr="")   # noqa: E731
        lnch = launcher.Launcher(run=bad, popen=lambda *a, **k: None, count=lambda: 2, set_count=counts.append)
        with unittest.mock.patch.object(launcher, "HERE", Path(tempfile.mkdtemp())):
            (launcher.HERE / "start_drone.sh").write_text("")
            lnch.launch(wait=True)
        self.assertEqual(lnch.status()["state"], launcher.FAILED)
        self.assertEqual(counts, [])


class Count(unittest.TestCase):
    def test_the_count_file_raises_the_count_but_never_past_max(self):
        f = Path(tempfile.mkdtemp()) / "fleet_count.txt"
        with unittest.mock.patch.object(fleet, "COUNT_FILE", f), unittest.mock.patch.object(fleet, "READ_COUNT_FILE", True), \
                unittest.mock.patch.dict(os.environ, {"DRONES": "2"}):
            self.assertEqual(fleet.count(), 2)
            fleet.set_count(3)
            self.assertEqual(fleet.count(), 3)
            f.write_text("9")
            self.assertEqual(fleet.count(), fleet.MAX)


if __name__ == "__main__":
    unittest.main()
