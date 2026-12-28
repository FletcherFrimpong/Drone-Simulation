"""Follow the ground: heights for a search route so the drone keeps the same height above the ground under it.

A search flown at one fixed height above take-off is wrong on hills: over a valley the drone is too high (people are
a few pixels), over a ridge too low (or into it). follow() turns the planner's route into waypoints a point every
SPACING metres or less, each with its own height above take-off, so the drone flies at the search height above the
ground beneath it, with three rules on top:

- climbs and descents stay gentle, at most CLIMB metres up or down per metre along the track, and the drone climbs
  ahead of a rise rather than into it (it looks along the whole route, both ways);
- never closer to the ground than steer.py's goto rule (CLEAR metres between the drone's legs and the ground), and
  never under LOW or over HIGH above take-off (steer.py's GOTO_LOW and GOTO_HIGH, which every goto must pass);
- where the ground rises so high that even the clearance rule would need more than HIGH, the route is refused.

Where the search height would need more than HIGH, the drone flies at HIGH: nearer the ground than asked, still clear.
Over a hollow too narrow to dive into at CLIMB, or deeper than LOW allows, it stays higher than asked.

    points = terrain.follow(route, height, ground, base)    # [(lat, lon, metres above take-off), ...]
    route: [(lat, lon), ...]; height: metres above the ground; base: the take-off spot's height above sea level
    (the autopilot's amsl - height); ground(lat, lon): the ground's height above sea level there (ground.py's
    heights, the same sea level as the autopilot's amsl), or None where it is not known. Raises Refused (a ValueError)
    with a reason in plain words.

On level ground the waypoints a straight line would fly the same are dropped, so a flat search is flown exactly as
planned; on slopes only the points that change the climb are kept, never more than SPACING apart where the ground
bends. The route's own corners are always kept.
"""
import math

import geo

SPACING = 22.0      # metres: the most between waypoints where the height has to change (the brief: every 20 to 25 m)
FINE = 5.0          # metres: the ground is read this often along the track, for the clearance and climb rules
CLIMB = 0.2         # metres up or down per metre along: 1 m in 5 m, gentle for a camera and the autopilot
CLEAR = 5.0         # metres between the drone's legs and the ground at least: steer.py's GOTO_CLEAR
LOW, HIGH = 10.0, 120.0    # metres above take-off: steer.py's GOTO_LOW and GOTO_HIGH
ON_LEGS = 0.25      # the autopilot's height of the drone standing on the ground is this far above it (steer.ON_LEGS)
SLACK = 1.0         # metres: a waypoint is dropped if the straight line without it stays this close above the profile


class Refused(ValueError):
    """The route cannot follow the ground within the rules; str(e) says why, for the person who asked."""


def _samples(xy):
    """The track read every FINE metres: (east, north, metres along, is a waypoint candidate, is a corner) for each
    point. Candidates are every SPACING metres or less along each leg; corners are the route's own points."""
    out, along = [], 0.0
    for (e0, n0), (e1, n1) in zip(xy, xy[1:]):
        length = math.hypot(e1 - e0, n1 - n0)
        legs = max(1, math.ceil(length / SPACING))             # waypoint gaps on this leg
        fine = max(1, math.ceil(length / legs / FINE))          # readings per gap
        k = legs * fine
        for j in range(k):
            t = j / k
            out.append((e0 + (e1 - e0) * t, n0 + (n1 - n0) * t, along + length * t, j % fine == 0, j == 0))
        along += length
    out.append((*xy[-1], along, True, True))
    return out


def _gentle(values, along, climb):
    """The lowest heights at or above values that never climb or descend faster than climb per metre: each point
    is raised to max over every other point of (its value - climb * the distance between them), in two sweeps."""
    out = list(values)
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1] - climb * (along[i] - along[i - 1]))
    for i in range(len(out) - 2, -1, -1):
        out[i] = max(out[i], out[i + 1] - climb * (along[i + 1] - along[i]))
    return out


def _fits(alt, along, a, b, slack):
    """Whether flying straight from sample a to sample b stays at or above the profile, and at most slack above it."""
    span = along[b] - along[a]
    for m in range(a + 1, b):
        line = alt[a] + (alt[b] - alt[a]) * ((along[m] - along[a]) / span if span else 0.0)
        if not alt[m] - 1e-6 <= line <= alt[m] + slack:
            return False
    return True


def follow(route, height, ground, base, climb=CLIMB, clear=CLEAR, low=LOW, high=HIGH, slack=SLACK):
    """Waypoints [(lat, lon, metres above take-off)] that keep height metres above the ground along route (see the
    top of this file). Raises Refused when the ground is unknown somewhere along it or rises too high to clear."""
    points = [(float(p[0]), float(p[1])) for p in route]
    if not points:
        raise Refused("no route to follow")
    if len(points) == 1:
        points = points * 2
    flat = geo.Flat(*points[0])
    samples = _samples([flat.metres(lat, lon) for lat, lon in points])
    along = [s[2] for s in samples]
    below = []
    for e, n, *_ in samples:
        h = ground(*flat.latlon(e, n))
        if h is None or not math.isfinite(h):
            raise Refused("the ground's height is not known along part of the route")
        below.append(h - base)                                 # the ground, in metres above take-off
    must = _gentle([max(g + ON_LEGS + clear, low) for g in below], along, climb)     # the clearance rule alone
    worst = max(range(len(must)), key=must.__getitem__)
    if must[worst] > high + 1e-6:
        raise Refused(f"the ground rises {below[worst]:.0f} m above take-off there: clearing it would need "
                      f"{must[worst]:.0f} m, over the {high:.0f} m limit")
    alt = [min(a, high) for a in _gentle([max(g + height, low) for g in below], along, climb)]
    # the waypoints: from each kept point, the furthest candidate the drone can fly straight to without dipping
    # under the profile or rising more than slack over it; a corner always stops the reach. When not even the next
    # candidate fits (a sharp crest between two), the furthest fine reading that does.
    keep, a = [0], 0
    corners = [i for i, s in enumerate(samples) if s[4]]
    for c in corners[1:]:
        while a < c:
            best = None
            for b in range(a + 1, c + 1):
                if not _fits(alt, along, a, b, slack):
                    break
                if samples[b][3]:
                    best = b
                fallback = b
            a = best if best is not None else fallback
            keep.append(a)
    return [(*flat.latlon(samples[i][0], samples[i][1]), alt[i]) for i in keep]
