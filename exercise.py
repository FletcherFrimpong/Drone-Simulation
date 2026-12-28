"""Training exercises: "find the hidden person", for volunteer search-and-rescue teams and student UAS-challenge teams.
See TRAINING.md for a whole session, step by step.

    .venv/bin/python exercise.py list                 the scenarios (scenarios/<name>.json)
    .venv/bin/python exercise.py start <name>         hides that scenario's people, records the start, prints the brief
                                                      and the command that puts the people into the simulator
    .venv/bin/python exercise.py score [--since t]    scores the latest exercise and prints the debrief
    .venv/bin/python exercise.py replay <exercise_file>   what happened when, as text

A scenario is one JSON file: {place, title, brief {last_seen {lat, lon}, description, area [[lat, lon], ...]},
people {seed, count, inside_area} or {spots [{lat, lon, kind?, pose?, yaw?}]}, time_limit_min, scoring {...}}.
The brief is what the trainees are told; the people are the truth only the trainer sees. Seeded people are chosen by
people.py exactly as the everyday ones are (open, level ground 60-250 m from take-off, clear of buildings, water and
trees), so the same seed always hides them in the same spots.

This file never starts, stops or commands the simulator or a drone: `start` only writes files and prints what to run.
Scoring reads the finds (picture.py's GET /finds, or a saved copy), searches.log (search_run.py) and audit.log if
there is one. Each exercise is recorded as exercise_<time>.json (never committed): the scenario, when it started, the
hidden people, and every score taken.
"""
import argparse
import datetime
import json
import math
import re
import sys
import time
import urllib.request
from pathlib import Path

from shapely.geometry import Polygon

import geo
import people
import search_plan

try:
    import pod              # the team's agreed POD estimate (pod.py), when this copy has it
except ImportError:
    pod = None

HERE = Path(__file__).parent
SCENARIOS = HERE / "scenarios"
FINDS_URL = "http://127.0.0.1:8092/finds"        # picture.py's finds (127.0.0.1 only)
SEARCHES = HERE / "searches.log"
AUDIT = HERE / "audit.log"
MATCH_M = 10.0          # metres: a find this close to a hidden person is that person
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
MODELS = {model for model, _ in people.KINDS}
POSES = ("standing", "sitting", "lying")
MOST_PEOPLE = 12
# points: each person found earns "found", less "per_minute" for every minute it took (never below nothing); each
# confirmed false alarm loses "false_alarm"; a real person called a false alarm and never found loses "dismissed";
# the chance the search area would have shown a person (its POD, 0..1) earns up to "coverage".
WEIGHTS = {"found": 100.0, "per_minute": 1.0, "false_alarm": 25.0, "dismissed": 50.0, "coverage": 50.0}


class ScenarioError(ValueError):
    pass


# ---------------------------------------------------------------- scenarios

def _latlon(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in value)
            and -90 <= value[0] <= 90 and -180 <= value[1] <= 180)


def _number(value, low, high):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and low <= value <= high


def validate(s, name="scenario"):
    """Raises ScenarioError listing everything wrong with a scenario (a dict), so a trainer fixes it in one go."""
    if not isinstance(s, dict):
        raise ScenarioError(f"{name}: not a JSON object")
    bad = []
    if not NAME.match(str(name)):
        bad.append("its file name must be lower case letters, digits, - or _")
    if not isinstance(s.get("place"), str) or not NAME.match(s["place"]):
        bad.append("place: a place name such as \"tokyo\"")
    if not isinstance(s.get("title"), str) or not s["title"].strip():
        bad.append("title: a short line of text")
    brief = s.get("brief")
    if not isinstance(brief, dict):
        bad.append("brief: {last_seen, description, area}")
        brief = {}
    last = brief.get("last_seen")
    if not isinstance(last, dict) or not _latlon((last.get("lat"), last.get("lon"))):
        bad.append("brief.last_seen: {\"lat\": .., \"lon\": ..}")
    if not isinstance(brief.get("description"), str) or not brief["description"].strip():
        bad.append("brief.description: who is missing, what they wear")
    area = brief.get("area")
    if not isinstance(area, list) or len(area) < 3 or not all(_latlon(p) for p in area):
        bad.append("brief.area: at least 3 [lat, lon] corners")
    elif not Polygon([(p[1], p[0]) for p in area]).is_valid:
        bad.append("brief.area: its edges cross")
    crowd = s.get("people")
    if not isinstance(crowd, dict):
        bad.append("people: {seed, count} or {spots}")
    elif ("spots" in crowd) == ("seed" in crowd):
        bad.append("people: give either seed and count, or spots, not both")
    elif "spots" in crowd:
        spots = crowd["spots"]
        if not isinstance(spots, list) or not 1 <= len(spots) <= MOST_PEOPLE:
            bad.append(f"people.spots: 1 to {MOST_PEOPLE} spots")
        else:
            for k, spot in enumerate(spots, 1):
                if not isinstance(spot, dict) or not _latlon((spot.get("lat"), spot.get("lon"))):
                    bad.append(f"people.spots[{k}]: needs lat and lon")
                    continue
                if spot.get("kind", "standing_person") not in MODELS:
                    bad.append(f"people.spots[{k}].kind: one of {', '.join(sorted(MODELS))}")
                if spot.get("pose", "standing") not in POSES:
                    bad.append(f"people.spots[{k}].pose: one of {', '.join(POSES)}")
                if not _number(spot.get("yaw", 0.0), -360, 360):
                    bad.append(f"people.spots[{k}].yaw: degrees, -360 to 360")
    else:
        if not isinstance(crowd["seed"], (str, int)) or isinstance(crowd["seed"], bool) or str(crowd["seed"]) == "":
            bad.append("people.seed: a word or a number")
        if not isinstance(crowd.get("count"), int) or isinstance(crowd.get("count"), bool) \
                or not 1 <= crowd["count"] <= MOST_PEOPLE:
            bad.append(f"people.count: 1 to {MOST_PEOPLE}")
        if not isinstance(crowd.get("inside_area", False), bool):
            bad.append("people.inside_area: true or false")
    if not _number(s.get("time_limit_min"), 5, 240):
        bad.append("time_limit_min: 5 to 240 minutes")
    scoring = s.get("scoring", {})
    if not isinstance(scoring, dict):
        bad.append("scoring: {name: points}")
    else:
        for key, value in scoring.items():
            if key not in WEIGHTS:
                bad.append(f"scoring.{key}: not a weight (they are {', '.join(WEIGHTS)})")
            elif not _number(value, 0, 10000):
                bad.append(f"scoring.{key}: 0 to 10000")
    if bad:
        raise ScenarioError(f"{name}: " + "; ".join(bad))
    return s


def load(name, folder=None, built=True):
    """The scenario scenarios/<name>.json, checked. built: its place must also have been built (places/<place>.json)."""
    if not NAME.match(name):
        raise ScenarioError(f"{name}: not a scenario name")
    path = Path(folder or SCENARIOS) / f"{name}.json"
    try:
        s = json.loads(path.read_text())
    except OSError:
        raise ScenarioError(f"no scenario {name} (try: exercise.py list)") from None
    except ValueError as e:
        raise ScenarioError(f"{path.name} is not valid JSON: {e}") from None
    validate(s, name)
    if built and not (geo.PLACES / f"{s['place']}.json").exists():
        raise ScenarioError(f"{name} is set in {s['place']}, which has not been built here (places/{s['place']}.json)")
    return s


def names(folder=None):
    return sorted(p.stem for p in Path(folder or SCENARIOS).glob("*.json"))


def weights(s):
    return {**WEIGHTS, **s.get("scoring", {})}


def hidden(name, place=None, folder=None):
    """Hides a scenario's people (people.make, seeded) and returns what people.py saved: {place, people: [...]}.
    The same every time for the same scenario and map data. place, if given, must be the scenario's."""
    try:
        s = load(name, folder)
    except ScenarioError as e:
        raise SystemExit(str(e)) from None
    if place is not None and place != s["place"]:
        raise SystemExit(f"scenario {name} is set in {s['place']}, not {place}")
    crowd = s["people"]
    if "spots" in crowd:
        return people.make(s["place"], spots=crowd["spots"], scenario=name)
    return people.make(s["place"], crowd["count"], seed=str(crowd["seed"]),
                       within=s["brief"]["area"] if crowd.get("inside_area") else None, scenario=name)


# ---------------------------------------------------------------- recording

def record_path(started, folder=HERE):
    return Path(folder) / f"exercise_{time.strftime('%Y%m%d-%H%M%S', time.localtime(started))}.json"


def latest(folder=HERE):
    found = sorted(Path(folder).glob("exercise_*.json"))
    if not found:
        raise SystemExit("no exercise recorded here yet: run exercise.py start <name> first")
    return found[-1]


def start(name, now=None, folder=HERE, scenarios=None):
    """Hides the people, writes exercise_<time>.json, and returns (path, record)."""
    s = load(name, scenarios)
    truth = hidden(name, folder=scenarios)
    if len(truth["people"]) < (len(s["people"]["spots"]) if "spots" in s["people"] else s["people"]["count"]):
        raise SystemExit(f"only {len(truth['people'])} people fit: the area has too little open ground; change the "
                         "seed or the area")
    now = time.time() if now is None else now
    rec = {"scenario_name": name, "scenario": s, "started": round(now, 3),
           "started_at": datetime.datetime.fromtimestamp(now).isoformat(timespec="seconds"),
           "hidden": truth["people"], "results": []}
    path = record_path(now, folder)
    path.write_text(json.dumps(rec, indent=1) + "\n")
    return path, rec


def brief_text(s):
    b = s["brief"]
    corners = "; ".join(f"{lat:.5f}, {lon:.5f}" for lat, lon in b["area"])
    return "\n".join([
        f"EXERCISE: {s['title']}",
        f"  Missing: {b['description']}",
        f"  Last seen: {b['last_seen']['lat']:.5f}, {b['last_seen']['lon']:.5f}",
        f"  Search area (corners, lat, lon): {corners}",
        f"  Time limit: {s['time_limit_min']:g} minutes. Report each person you find: confirm a find only when sure.",
    ])


# ---------------------------------------------------------------- scoring

def metres(a, b):
    return math.hypot(*geo.Flat(a[0], a[1]).metres(b[0], b[1]))


def area_m2(polygon, flat):
    return Polygon([flat.metres(lat, lon) for lat, lon in polygon]).buffer(0).area


def pod_of(height, covered):
    """The chance a person in a searched area was seen (POD), 0..1. pod.py (another part of the project) gives the
    team's agreed estimate; without it, the textbook sweep-width model: covered x (1 - e^(-W/S)), W the sweep width
    (twice the 30 m a person is still detectable at, never wider than the camera's view) and S the line spacing."""
    height = min(max(height, search_plan.MIN_HEIGHT_M), search_plan.MAX_HEIGHT_M)
    spacing = search_plan.spacing_for(height)
    if pod is not None:
        return float(pod.estimate(height, spacing, covered))
    width = min(60.0, 2 * search_plan.NEAR_HALF * height)
    return covered * (1 - math.exp(-width / spacing))


def searches_since(lines, start, end):
    """searches.log's searches made from start to end: one dict per search, its last state, with its drawn area."""
    out = {}
    for line in lines:
        t = line.get("time", 0)
        if not start <= t <= end or "id" not in line:
            continue
        s = out.setdefault(line["id"], {"id": line["id"], "polygon": None})
        if line.get("polygon"):
            s["polygon"] = line["polygon"]
        s.update({k: line.get(k) for k in ("name", "drone", "by", "approved_by", "height", "covered", "event", "time")})
    return [s for s in out.values() if s["polygon"]]


def score(hidden_people, finds, search_lines, scenario, start, now):
    """The exercise's result as a dict (no printing). hidden_people: people.py records; finds: /finds records;
    search_lines: searches.log as dicts; start, now: seconds since 1970."""
    w = weights(scenario)
    limit = start + scenario["time_limit_min"] * 60
    late_ok = [f for f in finds if f.get("first_seen", 0) >= start]
    ignored = len(finds) - len(late_ok)                          # left over from before this exercise
    persons = [f for f in late_ok if f.get("kind", "person") != "clue"]
    near = {}                                                   # find number -> (hidden index, metres) or None
    for f in persons:
        gaps = [(metres((p["lat"], p["lon"]), (f["lat"], f["lon"])), i) for i, p in enumerate(hidden_people)]
        d, i = min(gaps) if gaps else (math.inf, None)
        near[f["n"]] = (i, d) if d <= MATCH_M else None
    rows, used = [], set()
    for i, p in enumerate(hidden_people):
        mine = sorted((f for f in persons if near[f["n"]] and near[f["n"]][0] == i), key=lambda f: f["first_seen"])
        confirmed = [f for f in mine if f.get("state") == "confirmed"]
        row = {"id": p["id"], "kind": p["kind"], "pose": p["pose"], "lat": p["lat"], "lon": p["lon"],
               "found": False, "late": False, "find": None, "after_s": None, "off_m": None, "note": ""}
        if confirmed:
            f = confirmed[0]
            used.add(f["n"])
            row.update(find=f["n"], after_s=round(f["first_seen"] - start, 1), off_m=round(near[f["n"]][1], 1),
                       found=f["first_seen"] <= limit, late=f["first_seen"] > limit)
            if len(confirmed) > 1:
                row["note"] = "also confirmed as " + ", ".join(f"#{x['n']}" for x in confirmed[1:])
        elif any(f.get("state") == "false" for f in mine):
            row["note"] = "called a false alarm: " + ", ".join(f"#{f['n']}" for f in mine if f.get("state") == "false")
        elif mine:
            row["note"] = "spotted but never confirmed: " + ", ".join(f"#{f['n']}" for f in mine)
        rows.append(row)
    false_alarms = [f["n"] for f in persons if f.get("state") == "confirmed" and near[f["n"]] is None]
    dismissed = [r["id"] for r in rows if not r["found"] and not r["late"] and r["note"].startswith("called")]
    searches = []
    hint = scenario["brief"]["area"]
    flat = geo.Flat(*hint[0])
    hint_shape = Polygon([flat.metres(lat, lon) for lat, lon in hint]).buffer(0)
    missed_area = 1.0                                           # the chance the area would still hide a person
    for s in searches_since(search_lines, start, now):
        shape = Polygon([flat.metres(lat, lon) for lat, lon in s["polygon"]]).buffer(0)
        covered, height = float(s.get("covered") or 0), float(s.get("height") or search_plan.MIN_HEIGHT_M)
        pod = pod_of(height, covered)
        share = shape.intersection(hint_shape).area / hint_shape.area if hint_shape.area else 0.0
        missed_area *= 1 - pod * share                              # searches counted as independent looks
        searches.append({"id": s["id"], "name": s.get("name"), "drone": s.get("drone"), "height": height,
                         "state": s.get("event"), "covered": round(covered, 3), "area_m2": round(shape.area),
                         "searched_m2": round(shape.area * covered), "pod": round(pod, 3),
                         "share_of_area": round(share, 3)})
    area_pod = 1 - missed_area
    points = sum(max(0.0, w["found"] - w["per_minute"] * r["after_s"] / 60) for r in rows if r["found"])
    points += w["coverage"] * area_pod - w["false_alarm"] * len(false_alarms) - w["dismissed"] * len(dismissed)
    return {"scored_at": round(now, 3), "since": round(start, 3), "people": rows,
            "found": sum(r["found"] for r in rows), "hidden": len(rows), "false_alarms": false_alarms,
            "dismissed": dismissed, "clues": sum(f.get("kind") == "clue" for f in late_ok),
            "unconfirmed": sum(f.get("state") == "possible" for f in persons), "ignored_before_start": ignored,
            "searches": searches, "area_searched_m2": sum(s["searched_m2"] for s in searches),
            "area_pod": round(area_pod, 3), "points": round(points, 1),
            "max_points": round(w["found"] * len(rows) + w["coverage"], 1)}


def clock(seconds):
    seconds = max(0, int(round(seconds)))
    return f"{seconds // 60:d}:{seconds % 60:02d}"


def debrief(result, scenario):
    out = [f"DEBRIEF: {scenario['title']}",
           f"  Found {result['found']} of {result['hidden']} within {scenario['time_limit_min']:g} minutes; "
           f"{len(result['false_alarms'])} false alarm(s) confirmed; {result['clues']} clue(s) spotted.", ""]
    for r in result["people"]:
        if r["found"]:
            what = f"FOUND as #{r['find']} at +{clock(r['after_s'])} ({r['off_m']:.0f} m off)"
        elif r["late"]:
            what = f"found too late as #{r['find']} at +{clock(r['after_s'])}"
        else:
            what = "NOT FOUND"
        note = f"; {r['note']}" if r["note"] else ""
        out.append(f"  {r['id']} ({r['kind']}, {r['pose']}) at {r['lat']:.5f}, {r['lon']:.5f}: {what}{note}")
    if result["false_alarms"]:
        out.append("  False alarms confirmed (nobody within 10 m): " + ", ".join(f"#{n}" for n in result["false_alarms"]))
    if result["dismissed"]:
        out.append("  Real people called false alarms: " + ", ".join(result["dismissed"]))
    if result["unconfirmed"]:
        out.append(f"  {result['unconfirmed']} find(s) still 'possible': nobody looked at them")
    out.append("")
    if result["searches"]:
        for s in result["searches"]:
            out.append(f"  Search {s['name'] or s['id']}: {s['state']}, {s['height']:.0f} m up, {s['covered']:.0%} covered "
                       f"of {s['area_m2']:,} m2 ({s['share_of_area']:.0%} of the given area), POD {s['pod']:.0%}")
    else:
        out.append("  No searches flown since the start (searches.log): the area was searched by hand, if at all.")
    out.append(f"  Area searched {result['area_searched_m2']:,} m2; chance the given area would have shown a person "
               f"(POD): {result['area_pod']:.0%}")
    out.append(f"  SCORE {result['points']:g} of {result['max_points']:g}")
    if result["ignored_before_start"]:
        out.append(f"  ({result['ignored_before_start']} find(s) older than the start were left out)")
    return "\n".join(out)


def read_lines(path):
    """A JSON-lines log as dicts; a missing file is empty, a broken line is skipped."""
    out = []
    try:
        text = Path(path).read_text()
    except OSError:
        return out
    for line in text.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("time"), (int, float)):
            out.append(item)
    return out


def fetch_finds(source=None, opener=urllib.request.urlopen):
    """The finds, from a saved JSON file ({"finds": [...]} or a list) or picture.py's GET /finds."""
    if source:
        data = json.loads(Path(source).read_text())
    else:
        try:
            with opener(FINDS_URL, timeout=5) as r:
                data = json.loads(r.read())
        except OSError as e:
            raise SystemExit(f"could not read the finds from {FINDS_URL} ({e}): is picture.py running? "
                             "Or give a saved copy with --finds file.json") from None
    finds = data.get("finds", []) if isinstance(data, dict) else data
    return [f for f in finds if isinstance(f, dict) and {"n", "lat", "lon"} <= set(f)]


def when(text, now=None):
    """--since: seconds since 1970, an ISO date and time (2026-12-27T14:05), or a time today (14:05)."""
    try:
        return float(text)
    except ValueError:
        pass
    try:
        if re.match(r"^\d{1,2}:\d{2}(:\d{2})?$", text):
            today = datetime.datetime.fromtimestamp(time.time() if now is None else now)
            parts = [int(x) for x in text.split(":")] + [0]
            return today.replace(hour=parts[0], minute=parts[1], second=parts[2], microsecond=0).timestamp()
        return datetime.datetime.fromisoformat(text).timestamp()
    except ValueError:
        raise SystemExit(f"--since {text}: give seconds since 1970, 2026-12-27T14:05 or 14:05") from None


# ---------------------------------------------------------------- replay

def timeline(rec, search_lines=None, audit_lines=None):
    """(time, text) events of a recorded exercise, in order. Logs not given are taken from the last score."""
    start, s = rec["started"], rec["scenario"]
    last = rec["results"][-1] if rec["results"] else None
    end = last["scored_at"] if last else start + s["time_limit_min"] * 60
    search_lines = search_lines if search_lines is not None else (last or {}).get("search_log", [])
    audit_lines = audit_lines if audit_lines is not None else (last or {}).get("audit_log", [])
    events = [(start, f"exercise started: {s['title']} ({len(rec['hidden'])} hidden)"),
              (start + s["time_limit_min"] * 60, "time limit reached")]
    for line in search_lines:
        if start <= line["time"] <= end:
            extra = f", {line['reason']}" if line.get("reason") else ""
            events.append((line["time"], f"search {line.get('name') or line.get('id')}: {line.get('event')} "
                                         f"(drone {line.get('drone')}, {float(line.get('covered') or 0):.0%} covered{extra})"))
    for line in audit_lines:
        if start <= line["time"] <= end:
            fields = line.get("fields") if isinstance(line.get("fields"), dict) else \
                {k: v for k, v in line.items() if k not in ("time", "kind")}
            events.append((line["time"], f"{line.get('kind')}: " + ", ".join(f"{k} {v}" for k, v in fields.items())))
    if last:
        for f in last.get("finds", []):
            if f.get("first_seen", 0) < start:
                continue
            if f.get("kind") == "clue":
                truth = "a clue"
            else:
                gaps = sorted((metres((p["lat"], p["lon"]), (f["lat"], f["lon"])), p["id"]) for p in rec["hidden"])
                truth = f"really {gaps[0][1]}" if gaps and gaps[0][0] <= MATCH_M else "nobody hidden within 10 m"
            events.append((f["first_seen"], f"drone {f.get('drone')} spotted {f.get('kind', 'person')} #{f['n']} "
                                            f"({f.get('label')}); ended {f.get('state')}: {truth}"))
        for r in rec["results"]:
            events.append((r["scored_at"], f"scored {r['points']:g} of {r['max_points']:g}: found {r['found']} of {r['hidden']}"))
    return sorted(events, key=lambda e: e[0])


def replay_text(rec, **logs):
    start = rec["started"]
    return "\n".join(f"+{clock(t - start):>6}  {time.strftime('%H:%M:%S', time.localtime(t))}  {text}"
                     for t, text in timeline(rec, **logs))


# ---------------------------------------------------------------- the command line

def main(argv=None):
    p = argparse.ArgumentParser(description="Training exercises: find the hidden person (see TRAINING.md).")
    sub = p.add_subparsers(dest="what", required=True)
    sub.add_parser("list", help="the scenarios")
    a = sub.add_parser("start", help="hide a scenario's people and start the clock")
    a.add_argument("name")
    a = sub.add_parser("score", help="score the latest exercise and print the debrief")
    a.add_argument("--since", help="count from this time instead of the exercise's start")
    a.add_argument("--exercise", help="an exercise_<time>.json other than the latest")
    a.add_argument("--finds", help="a saved copy of GET /finds instead of asking picture.py")
    a = sub.add_parser("replay", help="what happened when, as text")
    a.add_argument("log", help="an exercise_<time>.json")
    a.add_argument("--logs", action="store_true", help="read searches.log and audit.log now, not the copies kept by score")
    a = p.parse_args(argv)
    try:
        if a.what == "list":
            for name in names():
                s = load(name, built=False)
                crowd = s["people"]
                n = len(crowd["spots"]) if "spots" in crowd else crowd["count"]
                print(f"{name:28} {s['place']:10} {n} hidden, {s['time_limit_min']:g} min  {s['title']}")
        elif a.what == "start":
            s = load(a.name)
            if geo.current_place() != s["place"]:
                print(f"NOTE: the simulator is set to fly {geo.current_place()}; switch to {s['place']} first "
                      "(the cockpit's place picker), or the people will be hidden somewhere nobody is flying.\n")
            path, rec = start(a.name)
            print(brief_text(s))
            print(f"\nTrainer: the hidden people are in {path.name} (do not show it to the trainees).")
            print("Put them into the running simulator (again after any restart of the simulator):")
            print(f"    .venv/bin/python people_spawn.py {s['place']} --scenario {a.name}")
            print("When the team is done:  .venv/bin/python exercise.py score")
        elif a.what == "score":
            path = Path(a.exercise) if a.exercise else latest()
            rec = json.loads(path.read_text())
            begin = when(a.since) if a.since else rec["started"]
            now = time.time()
            finds = fetch_finds(a.finds)
            search_lines, audit_lines = read_lines(SEARCHES), read_lines(AUDIT)
            result = score(rec["hidden"], finds, search_lines, rec["scenario"], begin, now)
            print(debrief(result, rec["scenario"]))
            # kept with the result, so replay still works once the logs have moved on
            result.update(finds=finds, search_log=[x for x in search_lines if begin <= x["time"] <= now],
                          audit_log=[x for x in audit_lines if begin <= x["time"] <= now])
            rec["results"].append(result)
            path.write_text(json.dumps(rec, indent=1) + "\n")
            print(f"\n(saved in {path.name})")
        else:
            rec = json.loads(Path(a.log).read_text())
            logs = {"search_lines": read_lines(SEARCHES), "audit_lines": read_lines(AUDIT)} if a.logs else {}
            print(replay_text(rec, **logs))
    except ScenarioError as e:
        print(e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
