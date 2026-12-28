"""Probability of detection (POD): how likely it is that a person in a searched area would have been seen, the number
search managers use to say how well a sector is "cleared" (not how much of it was flown).

The model is classical search theory (B. O. Koopman, "Search and Screening", 1946/1980), as used for search planning
in the IAMSAR Manual, Vol. II (IMO/ICAO), "Sweep width", "Coverage factor" and "Probability of detection", and in
NASAR's land-search courses:

- Sweep width W (metres) sums up a sensor against one kind of target: as many targets are seen outside a strip W wide
  as are missed inside it. For a sensor that always sees a target within a lateral range L and never beyond it (a
  "definite range" or "cookie cutter" sensor) W = 2 L.
- Coverage factor C = W / S, S being the spacing between neighbouring search lines.
- POD = 1 - exp(-C): the exponential ("random search") detection function. It allows for the imperfections of real
  searching (nose wander, people under trees, a missed frame) and is the curve IAMSAR uses for a single search. It
  gives 0.63 at C = 1, 0.86 at C = 2 and 0.95 at C = 3, and never quite reaches 1.
- Searching the same area again adds up as independent looks: POD = 1 - (1 - p1)(1 - p2)... (IAMSAR's cumulative POD).

Our sensor is the X500's camera (search_plan.py: pitched 45 degrees down, horizontal field 1.2 rad, 640 x 360), and
only the part of the picture search_plan counts as seen (its bottom half: a trapezoid ahead of the drone). The camera
looks ahead, so as the drone flies along a line every ground point at a lateral offset x passes through the trapezoid,
and is nearest to the drone where it first enters: on the near edge while |x| is within the near half-width, then on
the slanted side edge out to the far half-width. Measured live, the detector finds a person out to about 30 m slant
range with this camera, so a point counts as detectable if that nearest slant range is within detect_range_m. L is
the largest such x, and W = 2 L. Because even the nearest ground the camera sees is 1.09 heights away, W falls to 0
when flying above about 27 m (for 30 m range): higher searches see the ground but cannot pick out a person.

Finally the POD is scaled by the fraction of the area the camera actually saw (search_run's Coverage): an area left
half unseen cannot be more than half cleared.

Limits, stated plainly: flat ground is assumed (as in search_plan); the detection range is one measured figure for a
standing person in daylight, not a per-scene number; the cookie-cutter lateral range ignores that detection gets
gradually worse with range, which the exponential POD curve partly allows for.
"""
import math

from search_plan import FAR_AHEAD, FAR_HALF, NEAR_AHEAD, NEAR_HALF

DETECT_RANGE_M = 30.0        # slant metres within which the detector finds a person with this camera (measured live)
GOOD, FAIR = 0.8, 0.5        # POD at or above GOOD: well cleared (green); at or above FAIR: amber; below: red


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _nearest_ahead(u):
    """Ground distance ahead (in heights) at which a point u heights to the side first enters the counted trapezoid;
    None if it never does."""
    if u <= NEAR_HALF:
        return NEAR_AHEAD
    if u <= FAR_HALF:
        return NEAR_AHEAD + (u - NEAR_HALF) / (FAR_HALF - NEAR_HALF) * (FAR_AHEAD - NEAR_AHEAD)
    return None


def _slant(u):
    """Slant range (in heights) from the drone to the nearest point it sees u heights to the side."""
    return math.sqrt(1 + _nearest_ahead(u) ** 2 + u * u)


def sweep_width(height_m, detect_range_m=DETECT_RANGE_M):
    """Effective sweep width W in metres for a person, flying height_m above flat ground: twice the largest lateral
    offset at which the camera both sees the ground and is within detect_range_m of it. 0 when flying too high."""
    h, r = _number(height_m, "height_m"), _number(detect_range_m, "detect_range_m")
    if h <= 0 or r <= 0:
        return 0.0
    reach = r / h                                   # the detection range in heights
    if _slant(0.0) > reach:
        return 0.0
    if _slant(FAR_HALF) <= reach:
        return 2 * FAR_HALF * h                     # the whole counted width is within range
    lo, hi = 0.0, FAR_HALF                          # slant grows with u: find where it reaches the range
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if _slant(mid) <= reach else (lo, mid)
    return 2 * lo * h


def coverage_factor(height_m, spacing_m, detect_range_m=DETECT_RANGE_M):
    """C = W / S: the sweep width over the spacing between search lines."""
    s = _number(spacing_m, "spacing_m")
    if s <= 0:
        raise ValueError("spacing_m must be more than 0")
    return sweep_width(height_m, detect_range_m) / s


def estimate(height_m, spacing_m, covered_fraction, detect_range_m=DETECT_RANGE_M):
    """POD 0..1 for one search: (1 - exp(-W/S)) times the fraction of the area the camera saw (clamped to 0..1)."""
    seen = min(1.0, max(0.0, _number(covered_fraction, "covered_fraction")))
    return seen * (1 - math.exp(-coverage_factor(height_m, spacing_m, detect_range_m)))


def cumulative(*pods):
    """POD after several searches of the same area: 1 - (1 - p1)(1 - p2)... (each clamped to 0..1)."""
    miss = 1.0
    for p in pods:
        miss *= 1 - min(1.0, max(0.0, _number(p, "pod")))
    return 1 - miss


def overlap(height_m, spacing_m):
    """How much neighbouring lines overlap, as search_plan.spacing_for means it: 1 - S / (near width of the counted
    view). 0.2 is a fifth; below 0 there are gaps between the strips the camera saw from each line."""
    h, s = _number(height_m, "height_m"), _number(spacing_m, "spacing_m")
    if h <= 0:
        raise ValueError("height_m must be more than 0")
    return 1 - s / (2 * NEAR_HALF * h)


def grade(p):
    """'good' (>= 0.8), 'fair' (0.5 to 0.8) or 'poor' (< 0.5): the colour a cleared area is shaded."""
    return "good" if p >= GOOD else "fair" if p >= FAIR else "poor"
