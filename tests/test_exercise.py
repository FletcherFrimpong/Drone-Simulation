"""Checks for the training package: exercise.py (scenarios, scoring, recording, replay) and the optional seed, outline
and spots in people.py / people_spawn.py. Small made-up places; no simulator, picture.py or internet needed.

    .venv/bin/python -m unittest discover tests
"""
import copy
import io
import json
import math
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np
from shapely.geometry import Point, Polygon

sys.path.insert(0, str(Path(__file__).parent.parent))
import exercise  # noqa: E402
import geo  # noqa: E402
import ground  # noqa: E402
import people  # noqa: E402
import people_spawn  # noqa: E402

FLAT = geo.Flat(57.0, -2.0)
START = 1798400000.0


def ll(e, n):
    return list(FLAT.latlon(e, n))


def scenario(**change):
    s = {"place": "fake", "title": "Test", "time_limit_min": 30,
         "brief": {"last_seen": dict(zip(("lat", "lon"), ll(0, 0))), "description": "someone in red",
                   "area": [ll(-100, -100), ll(100, -100), ll(100, 100), ll(-100, 100)]},
         "people": {"seed": "s1", "count": 2}}
    s.update(change)
    return s


def person(pid, e, n):
    lat, lon = FLAT.latlon(e, n)
    return {"id": pid, "kind": "standing_person", "pose": "standing", "lat": lat, "lon": lon}


def find(n, e, nn, state, after_s, kind="person"):
    lat, lon = FLAT.latlon(e, nn)
    return {"n": n, "lat": lat, "lon": lon, "state": state, "kind": kind, "label": "person", "drone": 0,
            "first_seen": START + after_s, "last_seen": START + after_s + 5}


class Scenarios(unittest.TestCase):
    def test_the_shipped_scenarios_are_valid(self):
        names = exercise.names()
        self.assertGreaterEqual(sum(n.startswith("tokyo") for n in names), 3)
        self.assertGreaterEqual(sum(n.startswith("aberdeen") for n in names), 1)
        for name in names:
            s = exercise.load(name, built=False)
            self.assertIn(s["place"], ("tokyo", "aberdeen"))

    def test_a_good_scenario_passes(self):
        self.assertEqual(exercise.validate(scenario(), "ok_one")["title"], "Test")
        spots = scenario(people={"spots": [{"lat": 57.0, "lon": -2.0, "kind": "casual_female", "pose": "sitting"}]})
        exercise.validate(spots, "ok_two")

    def test_every_problem_is_listed_at_once(self):
        bad = scenario(time_limit_min=0, scoring={"bonus": 5, "found": -1},
                       people={"seed": "x", "count": 0, "spots": []})
        bad["brief"]["area"] = [ll(0, 0), ll(1, 0)]
        with self.assertRaises(exercise.ScenarioError) as e:
            exercise.validate(bad, "bad")
        for words in ("not both", "time_limit_min", "scoring.bonus", "scoring.found", "brief.area"):
            self.assertIn(words, str(e.exception))

    def test_bad_people_and_shapes(self):
        cases = [
            scenario(people={"seed": "x", "count": 13}),
            scenario(people={"seed": True, "count": 2}),
            scenario(people={"spots": [{"lat": 91, "lon": 0}]}),
            scenario(people={"spots": [{"lat": 57, "lon": -2, "kind": "robot"}]}),
            scenario(people={"spots": [{"lat": 57, "lon": -2, "pose": "flying"}]}),
            scenario(place="../etc"),
            scenario(title=" "),
        ]
        bow = scenario()
        bow["brief"]["area"] = [ll(0, 0), ll(100, 100), ll(100, 0), ll(0, 100)]       # its edges cross
        cases.append(bow)
        for s in cases:
            with self.assertRaises(exercise.ScenarioError):
                exercise.validate(s, "bad")
        with self.assertRaises(exercise.ScenarioError):
            exercise.validate(scenario(), "Bad Name")

    def test_load_missing_broken_and_unbuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "broken.json").write_text("{")
            (Path(tmp) / "good.json").write_text(json.dumps(scenario()))
            for name, words in (("nothing", "no scenario"), ("broken", "not valid JSON"), ("../x", "not a scenario")):
                with self.assertRaises(exercise.ScenarioError) as e:
                    exercise.load(name, tmp)
                self.assertIn(words, str(e.exception))
            with mock.patch.object(exercise.geo, "PLACES", Path(tmp)):
                with self.assertRaises(exercise.ScenarioError) as e:
                    exercise.load("good", tmp)
                self.assertIn("not been built", str(e.exception))
                (Path(tmp) / "fake.json").write_text("{}")
                self.assertEqual(exercise.load("good", tmp)["place"], "fake")


class Scoring(unittest.TestCase):
    hidden = [person("person_1", 0, 50), person("person_2", 80, -60), person("person_3", -70, -70)]

    def score(self, finds, searches=(), **change):
        return exercise.score(self.hidden, finds, list(searches), scenario(**change), START, START + 3600)

    def test_found_within_ten_metres_with_time_and_points(self):
        r = self.score([find(1, 0, 58, "confirmed", 600), find(2, 80, -71, "confirmed", 900)])
        p1, p2, p3 = r["people"]
        self.assertTrue(p1["found"])
        self.assertEqual((p1["find"], p1["after_s"], p1["off_m"]), (1, 600.0, 8.0))
        self.assertFalse(p2["found"])                       # 11 m off: not this person
        self.assertEqual(r["false_alarms"], [2])            # and nobody else is there either
        self.assertFalse(p3["found"])
        self.assertEqual(r["found"], 1)
        # 100 for the find less 1 a minute for 10 minutes, less 25 for the false alarm; no search, no coverage points
        self.assertAlmostEqual(r["points"], 100 - 10 - 25)
        self.assertEqual(r["max_points"], 3 * 100 + 50)

    def test_weights_from_the_scenario_and_never_below_nothing_for_a_slow_find(self):
        r = self.score([find(1, 0, 50, "confirmed", 600)], scoring={"found": 10, "per_minute": 2})
        self.assertEqual(r["points"], 0)                    # 10 - 2 x 10 minutes: not negative

    def test_late_dismissed_unconfirmed_duplicates_and_clues(self):
        r = self.score([
            find(1, 0, 50, "confirmed", 31 * 60),            # after the 30 minutes
            find(2, 80, -60, "false", 100),                  # a real person called a false alarm
            find(3, -70, -70, "possible", 200),              # seen, never looked at
            find(4, -71, -70, "possible", 300),
            find(5, 0, 0, "possible", 50, kind="clue"),
            find(6, 0, 50, "confirmed", -10),                # from before the start: left out
        ])
        p1, p2, p3 = r["people"]
        self.assertTrue(p1["late"] and not p1["found"])
        self.assertEqual(r["dismissed"], ["person_2"])
        self.assertIn("#3, #4", p3["note"])
        self.assertEqual((r["clues"], r["unconfirmed"], r["ignored_before_start"]), (1, 2, 1))
        self.assertAlmostEqual(r["points"], -50)
        both = self.score([find(1, 0, 50, "confirmed", 60), find(2, 1, 51, "confirmed", 120)])
        self.assertEqual(both["false_alarms"], [])
        self.assertIn("also confirmed as #2", both["people"][0]["note"])

    def test_found_later_after_a_dismissal_is_not_penalised(self):
        r = self.score([find(1, 80, -60, "false", 100), find(2, 80, -61, "confirmed", 200)])
        self.assertEqual(r["dismissed"], [])
        self.assertTrue(r["people"][1]["found"])

    def test_area_and_pod_from_searches_log(self):
        area = scenario()["brief"]["area"]
        half = [ll(-100, -100), ll(0, -100), ll(0, 100), ll(-100, 100)]
        log = [{"time": START - 50, "event": "requested", "id": "old", "polygon": area, "height": 30, "covered": 0},
               {"time": START - 10, "event": "done", "id": "old", "height": 30, "covered": 1.0},
               {"time": START + 10, "event": "requested", "id": "a", "drone": 0, "polygon": half, "height": 30,
                "covered": 0.0, "name": "SEARCH 30"},
               {"time": START + 400, "event": "done", "id": "a", "drone": 0, "height": 30, "covered": 0.8,
                "name": "SEARCH 30"},
               {"time": START + 20, "event": "flying", "id": "nopoly", "height": 30, "covered": 0.5}]
        with mock.patch.object(exercise, "pod", None):
            r = self.score([], log)
            pod = exercise.pod_of(30, 0.8)
        self.assertEqual([s["id"] for s in r["searches"]], ["a"])       # the old one and one without a shape left out
        s = r["searches"][0]
        self.assertAlmostEqual(s["area_m2"], 20000, delta=50)
        self.assertAlmostEqual(s["searched_m2"], 16000, delta=50)
        self.assertAlmostEqual(s["share_of_area"], 0.5, places=2)
        self.assertAlmostEqual(r["area_pod"], 0.5 * pod, places=2)
        self.assertAlmostEqual(r["points"], 50 * r["area_pod"], places=0)

    def test_pod_without_pod_py(self):
        with mock.patch.object(exercise, "pod", None):
            self.assertEqual(exercise.pod_of(30, 0.0), 0.0)
            full = exercise.pod_of(30, 1.0)
            self.assertTrue(0.5 < full <= 1.0)
            self.assertAlmostEqual(exercise.pod_of(30, 0.5), full / 2)
        fake = mock.Mock(estimate=mock.Mock(return_value=0.42))
        with mock.patch.object(exercise, "pod", fake):
            self.assertEqual(exercise.pod_of(40, 0.9), 0.42)
        args = fake.estimate.call_args.args
        self.assertEqual((args[0], args[2]), (40, 0.9))

    def test_debrief_reads_plainly(self):
        r = self.score([find(1, 0, 50, "confirmed", 125), find(2, 50, 50, "confirmed", 200)])
        text = exercise.debrief(r, scenario())
        self.assertIn("Found 1 of 3", text)
        self.assertIn("FOUND as #1 at +2:05", text)
        self.assertIn("NOT FOUND", text)
        self.assertIn("False alarms confirmed (nobody within 10 m): #2", text)
        self.assertIn("SCORE", text)


class Times(unittest.TestCase):
    def test_since(self):
        self.assertEqual(exercise.when("1798400000"), 1798400000.0)
        iso = exercise.when("2026-12-27T14:05")
        self.assertEqual(exercise.when("14:05", now=iso + 3600), iso)
        with self.assertRaises(SystemExit):
            exercise.when("yesterday")

    def test_logs_skip_broken_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.log"
            path.write_text('{"time": 1, "kind": "a"}\nnot json\n[1]\n{"kind": "no time"}\n')
            self.assertEqual(exercise.read_lines(path), [{"time": 1, "kind": "a"}])
            self.assertEqual(exercise.read_lines(Path(tmp) / "none.log"), [])

    def test_finds_from_a_file_or_picture_py(self):
        good, junk = find(1, 0, 0, "possible", 0), {"n": 2}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f.json"
            path.write_text(json.dumps({"finds": [good, junk]}))
            self.assertEqual(exercise.fetch_finds(str(path)), [good])
            path.write_text(json.dumps([good]))
            self.assertEqual(exercise.fetch_finds(str(path)), [good])
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = json.dumps({"finds": [good]}).encode()
        opener = mock.Mock(return_value=answer)
        self.assertEqual(exercise.fetch_finds(opener=opener), [good])
        self.assertEqual(opener.call_args.args[0], "http://127.0.0.1:8092/finds")
        with self.assertRaises(SystemExit):
            exercise.fetch_finds(opener=mock.Mock(side_effect=OSError("refused")))


def fake_place(tmp):
    """people.make on a made-up flat place 7 m above the sea, nothing in the way, inside a temporary folder."""
    line = np.arange(-1000.0, 1000.1, 50.0)
    heights = ground.Ground(np.full((len(line), len(line)), 7.0), step=50, outer=1000)
    return [mock.patch.object(people, "HERE", Path(tmp)),
            mock.patch.object(people.geo, "centre_of", lambda place: FLAT),
            mock.patch.object(people.ground.Ground, "load", lambda name: heights),
            mock.patch.object(people.MeshGround, "load", lambda place: None),
            mock.patch.object(people, "map_data", lambda place, flat: ([], [], []))]


class Placing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        for patch in fake_place(self.tmp.name):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.tmp.cleanup)

    def spots(self, saved):
        return [(p["east"], p["north"]) for p in saved["people"]]

    def test_the_everyday_people_are_unchanged(self):
        saved = people.make("fake")
        expected = people.choose("fake", (0.0, 0.0), lambda e, n: 0.0, lambda e, n: 7.0, None, 6)
        self.assertEqual(self.spots(saved), [(round(e, 2), round(n, 2)) for e, n, *_ in expected])
        self.assertNotIn("scenario", saved)
        self.assertTrue((Path(self.tmp.name) / "people_fake.json").exists())

    def test_a_seed_is_the_same_every_time_and_differs_from_the_everyday_people(self):
        a = people.make("fake", 3, seed="drill", scenario="one")
        b = people.make("fake", 3, seed="drill", scenario="one")
        self.assertEqual(a, b)
        self.assertNotEqual(self.spots(a), self.spots(people.make("fake", 3)))
        self.assertNotEqual(self.spots(a), self.spots(people.make("fake", 3, seed="other", scenario="two")))
        self.assertEqual(json.loads((Path(self.tmp.name) / "people_fake_one.json").read_text())["scenario"], "one")

    def test_inside_the_outline(self):
        outline = [ll(-200, 40), ll(200, 40), ll(200, 200), ll(-200, 200)]
        saved = people.make("fake", 4, seed="north", within=outline, scenario="n")
        self.assertEqual(len(saved["people"]), 4)
        shape = Polygon([FLAT.metres(*p) for p in outline])
        for e, n in self.spots(saved):
            self.assertTrue(shape.contains(Point(e, n)))
            self.assertTrue(people.NEAREST <= math.hypot(e, n) <= people.FARTHEST)

    def test_spots_go_exactly_where_given(self):
        given = [dict(zip(("lat", "lon"), ll(30, 40)), kind="rescue_randy_sitting", pose="sitting", yaw=45),
                 dict(zip(("lat", "lon"), ll(-90, 10)))]
        saved = people.make("fake", spots=given, scenario="s")
        self.assertEqual(self.spots(saved), [(30.0, 40.0), (-90.0, 10.0)])
        first, second = saved["people"]
        self.assertEqual((first["kind"], first["pose"], first["yaw"]), ("rescue_randy_sitting", "sitting", 45.0))
        self.assertEqual((second["kind"], second["pose"]), people.KINDS[1])
        with self.assertRaises(ValueError):
            people.make("fake", spots=[dict(zip(("lat", "lon"), ll(5000, 0)))], scenario="s")

    def test_exercise_hides_start_records_and_spawn_uses_the_same_people(self):
        folder = Path(self.tmp.name) / "scenarios"
        folder.mkdir()
        s = scenario(people={"seed": "s1", "count": 2, "inside_area": True})
        (folder / "drill.json").write_text(json.dumps(s))
        with mock.patch.object(exercise.geo, "PLACES", Path(self.tmp.name)):
            (Path(self.tmp.name) / "fake.json").write_text("{}")
            path, rec = exercise.start("drill", now=START, folder=self.tmp.name, scenarios=folder)
            again = exercise.hidden("drill", "fake", folder)["people"]
            with self.assertRaises(SystemExit):
                exercise.hidden("drill", "elsewhere", folder)
            with mock.patch.object(people_spawn, "HERE", Path(self.tmp.name)), \
                    mock.patch.object(exercise, "SCENARIOS", folder):
                sdf = people_spawn.write("fake", "drill").read_text()
        self.assertEqual(path.name, exercise.record_path(START).name)
        self.assertRegex(path.name, r"^exercise_\d{8}-\d{6}\.json$")
        saved = json.loads(path.read_text())
        self.assertEqual((saved["scenario_name"], saved["started"], saved["results"]), ("drill", START, []))
        self.assertEqual(saved["hidden"], again)
        self.assertEqual(len(again), 2)
        for p in again:
            self.assertIn(f"<name>{p['id']}</name>", sdf)
        self.assertFalse((Path(self.tmp.name) / "people_fake.json").exists())     # the everyday file left alone
        self.assertEqual(exercise.latest(self.tmp.name), path)


class Replay(unittest.TestCase):
    def test_what_happened_when(self):
        s = scenario()
        hidden = [person("person_1", 0, 50)]
        finds = [find(1, 0, 52, "confirmed", 240), find(2, 60, 60, "false", 120)]
        log = [{"time": START + 30, "event": "flying", "id": "a", "name": "SEARCH 30", "drone": 0, "covered": 0.0},
               {"time": START - 30, "event": "done", "id": "old", "drone": 0, "covered": 1.0}]
        audit = [{"time": START + 60, "kind": "find_marked", "fields": {"n": 2, "state": "false"}},
                 {"time": START + 70, "kind": "goto", "drone": 1}]
        result = exercise.score(hidden, finds, log, s, START, START + 600)
        result.update(finds=finds, search_log=log, audit_log=audit)
        rec = {"scenario_name": "x", "scenario": s, "started": START, "hidden": hidden, "results": [result]}
        lines = exercise.replay_text(copy.deepcopy(rec)).splitlines()
        texts = [line[19:] for line in lines]          # after "+MM:SS  HH:MM:SS  "
        self.assertTrue(texts[0].startswith("exercise started: Test"))
        self.assertTrue(lines[1].startswith("+  0:30"))
        self.assertIn("search SEARCH 30: flying", texts[1])
        self.assertEqual(texts[2], "find_marked: n 2, state false")
        self.assertEqual(texts[3], "goto: drone 1")
        self.assertIn("person #2 (person); ended false: nobody hidden within 10 m", texts[4])
        self.assertIn("person #1 (person); ended confirmed: really person_1", texts[5])
        self.assertTrue(texts[6].startswith("scored"))
        self.assertEqual(texts[7], "time limit reached")
        self.assertFalse(any("old" in t for t in texts))

    def test_command_line_list_and_replay(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(exercise.main(["list"]), 0)
        self.assertIn("tokyo_lost_walker", out.getvalue())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "exercise_x.json"
            path.write_text(json.dumps({"scenario_name": "x", "scenario": scenario(), "started": START,
                                        "hidden": [], "results": []}))
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(exercise.main(["replay", str(path)]), 0)
        self.assertIn("time limit reached", out.getvalue())


if __name__ == "__main__":
    unittest.main()
