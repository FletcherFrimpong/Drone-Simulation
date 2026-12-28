"""Checks for the flight records (flightlog.py): the Tracker steer.py feeds, building flights from the audit log, the
printable record and the command line. No simulator or network needed."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import audit  # noqa: E402
import flightlog  # noqa: E402
import geo  # noqa: E402

FLAT = geo.Flat(35.68, 139.76)
T0 = 1766800000.0


def tel(east=0.0, north=0.0, height=0.0, armed=True, in_air=True, battery=90):
    lat, lon = FLAT.latlon(east, north)
    return {"lat": lat, "lon": lon, "height": height, "armed": armed, "in_air": in_air, "battery": battery, "mode": "HOLD"}


class Tracking(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.t = flightlog.Tracker(0, "tokyo", record=lambda kind, **f: self.lines.append({"kind": kind, **f}))

    def fly(self):
        """On the ground, take off, climb to 40 m, fly 300 m east, come back down and land."""
        self.t.update(tel(armed=False, in_air=False), T0)
        self.t.update(tel(armed=True, in_air=False), T0 + 1)
        self.t.update(tel(height=1, battery=90), T0 + 2)
        for i in range(1, 31):
            self.t.update(tel(east=i * 10, height=min(40, i * 4), battery=90 - i // 3), T0 + 2 + i)
        self.t.update(tel(east=300, height=0.1, in_air=False, battery=79), T0 + 40)
        self.t.update(tel(east=300, height=0.1, in_air=False, battery=79), T0 + 42)    # not settled yet
        self.t.update(tel(east=300.2, height=0.1, in_air=False, battery=79), T0 + 43.5)

    def test_one_take_off_and_one_landing_with_the_figures(self):
        self.fly()
        self.assertEqual([x["kind"] for x in self.lines], ["takeoff", "landing"])
        off, down = self.lines
        self.assertEqual((off["drone"], off["place"], off["battery"]), (0, "tokyo", 90))
        self.assertEqual(down["duration_s"], 41.5)
        self.assertEqual(down["max_height_m"], 40)
        self.assertAlmostEqual(down["distance_m"], 300, delta=1)      # the 0.2 m shuffle on the ground is not distance
        self.assertAlmostEqual(down["max_from_takeoff_m"], 300, delta=1)
        self.assertEqual((down["battery_start"], down["battery_end"], down["battery_used"]), (90, 79, 11))
        self.assertLessEqual(len(down["track"]), flightlog.TRACK_MOST)
        self.assertEqual(down["track"][0][2], T0 + 2)
        self.assertEqual(down["track"][-1][2], T0 + 43.5)

    def test_disarming_lands_at_once(self):
        self.t.update(tel(height=5), T0)
        self.t.update(tel(height=0, armed=False, in_air=False), T0 + 10)
        self.assertEqual([x["kind"] for x in self.lines], ["takeoff", "landing"])
        self.assertFalse(self.lines[1]["armed"])

    def test_a_bounce_is_not_a_landing_and_a_lost_link_keeps_the_flight(self):
        self.t.update(tel(height=5), T0)
        self.t.update(tel(height=0.2, in_air=False), T0 + 1)
        self.t.update(None, T0 + 2)
        self.t.update(tel(height=5), T0 + 3)
        self.assertEqual([x["kind"] for x in self.lines], ["takeoff"])

    def test_a_long_flight_track_is_thinned(self):
        for i in range(400):
            self.t.update(tel(east=i, height=20), T0 + i * 20)
        self.t.update(tel(east=400, armed=False, in_air=False), T0 + 9000)
        track = self.lines[-1]["track"]
        self.assertEqual(len(track), flightlog.TRACK_MOST)
        self.assertEqual((track[0][2], track[-1][2]), (T0, T0 + 9000))

    def test_never_raises(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.t.update({"lat": "x", "lon": 1, "armed": True, "in_air": True}, T0)
            self.t.update(tel(), T0 + 1)
            self.t.update({"lat": "nonsense", "lon": None}, T0 + 2)
        self.assertIn("flight log", err.getvalue())


def ev(t, kind, **f):
    return {"t": T0 + t, "time": "", "kind": kind, **f}


LOG = [
    ev(0, "command", drone=0, name="takeoff", by="Kwaw"),
    ev(5, "takeoff", drone=0, place="tokyo", lat=35.68, lon=139.76, battery=95),
    ev(6, "takeoff", drone=1, place="tokyo", lat=35.681, lon=139.761, battery=99),
    ev(20, "task", drone=0, sender="ama", callsign="Ama", task="goto", said="GOTO 40", ok=True, reason="Flying there."),
    ev(21, "task", drone=0, sender="eve", callsign="Eve", task="land", said="land", ok=False, reason="Refused: not on the list."),
    ev(22, "goto", drone=0, by="ama", lat=35.681, lon=139.761, alt=40.0),
    ev(30, "search", drone=0, id="s1", name="SEARCH 30", by="ama", approved_by=None, state="requested", covered=0),
    ev(40, "search", drone=0, id="s1", name="SEARCH 30", by="ama", approved_by="Kwaw", state="approved", covered=0),
    ev(200, "search", drone=0, id="s1", name="SEARCH 30", by="ama", approved_by="Kwaw", state="done", covered=0.93, reason="93% covered"),
    ev(210, "find", drone=0, n=2, state="confirmed", by="ama", lat=35.6805, lon=139.7605, find_kind="person"),
    ev(220, "find", drone=1, n=3, state="false", by="Cockpit", lat=35.6806, lon=139.7606),
    ev(230, "sticks", drone=0),
    ev(300, "landing", drone=0, place="tokyo", started=T0 + 5, duration_s=295, max_height_m=41.2, distance_m=1234.5,
       max_from_takeoff_m=400.1, battery_start=95, battery_end=60, battery_used=35, lat=35.6801, lon=139.7601,
       track=[[35.68, 139.76, T0 + 5], [35.6801, 139.7601, T0 + 300]]),
    ev(310, "battery_swap", drone=0, by="Kwaw"),
    ev(400, "takeoff", drone=0, place="tokyo", lat=35.68, lon=139.76, battery=100),
    ev(450, "command", drone=0, name="land", by="Kwaw"),
]


class Building(unittest.TestCase):
    def test_flights_from_the_log(self):
        flights = flightlog.build(LOG, finds=[{"n": 2, "drone": 0, "first_seen": T0 + 100, "state": "confirmed", "lat": 1, "lon": 2},
                                              {"n": 5, "drone": 0, "first_seen": T0 + 150, "state": "possible", "kind": "clue",
                                               "lat": 35.68, "lon": 139.76},
                                              {"n": 6, "drone": 0, "first_seen": T0 + 900, "state": "possible"}])
        first, other, second = flights
        self.assertEqual((first["drone"], first["number"], first["landed"]), (0, 1, True))
        self.assertTrue(first["name"].endswith("_drone0_1"))
        self.assertEqual((first["duration_s"], first["max_height_m"], first["distance_m"], first["battery_used"]), (295, 41.2, 1234.5, 35))
        self.assertEqual(first["tasked_by"], ["Kwaw", "ama"])              # eve's refused task does not count
        self.assertEqual([a["kind"] for a in first["asked"]], ["command", "task", "task", "goto", "sticks"])
        self.assertEqual(first["asked"][0]["name"], "takeoff")             # pressed just before it left the ground
        [search] = first["searches"]
        self.assertEqual((search["requested_by"], search["approved_by"], search["state"], search["covered"]), ("ama", "Kwaw", "done", 0.93))
        self.assertEqual([(x["n"], x["state"], x.get("marked_by")) for x in first["finds"]], [(2, "confirmed", "ama"), (5, "possible", None)])
        self.assertEqual((other["drone"], other["landed"], other["finds"][0]["n"]), (1, False, 3))   # drone 1 never landed
        self.assertEqual((second["number"], second["landed"], second["end"]), (2, False, None))
        self.assertEqual([a["name"] for a in second["asked"]], ["land"])
        self.assertEqual([x["n"] for x in second["finds"]], [6])

    def test_a_take_off_with_no_landing_before_the_next(self):
        log = [ev(0, "takeoff", drone=0), ev(100, "takeoff", drone=0), ev(200, "landing", drone=0, duration_s=100, started=T0 + 100)]
        a, b = flightlog.build(log)
        self.assertEqual((a["landed"], b["landed"], b["duration_s"]), (False, True, 100))

    def test_a_landing_whose_take_off_was_lost(self):
        [f] = flightlog.build([ev(500, "landing", drone=2, started=T0 + 100, duration_s=400)])
        self.assertEqual((f["start"], f["drone"], f["duration_s"]), (T0 + 100, 2, 400))


class Record(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.out = Path(self.dir.name)

    def test_the_printable_record(self):
        text = flightlog.markdown(flightlog.build(LOG)[0])
        for words in ("# Flight record", "4 min 55 s", "41 m above take-off", "1234 m", "95% to 60% (used 35%)",
                      "Tasked by | Kwaw, ama", "phone task from ama (Ama): GOTO 40 -> accepted", "goto from ama: 40.0 m up",
                      "the sticks took over", "SEARCH 30 (s1): asked by ama, approved by Kwaw, done", "approved by Kwaw, done, 93% covered\n",
                      "#2 person", "confirmed (by ama)", "## Pre-flight risk assessment", "Weather: wind and gusts",
                      "Hazards", "Airspace checked", "Remote pilot signature"):
            self.assertIn(words, text)
        open_ = flightlog.markdown(flightlog.build(LOG)[-1])
        self.assertIn("no landing recorded", open_)

    def test_writing_keeps_a_record_edited_by_hand(self):
        flights = flightlog.build(LOG)
        done = flightlog.write(flights, self.out)
        self.assertEqual({said for _, said in done}, {"written"})
        name = flights[0]["name"]
        self.assertEqual(json.loads((self.out / f"{name}.json").read_text())["max_height_m"], 41.2)
        md = self.out / f"{name}.md"
        md.write_text(md.read_text().replace("| Weather: temperature | |", "| Weather: temperature | 4 C |"))
        self.assertIn((name, "kept (edited by hand)"), flightlog.write(flights, self.out))
        self.assertIn("4 C", md.read_text())
        self.assertIn((name, "kept (edited by hand)"), flightlog.write(flights, self.out))     # and stays kept
        open_name = flights[-1]["name"]
        self.assertIn((open_name, "written"), flightlog.write(flights, self.out))           # an untouched one is rewritten

    def test_the_command_line(self):
        log = self.out / "audit.log"
        log.write_text("".join(json.dumps(e) + "\n" for e in LOG))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            flightlog.main(["build", "--audit", str(log), "--out", str(self.out / "flights"), "--no-finds"])
        self.assertIn("3 flight(s)", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            flightlog.main(["list", "--out", str(self.out / "flights")])
        listed = out.getvalue().splitlines()
        self.assertEqual(len(listed), 3)
        self.assertIn("tasked by Kwaw, ama", listed[0])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            flightlog.main(["list", "--out", str(self.out / "none")])
        self.assertIn("no flights", out.getvalue())

    def test_finds_from_picture_or_nothing(self):
        with mock.patch.object(flightlog.urllib.request, "urlopen", side_effect=OSError("down")):
            self.assertIsNone(flightlog.fetch_finds())

    def test_steer_feeds_its_tracker(self):
        import steer
        self.assertIsInstance(steer.FLIGHT, flightlog.Tracker)
        self.assertIs(steer.FLIGHT.record, audit.record)


if __name__ == "__main__":
    unittest.main()
