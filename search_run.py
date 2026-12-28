"""Search this area: fly a search pattern over a shape someone drew in iTAK, once the cockpit has said yes.

A request (from tak_tasking.py, through picture.py and steer.py's POST /search/request) is planned at once by
search_plan.plan, but it is never flown straight away: it waits as PENDING until the person in the cockpit presses
Approve (or Refuse). Then the drone flies the plan's waypoints one at a time, each through steer.py's own goto, so
every waypoint passes the same checks as any goto (goto_refusal: nobody steering, battery, inside the map, height,
clear of the ground; then keep_inside and the autopilot's fence while it flies).

    PENDING -> APPROVED -> FLYING (pass i of n) -> DONE
       |                      |-> STOPPED  the cockpit's Stop, the pilot's sticks, or another command (hold, land,
       |                      |            fly home, a goto) took over
       |                      '-> FAILED   a waypoint was refused or not reached, the battery ran low, the link was lost
       '-> REFUSED (the cockpit said no, or a newer request replaced it)

Over hills the drone follows the ground (terrain.py): the search height is then metres above the ground under the
drone, not above take-off, and the route is flown as many shorter legs, each with its own height. A request with
"terrain": false flies the whole search at one height above take-off, as before; so does a drone with no ground
heights for its place (steer.py hands in none).

What the camera has seen is kept in a search_plan.Coverage as the drone flies, from its real height above the ground. Every change of state is kept in
memory (status(), for GET /search) and added to searches.log, one JSON line each, with who asked and who approved.
Nothing here talks to the autopilot: steer.py hands in the functions that do (fly, check, turn).
"""
import json
import math
import threading
import time
import traceback
import uuid
from pathlib import Path

import audit
import geo
import pod
import roles
import search_plan
import terrain

LOG = Path(__file__).parent / "searches.log"      # one JSON line per change of state (*.log is never committed)
PENDING, APPROVED, FLYING, DONE, STOPPED, FAILED, REFUSED = "PENDING", "APPROVED", "FLYING", "DONE", "STOPPED", "FAILED", "REFUSED"
LIVE = (PENDING, APPROVED, FLYING)
ARRIVED = 3.0              # metres: a waypoint this close (across the ground) is reached
HEIGHT_OK = 4.0            # metres: and this close in height
SLOWEST = 1.0              # m/s: a waypoint not reached at this speed, plus GRACE seconds, has failed
GRACE = 60.0
LOW, HIGH = 10.0, 120.0    # metres above take-off: steer.py's GOTO_LOW and GOTO_HIGH
MAX_CORNERS = 64           # a drawn shape is thinned to this many corners before it is sent (tak_tasking.thin)
MAX_ACROSS = 2000.0        # metres: the most a search area may measure across (tak_tasking's max_range)
MAX_MINUTES = 20.0         # a plan longer than this is refused: about what one battery flies
CELL = 5.0                 # metres: the coverage grid
MOST_CELLS = 2000          # cells sent to the cockpit at most (evenly thinned)
MOST_PATCHES = 24          # the covered area as at most this many rectangles (for the maps and the phones)
KEEP = 20                  # finished searches remembered
TOOK_OVER = "another command (hold, land, fly home or a goto) took over"
AUTOPILOT_OWN = ("RETURN", "LAND")    # modes the autopilot (a failsafe) or the pilot chose: a search gives way, never holds
NOT_YET = AUTOPILOT_OWN + ("TAKE OFF",)
STUCK = 30.0               # seconds without getting 2 m nearer the waypoint: the leg has failed
WOODS_OVERLAP = 0.5        # a woods search's overlap between lines (tak_tasking.Policy.woods_overlap)
MAX_TRANSIT = 30.0         # metres: the most a search's hop to its first waypoint may fly above the search height
# Relief handoff (relief.py): what a search that ended early for low battery or a trip home still had to fly
MAX_WAYPOINTS = 1000       # an explicit waypoint list (a relief search) has at most this many points
LOW_BATTERY = 20           # percent: a search that ends with the battery at or under this ended for low battery
HOME_WAIT = 15.0           # seconds: a search taken over by a command, then the drone going home this soon, ended to go home


def metres(a, b):
    """Ground distance in metres between two (lat, lon) points (flat: fine across a search area)."""
    flat = geo.Flat(a[0], a[1])
    return math.hypot(*flat.metres(b[0], b[1]))


def read_request(body):
    """POST /search/request's body checked and tidied: {polygon: [[lat, lon], ...], height, by, name, reply_to,
    callsign, transit_offset_m, terrain (true unless false: follow the ground)}. Raises ValueError for anything
    malformed (steer.py answers 400)."""
    corners = body.get("polygon")
    if not isinstance(corners, list) or not 3 <= len(corners) <= MAX_CORNERS:
        raise ValueError("polygon: 3 to 64 corners")
    polygon = []
    for c in corners:
        if not isinstance(c, (list, tuple)) or len(c) < 2:
            raise ValueError("a corner is [lat, lon]")
        lat, lon = float(c[0]), float(c[1])
        if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("a corner is off the Earth")
        polygon.append((lat, lon))
    height = float(body.get("height", 20))   # 20 m: the sim camera sees people to ~30 m away (pod.py)
    if not (math.isfinite(height) and LOW <= height <= HIGH):
        raise ValueError("height")
    if max(metres(a, b) for a in polygon for b in polygon) > MAX_ACROSS:
        raise ValueError("too big")
    transit = float(body.get("transit_offset_m") or 0)
    if not (math.isfinite(transit) and 0 <= transit <= MAX_TRANSIT):
        raise ValueError("transit_offset_m")
    follow = body.get("terrain", True)
    if not isinstance(follow, bool):
        raise ValueError("terrain: true or false")
    text = {k: str(body.get(k) or "")[:80] for k in ("by", "name", "reply_to", "callsign")}
    # a relief search (relief.py) flies exactly these points, not a new plan over the polygon (kept for its coverage)
    waypoints = body.get("waypoints")
    if waypoints is not None:
        if not isinstance(waypoints, list) or not 1 <= len(waypoints) <= MAX_WAYPOINTS:
            raise ValueError(f"waypoints: 1 to {MAX_WAYPOINTS} points")
        waypoints = [_point(w) for w in waypoints]
        if max(metres(polygon[0], w) for w in waypoints) > MAX_ACROSS:
            raise ValueError("a waypoint is far outside the area")
    return dict(polygon=polygon, height=height, by=text["by"] or "?", name=text["name"] or "SEARCH",
                reply_to=text["reply_to"] or None, callsign=text["callsign"] or None, transit_offset_m=transit,
                waypoints=waypoints, terrain=follow, woods=body.get("woods") is True)


def _point(c):
    if not isinstance(c, (list, tuple)) or len(c) < 2:
        raise ValueError("a waypoint is [lat, lon]")
    lat, lon = float(c[0]), float(c[1])
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("a waypoint is off the Earth")
    return lat, lon


def waypoint_plan(waypoints):
    """A plan() dict for flying exactly these waypoints in order (a relief search): no lines of its own, timed as
    search_plan times its plans (cruise speed plus a pause at each corner)."""
    length = sum(metres(a, b) for a, b in zip(waypoints, waypoints[1:]))
    turns = max(len(waypoints) - 2, 0)
    return {"waypoints": list(waypoints), "lines": [], "spacing_m": None, "length_m": length,
            "est_minutes": (length / search_plan.CRUISE_MS + search_plan.TURN_S * turns) / 60}


def patches(cells, cell_m, most=MOST_PATCHES):
    """Seen cell centres [(lat, lon)] merged into at most `most` rectangles, each [(lat, lon)] x 4, so the maps and the
    phones draw a few shapes instead of thousands of squares: cells in a row join into strips, and equal strips in
    neighbouring rows into one rectangle. Too many: the grid is made twice as coarse and merged again."""
    if not cells:
        return []
    flat = geo.Flat(*cells[0])
    at = [flat.metres(lat, lon) for lat, lon in cells]
    size = cell_m
    while True:
        rows = {}
        for e, n in at:
            rows.setdefault(round(n / size), set()).add(round(e / size))
        boxes, open_ = [], {}                     # open_: (first, last) -> (first row, last row)
        for j in sorted(rows):
            runs, xs = [], sorted(rows[j])
            for i in xs:
                if runs and i - runs[-1][1] <= 2:      # a gap of one cell is a rounding hole, not a real gap
                    runs[-1][1] = i
                else:
                    runs.append([i, i])
            now = {}
            for a, b in runs:
                key = (a, b)
                start = open_.pop(key)[0] if key in open_ and open_[key][1] == j - 1 else j
                now[key] = (start, j)
            boxes += [(k, v) for k, v in open_.items()]
            open_ = now
        boxes += list(open_.items())
        if len(boxes) <= most:
            break
        size *= 2
    out = []
    for (a, b), (j0, j1) in boxes:
        w, e, s, n = (a - 0.5) * size, (b + 0.5) * size, (j0 - 0.5) * size, (j1 + 0.5) * size
        out.append([flat.latlon(w, s), flat.latlon(e, s), flat.latlon(e, n), flat.latlon(w, n)])
    return out


class Runner:
    """One search at a time for one drone. Thread-safe: steer.py's web handlers and its search loop both call it.
    fly(goal, expected) sends a goto ({lat, lon, alt above take-off}) only if turn() is still expected, and returns
    why not (a str; TOOK_OVER when another command came first) or None;
    check(goal) only says whether that goto would be refused now (goto_refusal); turn() is steer.py's command counter,
    which any other command (hold, land, home, a goto, a battery fly-home) moves on; hold() stops the drone where it
    is, after the cockpit's Stop or a failure mid-flight (not when the pilot or another command has taken over);
    ground(lat, lon) is the ground's height above sea level there or None (None for no heights at all: searches then
    fly at one height above take-off)."""

    def __init__(self, fly, check, turn, hold=None, drone=0, log=LOG, plan=None, coverage=None, clock=time.time, clear=None,
                 ground=None, looking=None):
        self.looking = looking or (lambda: False)     # looking(): a look-again circle is flying (look_again.py)
        self.clear = clear         # clear(points, alt): why that path would pass too near the ground, or None
        self.ground = ground
        self.fly, self.check, self.turn, self.drone, self.log, self.clock = fly, check, turn, drone, log, clock
        self.hold = hold or (lambda: None)
        self._plan, self._coverage = plan, coverage        # None: search_plan's, looked up when used
        self.lock = threading.RLock()
        self.current = None        # the latest search (live, or the last one finished)
        self.history = []          # finished searches, newest last
        self.cov = None
        self.turn_seen = None      # the command counter at Approve, then just after our own last goto
        self.mode = ""             # the autopilot's mode, as last seen by step()
        self.here = None           # and where the drone was
        self.base = None           # and the take-off spot's height above sea level (amsl - height), for terrain.py
        self.sent = None           # the waypoint index last sent
        self.battery = None        # the battery percentage, as last seen by step() (for the relief handoff)

    # ---- requests and the cockpit's answers
    def request(self, polygon, height, by, name="SEARCH", reply_to=None, callsign=None, transit_offset_m=0.0,
                waypoints=None, terrain=True, woods=False):
        """Plans a search and leaves it PENDING. Returns (True, the public record) or (False, why not).
        transit_offset_m: fly the hop to the first waypoint this much higher than the search (SEARCH ALL gives each
        drone its own, so drones climbing side by side to their strips pass at different heights).
        waypoints: fly exactly these (a relief search, relief.py) instead of planning over the polygon."""
        with self.lock:
            s = self.current
            if s and s["state"] in (APPROVED, FLYING):
                return False, "a search is already flying: stop it in the cockpit first"
            try:
                # SEARCH WOODS (tak_tasking): lines twice as close, half of each picture overlapping the last line's
                extra = {"overlap": WOODS_OVERLAP} if woods else {}
                plan = waypoint_plan(waypoints) if waypoints else (self._plan or search_plan.plan)(list(polygon), height, **extra)
            except Exception as e:                     # a shape the planner cannot use (a line, a sliver)
                return False, f"could not plan a search over that shape ({type(e).__name__})"
            if not plan.get("waypoints"):
                return False, "that shape is too small to search"
            if plan.get("est_minutes", 0) > MAX_MINUTES:
                return False, f"that search would take about {plan['est_minutes']:.0f} min; the most is {MAX_MINUTES:.0f}"
            now = self.clock()
            waypoints = [tuple(w[:2]) for w in plan["waypoints"]]
            lines = [[tuple(p[:2]) for p in line] for line in plan.get("lines") or []]
            new = {
                "id": uuid.uuid4().hex[:8], "drone": self.drone, "name": name, "state": PENDING, "reason": "",
                "by": by, "reply_to": reply_to, "callsign": callsign, "approved_by": None, "ended_by": None,
                "polygon": [tuple(p) for p in polygon], "height": height, "transit_offset_m": transit_offset_m,
                "terrain": bool(terrain and self.ground), "woods": bool(woods),
                "plan": {"waypoints": waypoints, "lines": lines, "spacing_m": plan.get("spacing_m"),
                         "length_m": plan.get("length_m", 0.0), "est_minutes": plan.get("est_minutes", 0.0)},
                "index": 0, "covered": 0.0,
                "times": {"requested": now, "approved": None, "started": None, "ended": None}}
            # the heights to fly: worked out now when the take-off height is known, so a route the hills make
            # impossible is refused at once (until then the plan's waypoints at the search height stand in), and
            # again at Approve from where the drone is then
            why = self._route(new, self.here)
            if why:
                return False, why
            if s and s["state"] == PENDING:
                self._end(REFUSED, f"replaced by a newer search from {by}", by)
            self.current = new
            self.cov, self.turn_seen, self.sent = None, None, None
            self._write("requested")
            return True, self.public(self.current)

    def approve(self, by="cockpit", sid=None):
        """The cockpit's yes. Refused (the search stays PENDING) if its first waypoint could not be flown now."""
        with self.lock:
            s = self._mine(sid, PENDING)
            if isinstance(s, str):
                return False, s
            if self.looking():                     # its first goto would end the look; stop that first
                return False, "not now: a look-again circle is flying (stop it first)"
            if s["terrain"]:
                if self.base is None:
                    return False, "not now: the drone's height above sea level is not known yet"
                why = self._route(s, self.here)
                if why:
                    return False, f"not now: {why}"
            why = self.check(self._goal(s))     # the first point of the route, at its transit height
            if why:
                return False, f"not now: {why}"
            if self.mode in NOT_YET:
                return False, f"not now: the drone is in {self.mode.lower()}"
            # a route that follows the ground was checked against the same clearance rule, all along it, by terrain.py
            here = [(self.here[0], self.here[1])] if self.here else []
            why = self.clear([*here, *map(tuple, s["plan"]["waypoints"])], s["height"]) if self.clear and not s["terrain"] else None
            if why:
                return False, f"not now: {why}"
            self.turn_seen = self.turn()   # any command after this (a Land a moment later) cancels the search, even before it flies
            s.update(state=APPROVED, approved_by=by)
            s["times"]["approved"] = self.clock()
            self.cov = (self._coverage or search_plan.Coverage)(s["polygon"], cell_m=CELL)
            self._write("approved")
            return True, "approved"

    def refuse(self, by="cockpit", sid=None):
        with self.lock:
            s = self._mine(sid, PENDING)
            if isinstance(s, str):
                return False, s
            self._end(REFUSED, f"refused by {by}", by)
            return True, "refused"

    def stop(self, by="cockpit", sid=None):
        """The cockpit's Stop: the drone holds where it is."""
        with self.lock:
            s = self._mine(sid, APPROVED, FLYING)
            if isinstance(s, str):
                return False, s
            self._end(STOPPED, f"stopped by {by}", by, hold=True)
            return True, "stopped"

    # ---- flying: called every half second by loop()
    def step(self, tel):
        with self.lock:
            self.mode = (tel or {}).get("mode") or ""      # kept even when nothing flies, for approve()
            self.here = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else None
            self.battery = (tel or {}).get("battery")
            if tel and tel.get("amsl") is not None and tel.get("height") is not None:
                self.base = tel["amsl"] - tel["height"]
            s = self.current
            if (s and s.get("left") and not s.get("handoff") and self.mode == "RETURN"
                    and self.clock() - s["times"]["ended"] < HOME_WAIT):
                s["handoff"] = True       # taken over by a Fly home (or the battery guard's): its lanes are for relief
            if not s or s["state"] not in (APPROVED, FLYING):
                return
            now = self.clock()
            if self.turn() != self.turn_seen:
                return self._end(STOPPED, TOOK_OVER)
            mode = self.mode
            if mode in AUTOPILOT_OWN:          # a failsafe or the pilot's choice: give way, and never Hold over it
                return self._end(STOPPED, f"the drone went to {mode.lower()}")
            if tel and tel.get("lat") is not None and self.cov is not None and s["state"] == FLYING:
                self.cov.see(tel["lat"], tel["lon"], tel.get("heading") or 0.0, max(self._above_ground(tel), 0.0))
                s["covered"] = self.cov.fraction()
            goal = self._goal(s)
            why = self.check(goal)
            if why:
                pilot = "pilot" in why
                return self._end(STOPPED if pilot else FAILED, "the pilot took over" if pilot else why, hold=not pilot)
            if self.sent != s["index"]:
                return self._send(s, goal, tel, now)
            wp = (goal["lat"], goal["lon"])
            here = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else None
            if here and metres(wp, here) <= ARRIVED and abs((tel.get("height") or 0.0) - goal["alt"]) <= HEIGHT_OK:
                s["index"] += 1
                if s["index"] >= len(s["route"]):
                    s["covered"] = self.cov.fraction() if self.cov is not None else s["covered"]
                    return self._end(DONE, f"{s['covered'] * 100:.0f}% covered")
                return self._send(s, self._goal(s), tel, now)
            if here:
                gap = metres(wp, here)
                if gap < s.get("best_gap", math.inf) - 2.0:
                    s["best_gap"], s["gained_at"] = gap, now
                if now - s.get("gained_at", now) > STUCK:
                    return self._end(FAILED, f"waypoint {s['index'] + 1}: no nearer in {STUCK:.0f} s", hold=True)
            if now - s["leg_started"] > s["leg_limit"]:
                return self._end(FAILED, f"waypoint {s['index'] + 1} not reached in {s['leg_limit']:.0f} s", hold=True)

    def _send(self, s, goal, tel, now):
        # fly(goal, expected) sends the goto only if the command counter is still `expected` (checked and sent under
        # steer.py's command lock), so a Land pressed a moment ago is never overridden; the goto is one more command
        why = self.fly(goal, self.turn_seen)
        if why:
            pilot = "pilot" in why
            took_over = why == TOOK_OVER
            return self._end(STOPPED if pilot or took_over else FAILED,
                             why if took_over else f"waypoint {s['index'] + 1} refused: {why}", hold=not (pilot or took_over))
        self.turn_seen, self.sent = self.turn_seen + 1, s["index"]
        here = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else (goal["lat"], goal["lon"])
        s["leg_started"], s["leg_limit"] = now, metres(here, (goal["lat"], goal["lon"])) / SLOWEST + GRACE
        s["best_gap"], s["gained_at"] = metres(here, (goal["lat"], goal["lon"])), now
        if s["state"] == APPROVED:
            s["state"] = FLYING
            s["times"]["started"] = now
            self._write("flying")

    def _goal(self, s):
        """The point being flown to: the route's next point. The hop to the area, up to and including its first
        waypoint, is flown transit_offset_m higher (only ever up, kept to HIGH); from there the drone comes down to the
        search height on its way to the next one."""
        lat, lon, alt = s["route"][s["index"]]
        lift = s.get("transit_offset_m", 0.0) if s["index"] <= s.get("hop_end", 0) else 0.0
        return {"lat": lat, "lon": lon, "alt": max(alt, min(HIGH, alt + lift)) if lift else alt}

    def _route(self, s, here):
        """Sets s["route"], the points to fly [(lat, lon, metres above take-off)], and which pass each is on; returns
        why the ground makes it impossible, or None. Following the ground, the hop from where the drone is (here) to
        the area follows it too; at one fixed height the route is the plan's waypoints."""
        wps = s["plan"]["waypoints"]
        if s["terrain"] and self.base is not None:
            try:
                s["route"] = terrain.follow([*([here] if here else []), *wps], s["height"], self.ground, self.base)
            except terrain.Refused as e:
                return f"cannot follow the ground there: {e}"
        else:                                      # fixed height, or following the ground before the take-off height is known
            s["route"] = [(lat, lon, s["height"]) for lat, lon in wps]
        s["pass_of"] = self._passes([p[:2] for p in s["route"]], s["plan"]["lines"])
        # the hop: the route's points up to the plan's first waypoint (just that waypoint at one fixed height)
        first = wps[0] if wps else None
        s["hop_end"] = next((i for i, p in enumerate(s["route"]) if first and metres(p[:2], first) < ARRIVED), 0)
        return None

    def _above_ground(self, tel):
        """The drone's real height above the ground under it (the coverage footprint depends on it), or above take-off
        where the ground is not known."""
        below = self.ground(tel["lat"], tel["lon"]) if self.ground and tel.get("amsl") is not None else None
        return tel["amsl"] - below if below is not None else (tel.get("height") or 0.0)

    def _end(self, state, reason, by=None, hold=False):
        s = self.current
        was_flying = s["state"] == FLYING
        s.update(state=state, reason=reason, ended_by=by)
        s["times"]["ended"] = self.clock()
        if state in (DONE, STOPPED, FAILED):
            s["pod"] = self.pod_of(s)              # what the search achieved, kept with it (pod.py)
        if state in (STOPPED, FAILED) and was_flying:     # what is still to fly, for another drone to take over
            s["left"] = self._left(s)
            low = "battery" in reason or (self.battery is not None and self.battery <= LOW_BATTERY)
            s["handoff"] = bool(s["left"]) and (low or self.mode == "RETURN")
        self._write(state.lower())
        self.history = (self.history + [self.summary(s)])[-KEEP:]
        if hold and was_flying:
            self.hold()

    def _left(self, s):
        """The waypoints not yet reached, starting from where the drone stopped when that was partway along one of
        the plan's passes (not on its way to the first waypoint or across to the next pass: those see nothing new)."""
        wps, i = [tuple(p[:2]) for p in s["route"]], s["index"]   # the route (terrain.py), which index counts through
        if i >= len(wps):
            return []
        hop = s.get("hop_end", 0)
        if i <= hop:                               # stopped on the way to the area: the relief starts at the area
            return wps[hop:]
        along = s["pass_of"][i - 1] == s["pass_of"][i]
        here = [self.here] if along and self.here and metres(self.here, wps[i]) > ARRIVED else []
        return [*here, *wps[i:]]

    def _mine(self, sid, *states):
        s = self.current
        if not s or (sid and sid != s["id"]):
            return "no such search (it may have been replaced)"
        if s["state"] not in states:
            return f"the search is {s['state'].lower()}"
        return s

    @staticmethod
    def _passes(waypoints, lines):
        """For each waypoint, which pass (1, 2, ...) of the plan's lines it belongs to: the line with an end within a
        metre of it, else the pass before."""
        out, last = [], 1
        for w in waypoints:
            for i, line in enumerate(lines):
                if any(metres(w, end) < 1.0 for end in line):
                    last = i + 1
                    break
            out.append(last)
        return out

    def _write(self, what):
        s = self.current
        line = {"time": round(self.clock(), 3), "event": what, "id": s["id"], "drone": s["drone"], "name": s["name"],
                "by": s["by"], "approved_by": s["approved_by"], "ended_by": s["ended_by"], "reason": s["reason"],
                "height": s["height"], "terrain": s["terrain"], "passes": len(s["plan"]["lines"]),
                "covered": round(s["covered"], 3)}
        if s.get("pod") is not None:               # a search that flew and ended: its POD, spacing and overlap
            line |= {"pod": round(s["pod"], 3), "spacing_m": s["plan"]["spacing_m"], "overlap": self.overlap_of(s)}
        if what == "requested":
            line["polygon"] = s["polygon"]
        try:
            with open(self.log, "a") as f:
                f.write(json.dumps(line) + "\n")
        except OSError:
            pass                                   # a full disk must not stop a search, or its Stop
        # audit.py: every change of state in the audit log too, with who asked, approved and ended it
        audit.record("search", **{k: v for k, v in line.items() if k not in ("time", "event", "polygon")}, state=what)

    # ---- what the cockpit and picture.py see
    def minutes_left(self, s, tel=None):
        plan, wps = s["plan"], [p[:2] for p in s["route"]]
        speed = plan["length_m"] / (plan["est_minutes"] * 60) if plan.get("est_minutes") else 5.0
        rest = sum(metres(a, b) for a, b in zip(wps[s["index"]:], wps[s["index"] + 1:]))
        if tel and tel.get("lat") is not None and s["index"] < len(wps):
            rest += metres((tel["lat"], tel["lon"]), wps[s["index"]])
        return rest / max(speed, 0.5) / 60

    def public(self, s, tel=None):
        wps, passes = s["route"], len(s["plan"]["lines"]) or 1
        i = min(s["index"], len(wps) - 1)
        out = {k: s[k] for k in ("id", "drone", "name", "state", "reason", "by", "reply_to", "callsign", "approved_by",
                                 "ended_by", "polygon", "height", "transit_offset_m", "terrain", "woods", "plan", "times")}
        left = s.get("left") if s.get("handoff") else None
        out["remaining"] = left or []          # what another drone could fly in its place (relief.py)
        lanes = len(set(s["pass_of"][s["index"]:])) if s["plan"]["lines"] else len(left or []) // 2   # lines start and end with a waypoint
        out["remaining_lanes"] = max(lanes, 1) if left else 0
        out["route"] = [(lat, lon, round(alt, 1)) for lat, lon, alt in wps]     # what is flown: heights above take-off
        out["progress"] = {"index": s["index"], "waypoints": len(wps), "pass": s["pass_of"][i] if s["pass_of"] else 1,
                           "passes": passes, "covered": round(s["covered"], 3),
                           "minutes_left": round(self.minutes_left(s, tel), 1) if s["state"] in LIVE else 0.0}
        # probability of detection (pod.py): "pod" is what the search has achieved (live while flying, as recorded once
        # ended; None if it never flew); "pod_expected" what the plan gives if the camera sees all of the area
        out["pod"] = self.pod_of(s) if s["state"] == FLYING else s.get("pod")
        out["pod_expected"] = self.pod_of(s, 1.0)
        out["overlap"] = self.overlap_of(s)
        return out

    @staticmethod
    def pod_of(s, covered=None):
        """The search's probability of detection (pod.estimate) at its height and line spacing, for the area seen so
        far (or `covered`); None for a plan with no spacing or a search refused before it flew."""
        spacing = s["plan"].get("spacing_m")
        if not spacing or (covered is None and not s["times"].get("started")):
            return None
        return round(pod.estimate(s["height"], spacing, s["covered"] if covered is None else covered), 3)

    @staticmethod
    def overlap_of(s):
        spacing = s["plan"].get("spacing_m")
        return round(pod.overlap(s["height"], spacing), 2) if spacing else None

    @staticmethod
    def summary(s):
        return {k: s[k] for k in ("id", "drone", "name", "state", "reason", "by", "approved_by", "ended_by", "height",
                                  "terrain", "times")} | {"covered": round(s["covered"], 3), "passes": len(s["plan"]["lines"]),
                                               "pod": s.get("pod")}

    def status(self, tel=None):
        """GET /search: the latest search with its plan and progress, the cells seen, the covered area as a few
        rectangles, and the finished searches."""
        with self.lock:
            s = self.current
            cells = self.cov.seen_cells() if self.cov is not None and s else []
            step = max(1, math.ceil(len(cells) / MOST_CELLS))
            return {"drone": self.drone, "search": self.public(s, tel) if s else None,
                    "cells": [tuple(c[:2]) for c in cells[::step]], "cell_m": CELL * step,
                    "covered": patches(cells, CELL), "history": list(reversed(self.history))}


def post(runner, path, body):
    """steer.py's POST /search/<what>, answered as a dict: request (from picture.py), approve, stop, refuse (from the
    cockpit). Raises ValueError for a malformed body (steer.py answers 400). A refusal is {"error": why}."""
    what, sid = path.removeprefix("/search/"), body.get("id")
    if sid is not None and not isinstance(sid, str):
        raise ValueError("id")
    if what == "request":
        ask = read_request(body)
        ok, said = runner.request(**ask)
        return {"ok": True, "search": said} if ok else {"error": said}
    if what not in ("approve", "stop", "refuse"):
        raise ValueError("unknown")
    # audit.py / roles.py: the operator's name the cockpit page asks for ("cockpit" if none), kept as approved_by or
    # ended_by; with certs/roles.txt, only an "approver" may approve (still only from the cockpit, never a phone)
    by = str(body.get("by") or "").strip()[:40] or "cockpit"
    if what == "approve" and (why := roles.approve_refusal(by)):
        audit.record("search_approve_refused", drone=runner.drone, id=sid, by=by, reason=why)
        return {"error": why}
    ok, said = getattr(runner, what)(by, sid)
    if what == "approve" and not ok:
        audit.record("search_approve_refused", drone=runner.drone, id=sid, by=by, reason=said)
    return {"ok": True, "said": said} if ok else {"error": said}


def loop(runner, tel, every=0.5):
    """steer.py's search thread: moves the search on every half second. tel() gives the latest readings."""
    while True:
        try:
            runner.step(tel())
        except Exception:                          # a bug here must not end the thread and leave a search unwatched
            traceback.print_exc()
        time.sleep(every)
