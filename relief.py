"""Relief handoff: when one drone's search ends early because its battery ran low (or it went home), another drone
that is up in the air, idle and well charged is asked to fly the lanes it left. Batteries last about 25 minutes (15 in
the cold), so a long search over a big area often needs a second drone to finish it.

Runs inside picture.py (watch(), in its main gather). Every few seconds it reads each drone's GET /search; a search
that ended STOPPED/FAILED with "remaining" waypoints (search_run.py fills them in only when it ended for low battery
or a trip home) is offered to the best free drone as a relief search: POST /search/request with the same area and
height and exactly those waypoints. That request only waits as PENDING in the relief drone's cockpit; the person
there must still press Approve, and the cockpit makes all its usual checks then (path_refusal along the whole
route, goto_refusal for each waypoint). Nothing here ever approves or flies anything.
Every phone hears it by GeoChat: "X500-2 can take over X500's remaining 3 lanes: approve in its cockpit", or that no
drone is free yet. The drone with the low battery keeps its own behaviour: this never touches it.
"""
import asyncio
import json
import time
import urllib.request

import drones
import search_run
import tak_search

MIN_BATTERY = 50          # percent: a drone needs at least this much left to take over someone else's lanes
EVERY = 3.0               # seconds between looks at the drones' searches
WAIT = 600.0              # seconds: a search with lanes left is offered this long; a drone that frees up meanwhile gets it
BUSY = search_run.LIVE    # a drone with a search waiting, approved or flying is not free
NOT_FREE = ("RETURN", "LAND", "TAKE OFF")


def free(tel, search, steering=False):
    """Why this drone cannot take over a search now, or None when it can: it must be flying (armed, in the air, not
    taking off, landing or going home), have no search of its own waiting or flying, nobody steering it, and at least
    MIN_BATTERY % left."""
    tel = tel or {}
    if not (tel.get("armed") and tel.get("in_air")):
        return "not flying"
    if (tel.get("mode") or "") in NOT_FREE:
        return f"in {tel['mode'].lower()}"
    if steering:
        return "a pilot is steering it"
    if (search or {}).get("state") in BUSY:
        return "it has a search of its own"
    battery = tel.get("battery")
    if battery is None or battery < MIN_BATTERY:
        return f"its battery is under {MIN_BATTERY} %"
    return None


def lanes(n):
    return f"{n} lane" if n == 1 else f"{n} lanes"


class Relief:
    """Which ended searches still need a relief drone, and which have been handled. decide() is the whole rule (no
    network); watch() feeds it from the cockpits and does what it says."""

    def __init__(self):
        self.done = set()          # search ids already handed over (or given up on): never asked twice
        self.waiting = {}          # search id -> when it was first found with no drone free (said once)

    def decide(self, drones_now, now=None):
        """drones_now: {n: {"tel", "steering", "search" (GET /search's "search" or None), "callsign"}}.
        Returns [(kind, n_from, n_to, search)]: kind "ask" (request a relief search on n_to) or "none" (say no
        drone is free; n_to None). Each search is asked for once; "none" is said once per search."""
        now = time.time() if now is None else now
        out, taken = [], set()
        for n, d in sorted(drones_now.items()):
            s = d.get("search")
            if not s or s.get("state") not in (search_run.STOPPED, search_run.FAILED) or not s.get("remaining"):
                continue
            sid, ended = s["id"], (s.get("times") or {}).get("ended") or now
            if sid in self.done:
                continue
            if now - ended > WAIT:                   # too long ago (or picture.py restarted since): let it be
                self.done.add(sid)
                self.waiting.pop(sid, None)
                continue
            ready = [(d2["tel"]["battery"], -m) for m, d2 in drones_now.items()       # the fullest; a tie: the lowest n
                     if m != n and m not in taken and free(d2.get("tel"), d2.get("search"), d2.get("steering")) is None]
            if ready:
                best = -max(ready)[1]
                taken.add(best)                      # one relief per drone per look: it is busy once asked
                self.done.add(sid)
                self.waiting.pop(sid, None)
                out.append(("ask", n, best, s))
            elif sid not in self.waiting:
                self.waiting[sid] = now
                out.append(("none", n, None, s))
        return out

    @staticmethod
    def body(search):
        """The relief search's POST /search/request: the same area, height and asker, exactly the waypoints left."""
        name = f"RELIEF {search.get('name') or 'SEARCH'}"[:80]
        return {"polygon": [list(p) for p in search["polygon"]], "height": search["height"],
                "waypoints": [[round(lat, 7), round(lon, 7)] for lat, lon in search["remaining"]],
                "by": "relief", "name": name, "reply_to": search.get("reply_to"), "callsign": search.get("callsign")}

    @staticmethod
    def message(kind, frm, to, search, said=None):
        """The chat line every phone gets."""
        left = lanes(search.get("remaining_lanes") or 1)
        if kind == "ask" and said is None:
            return f"{to} can take over {frm}'s remaining {left}: approve in its cockpit"
        if kind == "ask":
            return f"{to} could not take over {frm}'s remaining {left}: {said}"[:200]
        return f"{frm} left {left} unsearched and no drone is free to take over (needs one flying, idle, {MIN_BATTERY} %+)"

    async def watch(self, say, status=drones.status, fetch=tak_search.fetch, ask=None):
        """picture.py's loop: say(text) is a coroutine sending a chat line to every phone."""
        ask = ask or request
        while True:
            try:
                now_drones = {}
                for d in drones.enabled():
                    n = d["n"]
                    st = await asyncio.to_thread(status, n)
                    got = await asyncio.to_thread(fetch, drones.cockpit(n)) if st else None
                    now_drones[n] = {"tel": (st or {}).get("tel") or {}, "steering": bool((st or {}).get("steering")),
                                     "search": (got or {}).get("search"), "callsign": d["callsign"].split()[0]}   # "X500-2", not "(sim)"
                if len(now_drones) > 1:
                    for kind, frm, to, s in self.decide(now_drones):
                        said = None
                        if kind == "ask":
                            ok, said = await asyncio.to_thread(ask, to, self.body(s))
                            said = None if ok else said
                        name = now_drones[to]["callsign"] if to is not None else None
                        text = self.message(kind, now_drones[frm]["callsign"], name, s, said)
                        print(f"  relief: {text}", flush=True)
                        await say(text)
            except Exception as e:             # one bad reading must not end the watch
                print(f"  relief: {type(e).__name__}: {e}", flush=True)
            await asyncio.sleep(EVERY)


def request(n, body, opener=urllib.request.urlopen):
    """POST /search/request to drone n's cockpit. (True, "") when it waits there for Approve, else (False, why)."""
    ok, said = drones.send_task(n, "/search/request", body, opener=opener)
    if not ok:
        return False, said
    try:
        error = json.loads(said).get("error")
    except (ValueError, AttributeError):
        error = None
    return (False, error) if error else (True, "")
