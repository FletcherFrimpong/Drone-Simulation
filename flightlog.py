"""Flight records: one per take-off and landing of each drone, built from the audit log (audit.py).

    .venv/bin/python flightlog.py build      # writes flights/<date>_drone<n>_<k>.json and .md for every flight
    .venv/bin/python flightlog.py list       # the flights written so far, one line each

UK search teams keep a record of every flight: when and where, how high and how far, who asked for it and who flew
it. Each flight's .md is that record, ready to print: the times, height, distance and battery, every task, command,
search and find in the flight, and a pre-flight risk assessment (site, hazards, weather, airspace) with blank fields
for the pilot to fill in. A record the pilot has edited by hand is never overwritten by a later build.

steer.py feeds a Tracker its readings; the Tracker writes "takeoff" and "landing" lines to the audit log, the landing
with the flight's figures (duration, highest point, distance, battery used, a thinned track). Everything else in the
record comes from the other lines in the log for that drone between the two (and, when picture.py is running, its
list of finds). flights/ is never committed: it names people.
"""
import argparse
import hashlib
import json
import math
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import audit
import geo

HERE = Path(__file__).parent
FLIGHTS = HERE / "flights"
FINDS = "http://127.0.0.1:8092/finds"      # picture.py's finds, if it is running
SETTLE = 3.0              # seconds on the ground (motors still running) before a flight counts as landed
TRACK_EVERY = 15.0        # seconds between the track's points
TRACK_MOST = 48           # points kept in a landing's track (audit.py keeps lists to 50)
JITTER = 0.5              # metres: a move smaller than this between readings is GPS noise, not distance flown
TAKEOFF_ASKED = 60.0      # seconds: a take-off command this long before the drone left the ground starts its flight
ASKED = ("task", "command", "goto", "goto_refused", "sticks", "battery_swap")    # what the flight record lists


class Tracker:
    """Watches one drone's readings (steer.py's tel, several times a second) and writes "takeoff" and "landing" to the
    audit log. A lost link (tel None) leaves the flight open; it carries on when the readings come back."""

    def __init__(self, drone, place=None, record=None):
        self.drone, self.place = drone, place
        self.record = record or audit.record
        self.flight = None            # the flight in progress
        self.ground_since = None

    def update(self, tel, now=None):
        try:
            self._update(tel, time.time() if now is None else now)
        except Exception as e:        # the pilot loop calls this: it must never stop it
            print(f"  flight log: {type(e).__name__}: {e}", file=sys.stderr, flush=True)

    def _update(self, tel, now):
        if not tel or tel.get("lat") is None:
            return
        airborne = bool(tel.get("armed")) and bool(tel.get("in_air"))
        f = self.flight
        if f is None:
            if airborne:
                self._take_off(tel, now)
            return
        here = (tel["lat"], tel["lon"])
        step = math.hypot(*geo.Flat(*f["last"]).metres(*here))
        if step >= JITTER:
            f["distance"] += step
            f["last"] = here
        f["max_height"] = max(f["max_height"], tel.get("height") or 0.0)
        f["max_from_home"] = max(f["max_from_home"], math.hypot(*geo.Flat(f["lat"], f["lon"]).metres(*here)))
        if tel.get("battery") is not None:
            f["battery_end"] = tel["battery"]
        if now - f["track"][-1][2] >= TRACK_EVERY:
            f["track"].append((round(here[0], 6), round(here[1], 6), round(now, 1)))
        if airborne:
            self.ground_since = None
            return
        self.ground_since = self.ground_since or now
        if not tel.get("armed") or now - self.ground_since >= SETTLE:
            self._land(tel, now)

    def _take_off(self, tel, now):
        here = (tel["lat"], tel["lon"])
        self.flight = {"start": now, "lat": here[0], "lon": here[1], "last": here, "distance": 0.0, "max_height": 0.0,
                       "max_from_home": 0.0, "battery_start": tel.get("battery"), "battery_end": tel.get("battery"),
                       "track": [(round(here[0], 6), round(here[1], 6), round(now, 1))]}
        self.ground_since = None
        self.record("takeoff", drone=self.drone, place=self.place, lat=here[0], lon=here[1], battery=tel.get("battery"),
                    mode=tel.get("mode"))

    def _land(self, tel, now):
        f, self.flight = self.flight, None
        track = f["track"] + [(round(tel["lat"], 6), round(tel["lon"], 6), round(now, 1))]
        if len(track) > TRACK_MOST:           # thinned evenly, keeping the first and last points
            track = [track[round(i * (len(track) - 1) / (TRACK_MOST - 1))] for i in range(TRACK_MOST)]
        used = None if f["battery_start"] is None or f["battery_end"] is None else f["battery_start"] - f["battery_end"]
        self.record("landing", drone=self.drone, place=self.place, started=round(f["start"], 3),
                    duration_s=round(now - f["start"], 1), max_height_m=round(f["max_height"], 1),
                    distance_m=round(f["distance"], 1), max_from_takeoff_m=round(f["max_from_home"], 1),
                    battery_start=f["battery_start"], battery_end=f["battery_end"], battery_used=used,
                    lat=tel["lat"], lon=tel["lon"], armed=bool(tel.get("armed")), track=track)


# ---- building the records from the log

def _local(t, form="%Y-%m-%d %H:%M:%S %Z"):
    """A time as this Mac's local time (with its zone, for the record), "-" for none."""
    return datetime.fromtimestamp(t).astimezone().strftime(form) if t is not None else "-"


def build(events, finds=None):
    """The flights in a list of audit events (audit.read()), oldest first, each a dict. finds: picture.py's finds
    (GET /finds "finds"), to add those first seen in a flight by its drone; None leaves them to the log's lines."""
    flights = []
    for d in sorted({e.get("drone") for e in events if e.get("kind") in ("takeoff", "landing")}, key=lambda d: (d is None, d)):
        mine = [e for e in events if e.get("drone") == d]
        open_ = None
        for e in mine:
            if e["kind"] == "takeoff":
                if open_:                     # a second take-off with no landing: steer.py restarted mid-flight
                    flights.append(_flight(d, open_, None))
                open_ = e
            elif e["kind"] == "landing":
                start = open_ or {"t": e.get("started", e["t"]), "kind": "takeoff", "drone": d, "place": e.get("place")}
                flights.append(_flight(d, start, e))
                open_ = None
        if open_:
            flights.append(_flight(d, open_, None))
    flights.sort(key=lambda f: (f["start"], str(f["drone"])))
    for f in flights:                       # the flight's place in its drone's day: 1, 2, 3 ...
        same = [g for g in flights if g["drone"] == f["drone"] and g["date"] == f["date"]]
        f["number"] = same.index(f) + 1
        f["name"] = f"{f['date']}_drone{f['drone']}_{f['number']}"
        _fill(f, events, finds)
    return flights


def _flight(drone, start, end):
    f = {"drone": drone, "place": start.get("place") or (end or {}).get("place"), "start": start["t"],
         "end": end["t"] if end else None, "landed": end is not None, "date": _local(start["t"], "%Y-%m-%d"),
         "takeoff_at": [start.get("lat"), start.get("lon")], "battery_start": start.get("battery")}
    if end:
        f.update(duration_s=end.get("duration_s", round(end["t"] - start["t"], 1)), max_height_m=end.get("max_height_m"),
                 distance_m=end.get("distance_m"), max_from_takeoff_m=end.get("max_from_takeoff_m"),
                 battery_start=end.get("battery_start", start.get("battery")), battery_end=end.get("battery_end"),
                 battery_used=end.get("battery_used"), landed_at=[end.get("lat"), end.get("lon")], track=end.get("track") or [])
    return f


def _fill(f, events, finds):
    """Adds what happened in the flight: who tasked it, every command, the searches and the finds."""
    lo, hi = f["start"], f["end"] if f["end"] is not None else math.inf
    # the Take off pressed in the minute before the drone left the ground belongs to this flight too
    inside = [e for e in events if lo <= e["t"] <= hi or (e.get("name") == "takeoff" and lo - TAKEOFF_ASKED <= e["t"] < lo)]
    mine = [e for e in inside if e.get("drone") == f["drone"]]
    f["asked"] = [{k: v for k, v in e.items() if k not in ("time", "drone")} for e in mine if e["kind"] in ASKED]
    searches = {}
    for e in (e for e in mine if e["kind"] == "search"):
        s = searches.setdefault(e.get("id"), {"id": e.get("id"), "name": e.get("name"), "requested_by": e.get("by")})
        s.update(state=e.get("state"), approved_by=e.get("approved_by") or s.get("approved_by"),
                 ended_by=e.get("ended_by"), reason=e.get("reason"), covered=e.get("covered"), height=e.get("height"))
    f["searches"] = list(searches.values())
    seen = {}
    for x in finds or ():
        if x.get("drone") == f["drone"] and x.get("first_seen") is not None and lo <= x["first_seen"] <= hi:
            seen[x.get("n")] = {"n": x.get("n"), "kind": x.get("kind", "person"), "state": x.get("state"),
                                "lat": x.get("lat"), "lon": x.get("lon"), "first_seen": x["first_seen"]}
    for e in (e for e in inside if e["kind"] == "find" and e.get("drone") == f["drone"]):
        seen.setdefault(e.get("n"), {"n": e.get("n"), "kind": e.get("find_kind", "person"), "lat": e.get("lat"),
                                     "lon": e.get("lon")}).update(state=e.get("state"), marked_by=e.get("by"))
    f["finds"] = sorted(seen.values(), key=lambda x: x["n"] if isinstance(x["n"], int) else 0)
    who = [e.get("sender") for e in mine if e["kind"] == "task" and e.get("ok")]
    who += [e.get("by") for e in mine if e["kind"] in ("command", "goto")]
    who += [s.get(k) for s in f["searches"] for k in ("requested_by", "approved_by")]
    f["tasked_by"] = sorted({w for w in who if w and w not in ("?",)})


def markdown(f):
    """The flight as a printable record: the figures, what was asked and done, and a risk assessment to fill in."""
    def num(v, unit="", form="{:.0f}"):
        return "-" if v is None else form.format(v) + unit
    dur = f.get("duration_s")
    lines = [
        f"# Flight record {f['name']}",
        "",
        f"Drone {f['drone']} (X500, simulated) at {f.get('place') or '-'}",
        "",
        "## The flight",
        "",
        "| | |",
        "|---|---|",
        f"| Take-off | {_local(f['start'])} at {_where(f.get('takeoff_at'))} |",
        f"| Landing | {_local(f['end']) + ' at ' + _where(f.get('landed_at')) if f['landed'] else 'no landing recorded (still flying, or the link was lost)'} |",
        f"| Duration | {'-' if dur is None else f'{int(dur // 60)} min {int(dur % 60)} s'} |",
        f"| Highest | {num(f.get('max_height_m'), ' m above take-off')} |",
        f"| Distance flown | {num(f.get('distance_m'), ' m')} (furthest {num(f.get('max_from_takeoff_m'), ' m')} from take-off) |",
        f"| Battery | {num(f.get('battery_start'), '%')} to {num(f.get('battery_end'), '%')} (used {num(f.get('battery_used'), '%')}) |",
        f"| Tasked by | {', '.join(f['tasked_by']) or '-'} |",
        "",
        "## Tasks and commands",
        "",
    ]
    lines += [f"- {_local(a['t'], '%H:%M:%S')} {_asked(a)}" for a in f["asked"]] or ["- none"]
    lines += ["", "## Searches", ""]
    lines += [f"- {s.get('name') or 'SEARCH'} ({s.get('id')}): asked by {s.get('requested_by') or '-'}, approved by "
              f"{s.get('approved_by') or '-'}, {s.get('state') or '-'}"
              f"{', ' + s['reason'] if s.get('reason') and s.get('state') != 'done' else ''}, {num((s.get('covered') or 0) * 100, '% covered')}"
              for s in f["searches"]] or ["- none"]
    lines += ["", "## Finds", ""]
    lines += [f"- #{x['n']} {x.get('kind') or 'person'} at {_where([x.get('lat'), x.get('lon')])}: {x.get('state') or 'possible'}"
              f"{' (by ' + x['marked_by'] + ')' if x.get('marked_by') else ''}" for x in f["finds"]] or ["- none"]
    lines += ["", "## Pre-flight risk assessment (fill in)", "",
              "| | |", "|---|---|",
              "| Incident / job number | |",
              "| Remote pilot (name, Flyer ID) | |",
              "| Operator ID | |",
              "| Observer | |",
              "| Category (Open A1/A2/A3, Specific) | |",
              "| Site and take-off point | |",
              "| Landowner permission | |",
              "| Airspace checked (restrictions, NOTAMs, FRZ) | |",
              "| Hazards (people, roads, power lines, trees, water, animals) | |",
              "| Weather: wind and gusts | |",
              "| Weather: visibility, cloud, rain | |",
              "| Weather: temperature | |",
              "| Emergency landing spots | |",
              "| Pre-flight checks done (props, battery, GPS, return home height) | |",
              "",
              "## After the flight (fill in)", "",
              "| | |", "|---|---|",
              "| Incidents or near misses | |",
              "| Damage or faults | |",
              "| Remote pilot signature and date | |",
              ""]
    return "\n".join(lines)


def _where(p):
    return f"{p[0]:.5f}, {p[1]:.5f}" if p and p[0] is not None and p[1] is not None else "-"


def _asked(a):
    k = a.get("kind")
    if k == "task":
        return (f"phone task from {a.get('sender')} ({a.get('callsign')}): {a.get('said') or a.get('task')!s} -> "
                f"{'accepted' if a.get('ok') else 'refused'}: {a.get('reason')}")
    if k == "goto":
        return f"goto from {a.get('by')}: {a.get('alt')} m up"
    if k == "goto_refused":
        return f"goto from {a.get('by')} refused: {a.get('reason')}"
    if k == "command":
        return f"{a.get('name')} from {a.get('by')}"
    if k == "sticks":
        return f"the sticks took over ({a.get('by') or 'cockpit'})"
    if k == "battery_swap":
        return "fresh battery fitted"
    return k


def write(flights, folder=FLIGHTS):
    """Writes each flight's .json and .md. A .md edited by hand since the last build is kept as it is.
    Returns [(name, what happened)]."""
    folder = Path(folder)
    folder.mkdir(exist_ok=True)
    done = []
    for f in flights:
        js, md = folder / f"{f['name']}.json", folder / f"{f['name']}.md"
        text = markdown(f)
        before = json.loads(js.read_text()).get("md_sha") if js.exists() else None
        if md.exists() and hashlib.sha256(md.read_bytes()).hexdigest() != before:
            said, sha = "kept (edited by hand)", before
        else:
            md.write_text(text)
            said, sha = "written", hashlib.sha256(text.encode()).hexdigest()
        js.write_text(json.dumps({**f, "md_sha": sha}, indent=1))
        done.append((f["name"], said))
    return done


def fetch_finds(url=FINDS):
    """picture.py's finds, or None when it is not running."""
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return json.loads(r.read()).get("finds")
    except (OSError, ValueError, AttributeError):
        return None


def listing(folder=FLIGHTS):
    """One line per flight written, oldest first."""
    out = []
    for js in sorted(Path(folder).glob("*.json")):
        try:
            f = json.loads(js.read_text())
        except ValueError:
            continue
        dur = f.get("duration_s")
        out.append(f"{f.get('name', js.stem):28} {_local(f.get('start'))}  "
                   f"{'-' if dur is None else f'{dur / 60:5.1f} min'}  up to {f.get('max_height_m') or '-'} m  "
                   f"{f.get('distance_m') or '-'} m flown  tasked by {', '.join(f.get('tasked_by') or []) or '-'}")
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description="Flight records from the audit log (audit.log -> flights/).")
    p.add_argument("what", choices=("build", "list"))
    p.add_argument("--audit", default=str(audit.FILE), help="the audit log to read (default audit.log)")
    p.add_argument("--out", default=str(FLIGHTS), help="where to write the records (default flights/)")
    p.add_argument("--no-finds", action="store_true", help="do not ask picture.py for its finds")
    a = p.parse_args(argv)
    if a.what == "list":
        print("\n".join(listing(a.out)) or "no flights written yet: run  flightlog.py build")
        return
    flights = build(audit.read(path=a.audit), None if a.no_finds else fetch_finds())
    for name, said in write(flights, a.out):
        print(f"  {name}: {said}")
    print(f"{len(flights)} flight(s) in {a.out}")


if __name__ == "__main__":
    main()
