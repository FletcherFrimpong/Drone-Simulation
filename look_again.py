"""Look again: before anyone walks to a possible find, a drone flies to it and circles it so people can look closely.

steer.py's POST /look {lat, lon, by, radius (m, default 15), laps (default 2)} starts one. The drone flies to the
nearest point of a circle round the spot, then goes round it `laps` times through POINTS_PER_LAP points per lap, at
its current height above take-off (at least LOWEST m), with its nose (and so its camera) pointing at the centre.
Every point is a goto through steer.py's own checks (goto_refusal: nobody steering, battery, inside the map, height,
clear of the ground), the whole route is checked for ground clearance first (path_refusal), and each goto is sent
only if no other command came since the last one, exactly as a search's waypoints are (search_run.py):

    none -> flying (lap 0: on the way, then lap 1 .. laps) -> done
                |-> stopped  another command (hold, land, fly home, a goto), the sticks, the autopilot's own Return or
                             Land, a low battery, a point refused or not reached, or the cockpit's Stop

The camera looks 45 degrees down (search_plan.PITCH_DEG), so it sees the centre when the circle's radius is about
the height: the default 15 m at the lowest height, 15 m, puts the spot in the middle of the picture.
Nothing here talks to the autopilot: steer.py hands in the functions that do (fly, check, turn, clear, hold).
"""
import json
import math
import threading
import time
import urllib.request

import drones
import geo
import search_run

RADIUS, LAPS = 15.0, 2              # the defaults
RADII, LAP_RANGE = (8.0, 60.0), (1, 5)
POINTS_PER_LAP = 12
LOWEST = 15.0                       # metres above take-off: low enough to see a person, high enough to clear trees
HIGHEST = search_run.HIGH           # steer.py's GOTO_HIGH
CLIMB_STEP = 5.0                    # metres: when the route is too near the ground, try this much higher, and again
ARRIVED, HEIGHT_OK = 3.0, 4.0       # a point this close across the ground, and in height, is reached
SLOWEST, GRACE, STUCK = 1.0, 60.0, 30.0     # as search_run: a leg not flown at 1 m/s plus a minute, or no nearer in 30 s
NONE, FLYING, DONE, STOPPED = "none", "flying", "done", "stopped"
TOOK_OVER = search_run.TOOK_OVER
SEARCHING = "a search is flying: stop it first"
MIN_BATTERY = 20                    # percent, as tak_tasking.Policy.battery_min: no look below it
MAX_RANGE = 2000.0                  # metres from the drone, as tak_tasking.Policy.max_range
metres = search_run.metres


def bearing(a, b):
    """Compass bearing in degrees (0 north, 90 east) from point a to point b, both (lat, lon)."""
    east, north = geo.Flat(*a).metres(*b)
    return math.degrees(math.atan2(east, north)) % 360


def circle(centre, radius, start=0.0, points=POINTS_PER_LAP):
    """The points of one lap round centre (lat, lon), clockwise seen from above, starting at compass bearing `start`
    from the centre: [(lat, lon, yaw)], yaw being the compass bearing from that point back to the centre."""
    flat = geo.Flat(*centre)
    out = []
    for k in range(points):
        b = (start + 360.0 * k / points) % 360
        lat, lon = flat.latlon(radius * math.sin(math.radians(b)), radius * math.cos(math.radians(b)))
        out.append((lat, lon, (b + 180.0) % 360))
    return out


def route(centre, radius, laps, here=None, points=POINTS_PER_LAP):
    """The whole look: the circle's point nearest `here` (where the drone is; north of the centre if unknown), then
    `laps` full laps ending back on it. [(lat, lon, yaw)], 1 + laps * points long."""
    start = bearing(centre, here) if here and geo.Flat(*centre).metres(*here) != (0.0, 0.0) else 0.0
    lap = circle(centre, radius, start, points)
    return [lap[0]] + [lap[k % points] for k in range(1, laps * points + 1)]


def read(body):
    """POST /look's body: (lat, lon, by, radius, laps). Raises ValueError for anything malformed (steer.py answers
    400); returns a str saying why for numbers out of range, so the asker hears it."""
    lat, lon = float(body["lat"]), float(body["lon"])
    radius = float(body.get("radius", RADIUS))
    laps = body.get("laps", LAPS)
    if isinstance(laps, bool) or not isinstance(laps, (int, float)) or not math.isfinite(laps) or laps != int(laps):
        raise ValueError("laps: a whole number")
    laps = int(laps)
    if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("off the Earth")
    if not (math.isfinite(radius) and RADII[0] <= radius <= RADII[1]):
        return f"the circle's radius may be {RADII[0]:.0f} to {RADII[1]:.0f} m"
    if not LAP_RANGE[0] <= laps <= LAP_RANGE[1]:
        return f"{LAP_RANGE[0]} to {LAP_RANGE[1]} laps only"
    return lat, lon, str(body.get("by") or "?")[:40], radius, laps


class Runner:
    """One look at a time for one drone, moved on by step() every half second. Thread-safe.
    fly(goal, expected) sends a goto ({lat, lon, alt above take-off, yaw: compass degrees}) only if turn() is still
    `expected`, and returns why not (TOOK_OVER when another command came first) or None; check(goal) says whether that
    goto would be refused now (goto_refusal); clear(points, alt) whether a route would pass too near the ground
    (path_refusal); turn() is steer.py's command counter; hold() stops the drone where it is (after a failure or the
    cockpit's Stop, never over another command); searching() is True while a search flies on this drone."""

    def __init__(self, fly, check, turn, clear=None, hold=None, searching=None, drone=0, clock=time.time):
        self.fly, self.check, self.turn, self.drone, self.clock = fly, check, turn, drone, clock
        self.clear = clear or (lambda points, alt: None)
        self.hold = hold or (lambda: None)
        self.searching = searching or (lambda: False)
        self.lock = threading.RLock()
        self.current = None         # the latest look (flying, or the last one finished)
        self.turn_seen = None       # the command counter just after our own last goto

    def start(self, lat, lon, by="?", radius=RADIUS, laps=LAPS, tel=None):
        """Starts a look round (lat, lon) and sends its first goto. Returns (True, what it will do) or (False, why not)."""
        with self.lock:
            tel = tel or {}
            if self.searching():
                return False, SEARCHING
            if tel.get("mode") in search_run.NOT_YET:
                return False, f"the drone is in {tel['mode'].lower()}"
            if tel.get("lat") is None or tel.get("height") is None:
                return False, "the drone's position is not known"
            # the same limits as a phone's GOTO (tak_tasking.Policy), whichever battery the drone reports
            if tel.get("battery") is not None and tel["battery"] < MIN_BATTERY:
                return False, f"the battery is at {tel['battery']:.0f}% (a look needs {MIN_BATTERY}%)"
            here = (tel["lat"], tel["lon"])
            if metres(here, (lat, lon)) > MAX_RANGE:
                return False, f"the spot is {metres(here, (lat, lon)) / 1000:.1f} km away (a look goes {MAX_RANGE / 1000:.0f} km at most)"
            points = route((lat, lon), radius, laps, here)
            height, why = self._height(points, max(tel["height"], LOWEST), here)
            if why:
                return False, why
            self.turn_seen = self.turn()     # a command after this one (a Land a moment later) wins
            self.current = {"state": FLYING, "reason": "", "by": by, "centre": [lat, lon], "radius": radius,
                            "laps": laps, "height": height, "points": points, "index": 0,
                            "started": self.clock(), "ended": None}
            self._send(self.current, tel)
            s = self.current
            if s["state"] != FLYING:
                return False, s["reason"]
            return True, f"circling {radius:.0f} m round the spot {laps} time{'s' * (laps > 1)} at {height:.0f} m"

    def _height(self, points, height, here):
        """The lowest height from `height` up at which every point passes goto_refusal and the route from `here` round
        the circle stays clear of the ground: (height, None), or (None, why not)."""
        why = None
        height = min(height, HIGHEST)
        while height <= HIGHEST:
            goals = [self._goal(p, height) for p in points[:POINTS_PER_LAP + 1]]   # one lap holds every point
            why = next(filter(None, (self.check(g) for g in goals)), None)
            if why and "ground" not in why:
                return None, why             # nobody steering, the battery, the map's edge: climbing does not help
            why = why or self.clear([here, *[(p[0], p[1]) for p in points[:POINTS_PER_LAP + 1]]], height)
            if not why:
                return height, None
            height += CLIMB_STEP
        return None, why

    def stop(self, by="cockpit"):
        """The cockpit's Stop: the drone holds where it is."""
        with self.lock:
            s = self.current
            if not s or s["state"] != FLYING:
                return False, "no look is flying"
            self._end(STOPPED, f"stopped by {by}", hold=True)
            return True, "stopped"

    def step(self, tel):
        with self.lock:
            s = self.current
            if not s or s["state"] != FLYING:
                return
            tel = tel or {}
            if self.turn() != self.turn_seen:
                return self._end(STOPPED, TOOK_OVER)
            mode = tel.get("mode") or ""
            if mode in search_run.AUTOPILOT_OWN:    # a failsafe or the pilot's choice: give way, never Hold over it
                return self._end(STOPPED, f"the drone went to {mode.lower()}")
            goal = self._goal(s["points"][s["index"]], s["height"])
            why = self.check(goal)
            if why:
                pilot = "pilot" in why
                return self._end(STOPPED, "the pilot took over" if pilot else why, hold=not pilot)
            if tel.get("lat") is None:
                return
            here, now = (tel["lat"], tel["lon"]), self.clock()
            gap = search_run.metres(here, (goal["lat"], goal["lon"]))
            if gap <= ARRIVED and abs((tel.get("height") or 0.0) - goal["alt"]) <= HEIGHT_OK:
                s["index"] += 1
                if s["index"] >= len(s["points"]):
                    return self._end(DONE, f"{s['laps']} lap{'s' * (s['laps'] > 1)} round the spot")
                return self._send(s, tel)
            if gap < s["best_gap"] - 2.0:
                s["best_gap"], s["gained_at"] = gap, now
            if now - s["gained_at"] > STUCK:
                return self._end(STOPPED, f"point {s['index'] + 1}: no nearer in {STUCK:.0f} s", hold=True)
            if now - s["leg_started"] > s["leg_limit"]:
                return self._end(STOPPED, f"point {s['index'] + 1} not reached in {s['leg_limit']:.0f} s", hold=True)

    def _send(self, s, tel):
        goal = self._goal(s["points"][s["index"]], s["height"])
        why = self.fly(goal, self.turn_seen)
        if why:
            took_over = why == TOOK_OVER or "pilot" in why
            return self._end(STOPPED, why if took_over else f"point {s['index'] + 1} refused: {why}",
                             hold=not took_over and s["index"] > 0)
        self.turn_seen += 1
        here = (tel["lat"], tel["lon"]) if tel and tel.get("lat") is not None else (goal["lat"], goal["lon"])
        now, gap = self.clock(), search_run.metres(here, (goal["lat"], goal["lon"]))
        s.update(leg_started=now, leg_limit=gap / SLOWEST + GRACE, best_gap=gap, gained_at=now)

    @staticmethod
    def _goal(point, height):
        return {"lat": point[0], "lon": point[1], "alt": height, "yaw": point[2]}

    def _end(self, state, reason, hold=False):
        s = self.current
        s.update(state=state, reason=reason, ended=self.clock())
        if hold:
            self.hold()

    def status(self):
        """GET /look: the latest look's state, which lap it is on (0 while flying to the circle) and where."""
        with self.lock:
            s = self.current
            if not s:
                return {"drone": self.drone, "state": NONE}
            lap = 0 if s["index"] == 0 else min(s["laps"], 1 + (s["index"] - 1) // POINTS_PER_LAP)
            return {"drone": self.drone, "state": s["state"], "reason": s["reason"], "by": s["by"],
                    "centre": s["centre"], "radius": s["radius"], "laps": s["laps"], "lap": lap,
                    "height": s["height"], "point": s["index"], "points": len(s["points"]),
                    "started": s["started"], "ended": s["ended"]}


def post(runner, path, body, tel):
    """steer.py's POST /look (start one) and /look/stop, answered as a dict: {"ok": true, "said": ...} or
    {"error": why}. Raises ValueError for a malformed body (steer.py answers 400)."""
    if path == "/look/stop":
        ok, said = runner.stop(str(body.get("by") or "cockpit")[:40])
    else:
        ask = read(body)
        if isinstance(ask, str):
            return {"error": ask}
        ok, said = runner.start(*ask, tel=tel)
    return {"ok": True, "said": said} if ok else {"error": said}


def request(n, lat, lon, by, radius=RADIUS, laps=LAPS, opener=urllib.request.urlopen):
    """Asks drone n's cockpit to look again at (lat, lon). The cockpit makes its own checks and may refuse.
    Blocks up to 3 s. Returns (ok, what the cockpit said)."""
    body = {"lat": lat, "lon": lon, "by": by, "radius": radius, "laps": laps}
    req = urllib.request.Request(drones.cockpit(n) + "/look", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with opener(req, timeout=3) as r:
            answer = json.loads(r.read() or b"{}")
    except OSError as e:                  # urllib's HTTPError (400: a bad request) and URLError are both OSErrors
        return False, f"drone {n}'s cockpit did not take it: {getattr(e, 'code', '') or e}"
    except ValueError:
        return False, f"drone {n}'s cockpit gave an answer that is not JSON"
    if not isinstance(answer, dict):
        return False, f"drone {n}'s cockpit gave an odd answer"
    if answer.get("ok"):
        return True, str(answer.get("said") or "looking")
    return False, str(answer.get("error") or "refused")
