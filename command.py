"""The command view: every drone, the team, the searches, the finds and what has happened, on one screen, the way
Anduril's Lattice shows a whole operation. Served by drone 0's cockpit (steer.py) at http://localhost:8091/command.

    GET  /command/state    everything at once, gathered from each drone's cockpit and from picture.py (see state())
    POST /command/act      {drone, do, ...}: an action on one drone, passed to that drone's own cockpit (see act())

Nothing here flies anything itself: each action goes to the drone's own cockpit, which makes its usual safety checks
and writes the audit log, exactly as if its own page had asked. The command view adds no powers of its own.
"""
import json
import threading
import time
import urllib.request

import audit
import drones
import fleet_tasking
import launcher
import routes
import search_plan
import tak_search

LAUNCHER = launcher.Launcher()           # "+ Drone": another simulated drone while the session runs
TAKEOFF_WAIT = 30                         # seconds a drone gets to climb before its part of a search is asked for

TEAM = "http://127.0.0.1:8092/team"      # picture.py: the people on iTAK / ATAK, their chat and emergency beacons
FINDS = "http://127.0.0.1:8092/finds"    # picture.py: possible people the cameras spotted
TIMELINE = 60                            # audit events shown
# what the timeline shows, and how it says it
SAID = {
    "takeoff": "took off", "land": "landed", "command": "command", "goto": "sent to a point", "goto_refused": "refused a goto",
    "search_request": "search asked for", "search_approve": "search approved", "search_approve_refused": "approve refused",
    "search_refuse": "search turned down", "search_stop": "search stopped", "search_end": "search ended",
    "look": "look again", "look_stop": "look stopped", "mark": "find marked", "find": "new find",
    "emergency": "EMERGENCY", "place": "moved place", "relief": "relief offered", "separation": "kept apart",
    "task": "task from a phone", "sticks": "pilot took the sticks", "search": "search", "battery_swap": "battery swapped",
    "route": "route sent", "route_stop": "route stopped",       # routes.py
}
# the actions the command view may pass on, and to which cockpit path
ACTIONS = {"hold": ("/cmd", {"name": "hold"}), "home": ("/cmd", {"name": "home"}), "land": ("/cmd", {"name": "land"}),
           "takeoff": ("/cmd", {"name": "takeoff"}), "goto": ("/goto", {}),
           "auto": ("/mode", {"auto": True}), "manual": ("/mode", {"auto": False}),
           "approve": ("/search/approve", {}), "refuse": ("/search/refuse", {}), "stop": ("/search/stop", {}),
           "look": ("/look", {}), "look_stop": ("/look/stop", {})}


def _get(url, opener):
    try:
        with opener(url, timeout=2) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def drone_card(d, status, search):
    """One drone for the asset list and the map."""
    tel = (status or {}).get("tel") or {}
    s = (search or {}).get("search")
    moving = (tel.get("speed") or 0) > 0.5
    task = "no link" if status is None else "on the ground" if not tel.get("in_air") else "flying" if moving else "hovering"
    live = str((s or {}).get("state") or "").lower()
    if live in ("pending", "flying", "paused"):
        task = {"pending": "search waiting for approval", "flying": "searching", "paused": "search paused"}[live]
    elif (status or {}).get("steering"):
        task = "pilot has the sticks"
    elif moving and "on its way" in str((status or {}).get("last") or ""):
        task = "flying to a point"
    elif tel.get("mode") in ("RTL", "RETURN"):
        task = "going home"
    elif tel.get("mode") == "LAND":
        task = "landing"
    return {
        "n": d["n"], "name": d["name"], "callsign": d["callsign"], "cockpit": d["cockpit_port"], "live": bool(tel.get("lat")),
        "auto": (status or {}).get("auto", True),
        "task": task, "last": (status or {}).get("last"),
        **{k: tel.get(k) for k in ("lat", "lon", "height", "clear", "amsl", "heading", "speed", "mode", "in_air", "battery", "flight",
                                       # real readings for the health panel (ops_layer.js): None when the autopilot has not said
                                       "climb", "roll", "pitch", "sats", "fix", "throttle", "battery_v", "battery_a",
                                       "battery_min", "faults", "armed", "home_ll",
                                       "vn", "ve", "yaw_rate")},     # velocities and turn rate: the camera view glides between readings
        "search": None if not s else {**{k: s.get(k) for k in ("id", "name", "polygon", "route", "progress", "pod",
                                                               "pod_expected", "by", "approved_by")}, "state": live},
        "covered": (search or {}).get("covered") or [],
    }


def timeline(last=TIMELINE, path=None):
    """The latest audit events, newest first, each as {t, kind, said, drone, by, lat, lon, detail}."""
    out = []
    for e in reversed(audit.read(last=last, path=path)):
        detail = e.get("said") or e.get("reason") or e.get("name") or e.get("to") or e.get("state") or ""
        out.append({"t": e["t"], "kind": e.get("kind"), "said": SAID.get(e.get("kind"), str(e.get("kind")).replace("_", " ")),
                    "drone": e.get("drone"), "by": e.get("by") or e.get("approved_by") or e.get("who"),
                    "lat": e.get("lat"), "lon": e.get("lon"), "detail": str(detail)[:80]})
    return out


def state(now=None, opener=urllib.request.urlopen, audit_path=None):
    """Everything the command view draws, in one answer."""
    now = now or time.time()
    fleet = []
    for d in drones.enabled():
        fleet.append({**drone_card(d, drones.status(d["n"], opener=opener),
                                   tak_search.fetch(drones.cockpit(d["n"]), opener=opener)),
                      "route": ROUTES.status(d["n"])})      # routes.py: its waypoint route, flying or last ended
    team = _get(TEAM, opener) or {"people": [], "chat": [], "hub": False}
    finds = _get(FINDS, opener) or {}
    people = [p for p in team.get("people") or [] if p.get("lat") is not None and abs(p["lat"]) + abs(p["lon"]) > 0.001]
    return {"now": now, "drones": fleet, "people": people, "away": len(team.get("people") or []) - len(people),
            "chat": (team.get("chat") or [])[-20:], "alerts": team.get("alerts") or [], "hub": "hub" not in team,
            "finds": finds.get("finds") or [], "timeline": timeline(path=audit_path),
            "launch": LAUNCHER.status(), "mission": MISSION.status()}


def act(body, opener=urllib.request.urlopen):
    """POST /command/act {drone, do, by, id?, lat?, lon?}: one action on one drone, passed to its own cockpit (which
    checks it and logs it). Returns (ok, said). Unknown drones or actions are refused here."""
    n, do = body.get("drone"), body.get("do")
    numbers = {d["n"] for d in drones.enabled()}
    if not isinstance(n, int) or n not in numbers:
        return False, "no such drone"
    if do not in ACTIONS:
        return False, "not an action the command view offers"
    path, extra = ACTIONS[do]
    by = str(body.get("by") or "command view").strip()[:40] or "command view"
    payload = {**extra, "by": by}
    if do in ("approve", "refuse", "stop"):
        if not isinstance(body.get("id"), str):
            return False, "which search?"
        payload["id"] = body["id"]
    if do == "goto":
        try:
            payload.update(lat=float(body["lat"]), lon=float(body["lon"]), alt=float(body.get("alt") or 20))
        except (KeyError, TypeError, ValueError):
            return False, "where to?"
    if do == "look":
        try:
            payload.update(lat=float(body["lat"]), lon=float(body["lon"]))
        except (KeyError, TypeError, ValueError):
            return False, "where should it look?"
        if "find" in body:
            payload["find"] = body["find"]
    ok, said = drones.send_task(n, path, payload, opener=opener)
    try:                                  # the search and look routes answer 200 with {"error": why} when they refuse
        answer = json.loads(said)
    except ValueError:
        return ok, said
    if isinstance(answer, dict) and answer.get("error"):
        return False, str(answer["error"])
    return ok, str(answer.get("said") or "done") if isinstance(answer, dict) else "done"


class Mission:
    """A search drawn on the command view's map, for one drone or shared between several: drones on the ground take
    off first, the area is cut into one strip per drone (search_plan.split, sized by battery, as SEARCH ALL from iTAK
    is), and each drone's cockpit is asked for its strip and then for its approval, in the operator's name. Each
    cockpit makes all its usual checks and may refuse its strip; the others still fly."""

    def __init__(self, opener=urllib.request.urlopen, sleep=time.sleep, clock=time.time):
        self.opener, self.sleep, self.clock = opener, sleep, clock
        self.lock = threading.Lock()
        self.state = {"state": "idle", "said": "", "lines": []}

    def status(self):
        with self.lock:
            return {**self.state, "lines": list(self.state["lines"])}

    def _say(self, line, state=None):
        with self.lock:
            self.state["lines"].append(line)
            self.state["said"] = line
            if state:
                self.state["state"] = state

    def start(self, body, wait=False):
        """POST /command/search {polygon: [[lat, lon], ...], height, drones: [n, ...] or "all", by, name}. (ok, said)."""
        corners = body.get("polygon")
        if not isinstance(corners, list) or not 3 <= len(corners) <= 64:
            return False, "draw at least 3 corners"
        try:
            polygon = [(float(c[0]), float(c[1])) for c in corners]
            height = float(body.get("height") or 20)
        except (TypeError, ValueError, IndexError):
            return False, "the area is not readable"
        enabled = {d["n"]: d for d in drones.enabled()}
        statuses = {n: drones.status(n, opener=self.opener) for n in enabled}
        wanted = body.get("drones")
        if wanted == "all":
            chosen = [n for n in enabled if statuses[n] and statuses[n].get("auto", True) and statuses[n].get("tel")]
        elif isinstance(wanted, list) and wanted and all(isinstance(n, int) and n in enabled for n in wanted):
            chosen = list(dict.fromkeys(wanted))
        else:
            return False, "choose a drone, or all"
        manual = [enabled[n]["name"] for n in chosen if statuses[n] and not statuses[n].get("auto", True)]
        if manual:
            return False, f"{', '.join(manual)} is set to MANUAL: switch it to AUTO first"
        if not chosen:
            return False, "no drone is on AUTO and answering"
        try:
            tels = {n: (statuses[n] or {}).get("tel") or {} for n in chosen}
            fleet = [enabled[n] for n in chosen]
            parts = search_plan.split(polygon, len(chosen), height, weights=fleet_tasking.battery_weights(fleet, tels)) \
                if len(chosen) > 1 else [{"strip": polygon}]
        except ValueError as e:
            return False, str(e)
        with self.lock:
            if self.state["state"] == "starting":
                return False, "a search is still being started"
            self.state = {"state": "starting", "said": "", "lines": []}
        by = str(body.get("by") or "command view").strip()[:40] or "command view"
        name = str(body.get("name") or "SEARCH").strip()[:30] or "SEARCH"
        t = threading.Thread(target=self._go, args=(chosen, parts, tels, height, by, name, enabled), daemon=True)
        t.start()
        if wait:
            t.join()
        who = ", ".join(enabled[n]["name"] for n in chosen)
        return True, f"starting: {who}" + (f", {len(chosen)} strips" if len(chosen) > 1 else "")

    def _go(self, chosen, parts, tels, height, by, name, enabled):
        grounded = [n for n in chosen if not tels[n].get("in_air")]
        for n in grounded:
            ok, said = drones.send_task(n, "/cmd", {"name": "takeoff", "by": by}, opener=self.opener)
            self._say(f"{enabled[n]['name']}: taking off" if ok else f"{enabled[n]['name']}: {said}")
        if grounded:
            end = self.clock() + TAKEOFF_WAIT
            while self.clock() < end:
                up = [n for n in grounded if ((drones.status(n, opener=self.opener) or {}).get("tel") or {}).get("height", 0) > 4]
                if len(up) == len(grounded):
                    break
                self.sleep(1)
        flying = 0
        for k, (n, part) in enumerate(zip(chosen, parts)):
            label = f"{enabled[n]['name']}" + (f" (strip {k + 1} of {len(parts)})" if len(parts) > 1 else "")
            request = {"polygon": [list(p) for p in part["strip"]], "height": height, "by": by, "name": name,
                       "transit_offset_m": k * fleet_tasking.TRANSIT_STEP}
            ok, said = drones.send_task(n, "/search/request", request, opener=self.opener)
            answer = _json(said)
            if not ok or answer.get("error"):
                self._say(f"{label}: refused, {answer.get('error') or said}")
                continue
            sid = (answer.get("search") or {}).get("id")
            ok, said = drones.send_task(n, "/search/approve", {"id": sid, "by": by}, opener=self.opener)
            answer = _json(said)
            if not ok or answer.get("error"):
                self._say(f"{label}: waiting, {answer.get('error') or said} (approve it on its card)")
                continue
            flying += 1
            self._say(f"{label}: searching")
        self._say(f"{flying} of {len(chosen)} searching", "done" if flying else "failed")


def _json(text):
    try:
        answer = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return answer if isinstance(answer, dict) else {}


MISSION = Mission()
# routes.py: waypoint routes, each leg a /goto to that drone's own cockpit. steer.py sets ROUTES.clear to its path
# check (path_refusal) so a route that would pass too close to the ground is refused before it starts.
ROUTES = routes.Routes()
