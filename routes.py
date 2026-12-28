"""Routes drawn on the command view's map: a list of waypoints one drone flies in order, leg by leg.

    POST /command/route       {drone, name, waypoints: [{lat, lon, alt}, ...], loop, end: "hold" | "home", by}
    POST /command/route/stop  {drone, by}

alt is metres above take-off, as for every /goto. The routes live in the command view (command.py, inside drone 0's
steer.py) and each leg is an ordinary POST /goto to that drone's OWN cockpit, so the cockpit makes all its usual checks
(MANUAL, a pilot on the sticks, battery, edge of the map, height limits, too close to the ground) on every leg and
writes each one to the audit log. Nothing here flies anything itself; a route adds no powers of its own.

A leg is flown when the drone is within ARRIVED metres of the waypoint (across the ground) and HEIGHT_OK in height,
as search_run.py does. The route then sends the next leg; at the end it holds there (the autopilot holds at a goto's
point anyway) or flies home, or with loop starts again at the first waypoint. It stops, saying why, when:
    - the drone is set to MANUAL, a pilot takes the sticks, a search or a look-again starts on it
    - the cockpit refuses a leg (the cockpit's own reason is passed on)
    - another command (Hold, Land, Fly home, another goto) takes over, or the autopilot goes to RETURN or LAND
    - a leg gets no nearer for STUCK seconds, or takes far longer than it should
    - the operator presses Stop route (the drone is then told to hold)
Over hills, the cockpit's path check (steer.py's path_refusal, passed in as `clear`) is asked about every leg before
the route starts, so a route that would pass too close to the ground anywhere along it is refused up front.

The route is also shown on every phone as a TAK route (type b-m-r, uid "cmd.route.<id>") through picture.py's
POST /objects (map_objects.py checks it), and deleted off the phones when the route ends. The form is ATAK's own route
CoT (ATAK-CIV, github.com/deptofdefense/AndroidTacticalAssaultKit-CIV: RouteImporter / Route.java, the same form
tak_shapes.route writes): one <link uid type="b-m-p-w" point="lat,lon,hae" callsign relation="c"/> per waypoint, in
order, and a <link_attr> whose color must be present. iTAK reads the same form.
"""
import json
import math
import threading
import time
import urllib.request
import uuid
from xml.sax.saxutils import quoteattr

import drones
import search_run
import tak_shapes

ARRIVED = search_run.ARRIVED          # 3 m across the ground: a waypoint is reached
HEIGHT_OK = search_run.HEIGHT_OK      # and this close in height
LOW, HIGH = search_run.LOW, search_run.HIGH    # metres above take-off: steer.py's GOTO_LOW and GOTO_HIGH
MAX_POINTS = 100
MAX_SPAN = 5000.0                     # metres: the most any two waypoints may be apart
SLOWEST, GRACE, STUCK = search_run.SLOWEST, search_run.GRACE, search_run.STUCK
FLYING, DONE, STOPPED = "flying", "done", "stopped"
EVERY = 0.5                           # seconds between steps
HUB = "http://127.0.0.1:8092"         # picture.py: map objects to every phone (map_objects.py)
COT_STALE = 3600                      # phones keep the route this long if it is not sent again
COT_AGAIN = 600                       # so it is sent again this often while flying
UNKNOWN_HAE = 9999999.0               # CoT's "height not known"
ROUTE_COLOUR = tak_shapes.argb(255, 56, 225, 208)    # the command view's teal
OTHERS = ("hold:", "land:", "home:", "takeoff:", "look again", "goto from search")   # cockpit "last" lines: someone else


class Refused(ValueError):
    pass


def read(body):
    """The route request checked: (n, name, [(lat, lon, alt)], loop, end, by). Raises Refused with a plain reason."""
    n = body.get("drone")
    if not isinstance(n, int) or isinstance(n, bool) or n not in {d["n"] for d in drones.enabled()}:
        raise Refused("no such drone")
    raw = body.get("waypoints")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_POINTS:
        raise Refused(f"a route has 1 to {MAX_POINTS} waypoints")
    points = []
    for w in raw:
        try:
            lat, lon, alt = float(w["lat"]), float(w["lon"]), float(w.get("alt", 20))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise Refused("a waypoint is not readable") from None
        if not all(map(math.isfinite, (lat, lon, alt))) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise Refused("a waypoint is off the Earth")
        if not LOW <= alt <= HIGH:
            raise Refused(f"heights from {LOW:.0f} to {HIGH:.0f} m only")
        points.append((lat, lon, alt))
    if max(search_run.metres(a, b) for a in points for b in points) > MAX_SPAN:
        raise Refused(f"the waypoints are more than {MAX_SPAN / 1000:.0f} km apart")
    end = body.get("end", "hold")
    if end not in ("hold", "home"):
        raise Refused('end: "hold" or "home"')
    loop = body.get("loop", False)
    if not isinstance(loop, bool):
        raise Refused("loop: true or false")
    name = str(body.get("name") or "ROUTE").strip()[:30] or "ROUTE"
    by = str(body.get("by") or "command view").strip()[:40] or "command view"
    return n, name, points, loop, end, by


def cot(route, now, hae_of=lambda alt: UNKNOWN_HAE):
    """The route as ATAK's route CoT (b-m-r) with uid cmd.route.<id>. The heights are above take-off, not the
    ellipsoid CoT wants, so by default each point says "height unknown" (only drawn: the phones do not fly it)."""
    uid = f"cmd.route.{route['id']}"
    pts = route["waypoints"]
    name = route["name"]
    links = "".join(f'<link uid={quoteattr(f"{uid}.{i}")} callsign={quoteattr(f"{name} {i + 1}")} type="b-m-p-w" '
                    f'point="{tak_shapes.ll(lat, lon, hae_of(alt))}" remarks="" relation="c"/>'
                    for i, (lat, lon, alt) in enumerate(pts))
    lat, lon, alt = pts[0]
    return (tak_shapes.head(uid, "b-m-r", now, COT_STALE, lat, lon, hae_of(alt))
            + f'<detail>{links}'
            + f'<link_attr color="{ROUTE_COLOUR}" stroke="3" type="Vehicle" method="Flying" direction="Infil" '
            + 'routetype="Primary" order="Ascending Check Points" planningmethod="Infil" prefix="WP"/>'
            + f'<strokeColor value="{ROUTE_COLOUR}"/><strokeWeight value="3.0"/>'
            + f'<__routeinfo><__navcues/></__routeinfo><contact callsign={quoteattr(route["name"])}/>'
            + f'<remarks>{tak_shapes.clean(route["drone_name"])} flies this route ({len(pts)} waypoints'
            + (", looping" if route["loop"] else "") + ')</remarks></detail></event>')


def _post(url, body, opener):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={"Content-Type": "application/json"})
    try:
        with opener(req, timeout=3) as r:
            return json.loads(r.read() or b"{}")
    except (OSError, ValueError):
        return {"error": "the team picture (picture.py) is not running"}


def _get(url, opener):
    try:
        with opener(url, timeout=2) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


class Routes:
    """One route per drone at most. opener reaches the cockpits and picture.py (a fake in the tests); clear(points,
    alt, tel) is the cockpit's path check (steer.py's path_refusal) or None; thread=False: the tests call step()."""

    def __init__(self, opener=urllib.request.urlopen, clock=time.time, clear=None, thread=True):
        self.opener, self.clock, self.clear, self.thread = opener, clock, clear, thread
        self.lock = threading.Lock()
        self.routes = {}               # n -> the drone's latest route (flying or ended)
        self.running = False

    # ---- asked for by steer.py
    def start(self, body):
        """POST /command/route: (ok, said). The first leg is sent at once, so a refusal comes straight back."""
        try:
            n, name, points, loop, end, by = read(body)
        except Refused as e:
            return False, str(e)
        st = drones.status(n, opener=self.opener)
        d = next(x for x in drones.enabled() if x["n"] == n)
        if st is None:
            return False, f"{d['name']}'s cockpit is not answering"
        if not st.get("auto", True):
            return False, f"{d['name']} is set to MANUAL: switch it to AUTO first"
        if st.get("steering"):
            return False, "a pilot is steering it"
        busy = self._busy(n)
        if busy:
            return False, f"{d['name']} is {busy}: stop that first"
        tel = st.get("tel") or {}
        if self.clear and tel.get("lat") is not None:
            legs = list(zip([(tel["lat"], tel["lon"], points[0][2])] + points, points))
            if loop and len(points) > 1:
                legs.append((points[-1], points[0]))          # and back round to the first
            for i, (a, b) in enumerate(legs):
                why = self.clear([a[:2], b[:2]], b[2], tel)   # "leg 1 passes too close to the ground (3 m clear): ..."
                if why:
                    return False, f"leg {i + 1} {why.removeprefix('leg 1 ').split(':')[0]}: fly it higher"
        self.stop(n, by, hold=False, reason="a new route replaced it")
        route = {"id": uuid.uuid4().hex[:8], "drone": n, "drone_name": d["name"], "name": name, "waypoints": points,
                 "loop": loop, "end": end, "by": by, "index": 0, "lap": 1, "state": FLYING, "reason": "",
                 "started": self.clock(), "ended": None, "sent": None, "last_seen": st.get("last") or "",
                 "cot_at": 0.0}
        with self.lock:
            self.routes[n] = route
        why = self._send(route, tel)
        if why:
            return False, why
        self._publish(route)
        self._run()
        return True, f"{d['name']}: flying {name}, {len(points)} waypoint{'s' * (len(points) > 1)}"

    def stop(self, n, by="command view", hold=True, reason=None):
        """POST /command/route/stop: ends the drone's route; hold: the drone is told to hold where it is."""
        with self.lock:
            r = self.routes.get(n)
            if not r or r["state"] != FLYING:
                return False, "no route flying"
        self._end(r, STOPPED, reason or f"stopped by {by}")
        if hold:
            drones.send_task(n, "/cmd", {"name": "hold", "by": by}, opener=self.opener)
        return True, "route stopped" + (", holding" if hold else "")

    def status(self, n):
        """The drone's route for the command view's state: None, or {id, name, waypoints, index, total, lap, loop,
        end, state, reason, by}."""
        with self.lock:
            r = self.routes.get(n)
            if not r:
                return None
            return {**{k: r[k] for k in ("id", "name", "loop", "end", "state", "reason", "by", "index", "lap", "started", "ended")},
                    "waypoints": [list(p) for p in r["waypoints"]], "total": len(r["waypoints"])}

    # ---- moving routes on
    def _run(self):
        if not self.thread or self.running:
            return
        self.running = True

        def loop():
            while True:
                time.sleep(EVERY)
                try:
                    self.step()
                except Exception as e:          # a route must never stop the command view
                    print(f"  routes: {type(e).__name__}: {e}", flush=True)

        threading.Thread(target=loop, daemon=True).start()

    def step(self):
        with self.lock:
            live = [r for r in self.routes.values() if r["state"] == FLYING]
        for r in live:
            self._step(r)

    def _step(self, r):
        n, now = r["drone"], self.clock()
        st = drones.status(n, opener=self.opener)
        if st is None:
            return                              # a cockpit that missed one answer: try again next time
        tel, last = st.get("tel") or {}, st.get("last") or ""
        if not st.get("auto", True):
            return self._end(r, STOPPED, "it was set to MANUAL")
        if st.get("steering"):
            return self._end(r, STOPPED, "a pilot took the sticks")
        busy = self._busy(n)
        if busy:
            return self._end(r, STOPPED, f"it is {busy}")
        if tel.get("mode") in search_run.AUTOPILOT_OWN:
            return self._end(r, STOPPED, f"the drone went to {tel['mode'].lower()}")
        if last != r["last_seen"]:
            r["last_seen"] = last
            mine = f"goto from {r['goto_by']}"
            if last.startswith("goto: refused"):
                return self._end(r, STOPPED, last[6:80])
            if last.startswith(OTHERS) or (last.startswith("goto from ") and not last.startswith(mine)):
                return self._end(r, STOPPED, "another command took over: " + last[:60])
        if now - r["cot_at"] > COT_AGAIN:
            self._publish(r)
        if tel.get("lat") is None:
            return
        lat, lon, alt = r["waypoints"][r["index"]]
        gap = search_run.metres((lat, lon), (tel["lat"], tel["lon"]))
        if gap <= ARRIVED and abs((tel.get("height") or 0.0) - alt) <= HEIGHT_OK:
            return self._arrived(r, tel)
        if gap < r["best_gap"] - 2.0:
            r["best_gap"], r["gained_at"] = gap, now
        if now - r["gained_at"] > STUCK:
            return self._end(r, STOPPED, f"waypoint {r['index'] + 1}: no nearer in {STUCK:.0f} s")
        if now - r["leg_started"] > r["leg_limit"]:
            return self._end(r, STOPPED, f"waypoint {r['index'] + 1} not reached in {r['leg_limit']:.0f} s")

    def _arrived(self, r, tel):
        if r["index"] + 1 < len(r["waypoints"]):
            r["index"] += 1
        elif r["loop"]:
            r["index"], r["lap"] = 0, r["lap"] + 1
        else:
            if r["end"] == "home":
                ok, said = drones.send_task(r["drone"], "/cmd", {"name": "home", "by": r["by"]}, opener=self.opener)
                return self._end(r, DONE, "flying home" if ok else f"done, but home was refused: {said}")
            return self._end(r, DONE, "holding at the last waypoint")
        self._send(r, tel)                  # a refused leg ends the route, with the cockpit's reason

    def _send(self, r, tel):
        """The current waypoint as a /goto to the drone's own cockpit. Returns why it was refused (and ends the
        route), or None."""
        lat, lon, alt = r["waypoints"][r["index"]]
        r["goto_by"] = f"{r['by']} (route {r['name']})"[:40]
        ok, said = drones.send_task(r["drone"], "/goto", {"lat": lat, "lon": lon, "alt": alt, "by": r["goto_by"]},
                                    opener=self.opener)
        if not ok:
            # drones.send_task reports only the HTTP code (409); the cockpit's reason is on its /status "last" line
            last = str((drones.status(r["drone"], opener=self.opener) or {}).get("last") or "")
            reason = last.removeprefix("goto: refused, ") if last.startswith("goto: refused, ") else said
            why = f"waypoint {r['index'] + 1} refused: {reason}"
            self._end(r, STOPPED, why)
            return why
        now = self.clock()
        here = (tel["lat"], tel["lon"]) if tel.get("lat") is not None else (lat, lon)
        dist = search_run.metres(here, (lat, lon))
        r.update(sent=r["index"], leg_started=now, leg_limit=dist / SLOWEST + GRACE, best_gap=dist, gained_at=now,
                 last_seen=f"goto from {r['goto_by']}")
        return None

    def _end(self, r, state, reason):
        with self.lock:
            if r["state"] != FLYING:
                return
            r.update(state=state, reason=reason, ended=self.clock())
        _post(HUB + "/objects/delete", {"uid": f"cmd.route.{r['id']}", "by": r["by"]}, self.opener)

    def _publish(self, r):
        r["cot_at"] = self.clock()
        _post(HUB + "/objects", {"xml": cot(r, self.clock()), "by": r["by"]}, self.opener)

    def _busy(self, n):
        """'searching' or 'looking again' when the drone's cockpit has one of those flying, else None."""
        base = drones.cockpit(n)
        s = ((_get(base + "/search", self.opener) or {}).get("search") or {})
        if str(s.get("state") or "").upper() in ("APPROVED", "FLYING"):
            return "searching"
        if str((_get(base + "/look", self.opener) or {}).get("state") or "") == "flying":
            return "looking again"
        return None
