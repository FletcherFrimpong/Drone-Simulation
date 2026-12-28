"""Keep the drones apart: picture.py reads every drone's cockpit /status four times a second, predicts where each pair
will be over the next few seconds from their positions and velocities, and when two drones in the air are about to
come too close it tells one of them to hold its spot, and tells the team by GeoChat why.

Why: in the first live two-drone test, drones parked 5 m apart came within 3.5 m of each other while climbing to their
search strips, and nothing would have stopped them touching.

    too close     within 8 m across the ground AND 4 m in height, at any moment in the next 5 s, while getting nearer
    who holds     the higher-numbered drone (drone 0 has right of way), unless a pilot is steering it (never fight a
                  pilot), it is landing or flying home (the autopilot's or the pilot's choice, maybe a battery
                  failsafe), or it is already still (holding it would change nothing): then the other one
    how often     one hold per pair per conflict; the pair is watched again only once they are 15 m apart or one of
                  them has landed

It is deliberately cautious: it only ever sends "hold" (stop where you are), never a move; never to a drone on the
ground; and the cockpit checks again itself (refusal(), called by steer.py for a hold sent BY this monitor), so a pilot
who took the sticks a moment ago is never overridden. Every decision goes to separation.log (one JSON line each).
"""
import asyncio
import json
import math
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import drones
import fleet
import geo

LOG = Path(__file__).parent / "separation.log"     # *.log is never committed
BY = "separation"          # the "by" on this monitor's POST /cmd hold, so the cockpit knows to check refusal()
HORIZON = 5.0              # seconds looked ahead
ACROSS = 8.0               # metres across the ground ...
UPDOWN = 4.0               # ... and in height: closer than both at once is too close
REARM = 15.0               # metres apart before the same pair can be held again
CLOSING = 0.5              # m/s: slower than this the pair is not getting nearer (two drones climbing side by side
#                            after a take-off are steady, not converging), and holding one would change nothing
STILL = 0.3                # m/s: a drone slower than this is already still
EVERY = 0.25               # seconds between readings
GIVES_WAY = ("LAND", "RETURN")    # the autopilot's or the pilot's choice (a failsafe, maybe): never held over


GIVE_WAY_S = 5.0        # seconds after Land or Fly home is pressed: the autopilot's mode may not show it yet


def refusal(tel, steering, last_cmd=None, now=None):
    """Why the separation monitor may not tell this drone to hold, or None. steer.py asks the same before it obeys,
    so the cockpit has the last word: steering is the pilot's sticks (or a take-over in progress); last_cmd is the
    cockpit's last command (name, time), so a Land or Fly home just pressed is never undone before its mode shows."""
    tel = tel or {}
    if steering or tel.get("steering"):
        return "a pilot is steering"
    if last_cmd and last_cmd[0] in ("land", "home") and (now or time.time()) - last_cmd[1] < GIVE_WAY_S:
        return f"it was just told to {'land' if last_cmd[0] == 'land' else 'fly home'}"
    if not (tel.get("armed") and tel.get("in_air")):
        return "it is on the ground"
    if tel.get("mode") in GIVES_WAY:
        return f"it is in {tel['mode'].lower()}"
    return None


def state(tel, flat):
    """(position, velocity) in metres and m/s, (east, north, up), from a /status "tel"; None if anything is missing.
    Up is the height above sea level: each drone's "height" is above its own take-off spot, which differ."""
    try:
        east, north = flat.metres(tel["lat"], tel["lon"])
        p, v = (east, north, float(tel["amsl"])), (float(tel["ve"]), float(tel["vn"]), float(tel["climb"]))
    except (KeyError, TypeError, ValueError):
        return None
    return (p, v) if all(math.isfinite(x) for x in (*p, *v)) else None


def closest_approach(p, v, horizon=HORIZON):
    """For a pair's relative position p and velocity v (each (east, north, up), b minus a): the moment in the next
    `horizon` seconds they are nearest, and how far apart then. Returns (t, across, updown, distance)."""
    vv = sum(x * x for x in v)
    t = 0.0 if vv < 1e-9 else min(horizon, max(0.0, -sum(a * b for a, b in zip(p, v)) / vv))
    at = [a + b * t for a, b in zip(p, v)]
    return t, math.hypot(at[0], at[1]), abs(at[2]), math.sqrt(sum(x * x for x in at))


def first_conflict(p, v, horizon=HORIZON, across=ACROSS, updown=UPDOWN):
    """The first moment in [0, horizon] s when the pair is within `across` m across the ground and `updown` m in
    height at once (a flat cylinder around one drone), or None. Exact: each test holds over one span of time."""
    lo, hi = 0.0, horizon
    a = v[0] ** 2 + v[1] ** 2                     # across: |p + v t|^2 < across^2, a quadratic in t
    b = 2 * (p[0] * v[0] + p[1] * v[1])
    c = p[0] ** 2 + p[1] ** 2 - across ** 2
    if a < 1e-9:
        if c >= 0:
            return None
    else:
        disc = b * b - 4 * a * c
        if disc <= 0:
            return None
        root = math.sqrt(disc)
        lo, hi = max(lo, (-b - root) / (2 * a)), min(hi, (-b + root) / (2 * a))
    if abs(v[2]) < 1e-9:                          # height: |p + v t| < updown, a straight line in t
        if abs(p[2]) >= updown:
            return None
    else:
        t1, t2 = sorted(((-updown - p[2]) / v[2], (updown - p[2]) / v[2]))
        lo, hi = max(lo, t1), min(hi, t2)
    return lo if lo < hi else None


@dataclass
class Conflict:
    """One pair about to come too close, and what the monitor decided."""
    a: int                     # drone numbers, a < b
    b: int
    t: float                   # seconds until nearest
    across: float              # metres apart across the ground then
    updown: float              # and in height
    hold: int | None           # the drone to hold; None: neither may be (both steered, landing, ...)
    why: str                   # why that one (or why neither)

    def message(self, sent=None):
        """The GeoChat line for the team. sent: (ok, what the cockpit said) once the hold was sent."""
        na, nb = fleet.drone(self.a)["name"], fleet.drone(self.b)["name"]
        head = (f"Too close: {na} and {nb} will be {self.across:.0f} m apart ({self.updown:.0f} m in height) "
                f"in {self.t:.0f} s.")
        if self.hold is None:
            return f"{head} Neither was held ({self.why}): pilots, keep them apart."
        held = fleet.drone(self.hold)["name"]
        if sent is not None and not sent[0]:
            return f"{head} {held} was told to hold but did not take it ({sent[1]}): pilots, keep them apart."
        return f"{head} {held} told to hold ({self.why})."


class Monitor:
    """Decides, from every drone's /status, which pairs are about to come too close and which drone of each holds.
    Pure: nothing is sent from here (watch() sends), so the decisions can be tested without drones."""

    def __init__(self, horizon=HORIZON, across=ACROSS, updown=UPDOWN, rearm=REARM, closing=CLOSING):
        self.horizon, self.across, self.updown, self.rearm, self.closing = horizon, across, updown, rearm, closing
        self.latched = {}      # (a, b) -> when that pair's conflict was acted on: not again until they part

    def check(self, statuses, now=None):
        """statuses: {n: that drone's /status (a dict with "tel" and "steering"), or None when it did not answer}.
        Returns the new conflicts [Conflict], one per pair, each to be acted on once."""
        now = time.time() if now is None else now
        tels = {n: (s or {}).get("tel") for n, s in statuses.items()}
        anchor = next((t for t in tels.values() if t and t.get("lat") is not None), None)
        if anchor is None:
            return []
        flat = geo.Flat(anchor["lat"], anchor["lon"])
        up = {}                # the drones in the air with a full reading: n -> (position, velocity)
        for n, tel in tels.items():
            st = state(tel, flat) if tel and tel.get("armed") and tel.get("in_air") else None
            if st:
                up[n] = st
        for pair in list(self.latched):
            if any(tels.get(n) is not None and not (tels[n].get("armed") and tels[n].get("in_air")) for n in pair):
                del self.latched[pair]                # one has landed: a cockpit not answering keeps the latch
        found = []
        ns = sorted(up)
        for i, a in enumerate(ns):
            for b in ns[i + 1:]:
                p = [y - x for x, y in zip(up[a][0], up[b][0])]
                v = [y - x for x, y in zip(up[a][1], up[b][1])]
                danger = self.danger(p, v)
                if (a, b) in self.latched:
                    if math.dist(up[a][0], up[b][0]) > self.rearm and not danger:
                        del self.latched[(a, b)]      # parted, and not heading back: the next conflict is a new one
                    continue
                if not danger:
                    continue
                t, across, updown, _ = closest_approach(p, v, self.horizon)
                hold, why = self.choose(a, b, statuses, up)
                self.latched[(a, b)] = now
                found.append(Conflict(a, b, t, across, updown, hold, why))
        return found

    def danger(self, p, v):
        """Whether a pair (relative position p, velocity v) will be too close within the horizon AND is getting
        nearer: two drones side by side but steady are not parted by holding either."""
        if first_conflict(p, v, self.horizon, self.across, self.updown) is None:
            return False
        gap = math.sqrt(sum(x * x for x in p))
        return gap < 1e-6 or sum(x * y for x, y in zip(p, v)) / gap <= -self.closing

    @staticmethod
    def choose(a, b, statuses, up):
        """Which of the pair holds: b (the higher number gives way) unless it may not or need not, then a."""
        reasons = []
        for n in (b, a):
            name = fleet.drone(n)["name"]
            s = statuses.get(n) or {}
            why = refusal(s.get("tel"), s.get("steering"))
            if why is None and math.hypot(*up[n][1]) < STILL:
                why = "it is already still"
            if why is None:
                return n, ("it gives way" if n == b else reasons[0])
            reasons.append(f"{name}: {why}")
        return None, "; ".join(reasons)


def record(conflict, sent, said, log=LOG, now=None):
    """One JSON line in separation.log: the pair, how close, who was held and what the team was told."""
    line = {"time": round(time.time() if now is None else now, 3), "a": conflict.a, "b": conflict.b,
            "t": round(conflict.t, 1), "across": round(conflict.across, 1), "updown": round(conflict.updown, 1),
            "hold": conflict.hold, "why": conflict.why, "sent": list(sent) if sent else None, "said": said}
    try:
        with open(log, "a") as f:
            f.write(json.dumps(line) + "\n")
    except OSError:
        pass                                       # a full disk must not stop the monitor


async def act(conflict, send, say, send_task=drones.send_task, log=LOG):
    """Does what one Conflict says: the hold (through the drone's own cockpit, which checks refusal() itself), the
    GeoChat warning to every phone, the log line."""
    sent = None
    if conflict.hold is not None:
        sent = await asyncio.to_thread(send_task, conflict.hold, "/cmd", {"name": "hold", "by": BY})
    text = conflict.message(sent)
    print(f"  separation: {text}", flush=True)
    record(conflict, sent, text, log)
    await send(say(text))


async def watch(send, say, status=drones.status, send_task=drones.send_task, every=EVERY, log=LOG):
    """picture.py's separation loop (only with two or more drones): reads every drone's cockpit four times a second
    and acts on each new conflict. send(xml): to every phone; say(text): a GeoChat line as CoT XML."""
    ns = [d["n"] for d in drones.enabled()]
    if len(ns) < 2:
        return
    monitor = Monitor()
    while True:
        try:
            got = await asyncio.gather(*(asyncio.to_thread(status, n) for n in ns))
            for conflict in monitor.check(dict(zip(ns, got))):
                await act(conflict, send, say, send_task, log)
        except Exception:                          # a bug here must not end picture.py's other work
            traceback.print_exc()
        await asyncio.sleep(every)
