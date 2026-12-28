"""One operator, many drones: the small helpers steer.py, picture.py and the TAK tasking share to find and reach
each simulated drone. Each drone has its own cockpit (steer.py started with DRONE=n, on its own port); picture.py
follows them all. fleet.py says which drones there are; this file only turns that into addresses and lists.
Nothing here flies anything by itself: send_task only asks a drone's own cockpit, which makes its own safety checks.
"""
import json
import urllib.request

import fleet
import tak_shapes


def enabled():
    """The drones being flown, drone 0 first."""
    return [fleet.drone(n) for n in range(fleet.count())]


def flying(opener=urllib.request.urlopen):
    """How many drones drone 0's cockpit says are flown (its GET /fleet), or 1 when it does not answer."""
    try:
        with opener(cockpit(0) + "/fleet", timeout=2) as r:
            return max(1, len(json.loads(r.read()).get("drones") or []))
    except (OSError, ValueError, AttributeError):
        return 1


def cockpit(n):
    """Drone n's cockpit (its steer.py), as picture.py and tak_tasking reach it on this Mac."""
    return f"http://127.0.0.1:{fleet.drone(n)['cockpit_port']}"


def uids():
    """Every drone's TAK uid, so no phone can speak for any of them."""
    return {fleet.drone(n)["uid"] for n in range(fleet.MAX)}     # every drone there could be, flying or not


def sysid(d):
    """The drone's MAVLink system id: PX4 sets MAV_SYS_ID to its instance + 1."""
    return d.get("sysid", d["n"] + 1)


def listing():
    """The enabled drones for the cockpit page's switcher (GET /fleet)."""
    return [{k: d[k] for k in ("n", "name", "callsign", "uid", "cockpit_port")} for d in enabled()]


def sibling_origins(me):
    """The other enabled cockpits' page origins: the only websites allowed to read this cockpit's /status, so each
    cockpit page can show where the other drones are. Listed one by one: never a wildcard."""
    return frozenset(f"http://{host}:{d['cockpit_port']}" for d in enabled() if d["n"] != me
                     for host in ("localhost", "127.0.0.1"))


def status(n, opener=urllib.request.urlopen):
    """Drone n's cockpit /status as a dict; None when that cockpit is not answering."""
    try:
        with opener(cockpit(n) + "/status", timeout=2) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def send_task(n, path, body, opener=urllib.request.urlopen):
    """Asks drone n's cockpit to do something: path "/goto" ({lat, lon, alt, by}) or "/cmd" ({name}). The cockpit
    makes its own safety checks and may refuse. Blocks up to 3 s. Returns (ok, what the cockpit said)."""
    req = urllib.request.Request(cockpit(n) + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with opener(req, timeout=3) as r:
            return True, r.read().decode("utf-8", "replace")[:200] or "sent"
    except OSError as e:                  # urllib's HTTPError (a refusal, e.g. 409) and URLError are both OSErrors
        return False, f"{fleet.drone(n)['name']}'s cockpit did not take it: {getattr(e, 'code', '') or e}"


class Feed:
    """What picture.py keeps about one of the other drones (n >= 1; drone 0 keeps its own fields in Picture):
    its latest reading, its CoT event, and its trail and home, drawn under its own uid."""

    def __init__(self, d):
        self.d, self.uid, self.name, self.callsign = d, d["uid"], d["name"], d["callsign"]
        self.tel, self.steering, self.xml = None, False, None
        self.trail, self.home_at = tak_shapes.Trail(), None


def summary(d, tel):
    """One drone for picture.py's /entities "drones" list."""
    tel = tel or {}
    return {"n": d["n"], "uid": d["uid"], "callsign": d["callsign"], "name": d["name"], "cockpit_port": d["cockpit_port"],
            "live": tel.get("lat") is not None, **{k: tel.get(k) for k in ("lat", "lon", "height", "amsl", "heading", "mode", "in_air")}}
