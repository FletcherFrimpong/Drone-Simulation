"""Search planning: how to fly a lawnmower ("boustrophedon") pattern over an area drawn on a map so the drone's camera
sees all of it, how to share that area between several drones, and how to keep score of what has been seen.

Pure maths: no network, no simulator, standard library only. Every shape is a list of (lat, lon) corners, in either
direction round, with or without the first corner repeated at the end. The work is done on a flat map in metres
around the shape's middle (geo.Flat), which is accurate to well under a metre over the 2 km this module accepts.

The camera (see sim_models/x500_feed): 640 x 360 pixels, horizontal field of view 1.2 rad, square pixels, pitched
PITCH_DEG (45) degrees below the nose, facing the way the drone points. Because it looks AHEAD, not straight down, what it sees on
flat ground is a trapezoid in front of the drone, narrow near the drone and wide far away. At 45 deg the image runs
from 66 degrees below the horizon at the bottom to 24 degrees below at the top (2.2 heights ahead). This module counts
as "seen" only the BOTTOM HALF of the picture, from its bottom edge (about 0.44 heights ahead, 1.40 heights wide) to
its middle row (1.0 height ahead, 1.94 heights wide), where people are largest. (pod.py also limits what counts by
the detector's range: about 30 m with this 640 x 360 camera.)

Limits, stated plainly:
- Flat ground is assumed. Over a hill the drone is lower above the ground than height_m says, so it sees a narrower
  strip; the spacing below is taken from the trapezoid's NARROW (near) edge, which gives some margin for that.
- Shapes must be simple (no edge crossing another), under 4 km^2, and not straddle the 180 degree meridian.
- In a concave shape a line can be cut into several pieces; each piece is its own pass, ordered nearest-next, and
  the hop between passes goes round the shape's corners when a straight hop would leave it, so every leg stays on
  or inside the outline. The drone still flies hops that see little new; this is a greedy order, not the shortest
  possible tour. There is no obstacle avoidance here: that is the flying side's job (steer.py's checks).
- The camera cannot see the first ~0.96 heights of ground ahead of where each line starts. Most of that is seen from
  the neighbouring lines and from the hop between lines; tests check that flying the plan sees >= 95% of the shape.
  That holds when the shape is several heights across; a shape not much wider than 2 heights (e.g. 120 m arms
  searched from 80 m) can drop to ~93%, because the view then reaches past the far side before the drone is inside.
  Fly lower for small areas.
"""
import heapq
import math

from geo import Flat

# The camera, as mounted on the simulated X500.
PITCH_DEG = 45.0                 # below the nose (the model's camera pose: 0.785 rad), as search drones look down
HFOV_RAD = 1.2                   # left edge to right edge of the picture
IMAGE_W, IMAGE_H = 640, 360

CRUISE_MS = 6.0                  # planning speed along the lines
TURN_S = 4.0                     # time lost slowing, turning and speeding up again at each corner
MIN_HEIGHT_M, MAX_HEIGHT_M = 10.0, 120.0
MIN_AREA_M2 = 100.0              # smaller than 10 m x 10 m: just hover over it, no pattern needed
MAX_AREA_M2 = 4_000_000.0        # 4 km^2: about an hour and a half of flying at 40 m, more than one battery
MIN_SPACING_M, MAX_SPACING_M = 5.0, 100.0
MAX_CORNERS = 200                # hand-drawn areas have a handful; a jagged 200-corner one plans in ~6 s
MAX_DRONES = 20


# ---------------------------------------------------------------- the camera's view on the ground

def _view():
    """The counted part of the camera's view, per metre of height: (near distance ahead, near half-width,
    far distance ahead, far half-width). Near is the picture's bottom row, far is its middle row (see the top of file).
    A pixel ray at (x, y) on the image plane one unit in front of the lens (x right, y up) meets flat ground h below
    at distance h*(cos p + y sin p)/(sin p - y cos p) ahead and h*x/(sin p - y cos p) to the side, p being the pitch."""
    p = math.radians(PITCH_DEG)
    tan_x = math.tan(HFOV_RAD / 2)
    tan_y = tan_x * IMAGE_H / IMAGE_W                     # square pixels: the vertical field follows from the shape
    out = []
    for y in (-tan_y, 0.0):                               # bottom row, middle row
        down = math.sin(p) - y * math.cos(p)
        out += [(math.cos(p) + y * math.sin(p)) / down, tan_x / down]
    return tuple(out)


NEAR_AHEAD, NEAR_HALF, FAR_AHEAD, FAR_HALF = _view()


def spacing_for(height_m, overlap=0.2):
    """Metres between neighbouring lines at this height above the ground. The counted trapezoid is narrowest at its
    near edge (1.77 heights wide); flying forward, every point the drone passes within that half-width is swept by the
    whole trapezoid, so that width is safely covered even if the nose wanders. Take off the overlap, then keep the
    answer between 5 m (closer is wasted flying) and 100 m (further apart and people are too few pixels to find)."""
    _check_height(height_m)
    if not 0 <= overlap < 0.9:
        raise ValueError("Overlap must be at least 0 and less than 0.9 (0.2 means lines overlap by a fifth).")
    return min(MAX_SPACING_M, max(MIN_SPACING_M, 2 * NEAR_HALF * height_m * (1 - overlap)))


def _footprint_local(east, north, heading_deg, height_m):
    """The four counted ground corners in metres: near-left, near-right, far-right, far-left."""
    h = math.radians(heading_deg)
    fwd = (math.sin(h), math.cos(h))                      # heading is clockwise from north: east, north
    right = (math.cos(h), -math.sin(h))
    corners = []
    for ahead, side in ((NEAR_AHEAD, -NEAR_HALF), (NEAR_AHEAD, NEAR_HALF), (FAR_AHEAD, FAR_HALF), (FAR_AHEAD, -FAR_HALF)):
        a, s = ahead * height_m, side * height_m
        corners.append((east + a * fwd[0] + s * right[0], north + a * fwd[1] + s * right[1]))
    return corners


def footprint(lat, lon, heading_deg, height_m):
    """The 4 (lat, lon) ground corners of what the camera counts as seen (the bottom half of its picture), for a drone
    at (lat, lon), pointing heading_deg (clockwise from north), height_m above flat ground. Order: near-left,
    near-right, far-right, far-left."""
    _check_height(height_m)
    flat = Flat(lat, lon)
    return [flat.latlon(e, n) for e, n in _footprint_local(0.0, 0.0, heading_deg, height_m)]


# ---------------------------------------------------------------- checking and flattening shapes

def _check_height(height_m):
    if not isinstance(height_m, (int, float)) or not math.isfinite(height_m) \
            or not MIN_HEIGHT_M <= height_m <= MAX_HEIGHT_M:
        raise ValueError(f"Height must be between {MIN_HEIGHT_M:.0f} and {MAX_HEIGHT_M:.0f} m above the ground.")


def _area(pts):
    """Signed area by the shoelace formula: positive when the corners go anticlockwise."""
    return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1])) / 2


def _crosses(a, b, c, d):
    """True if segment ab properly crosses segment cd (touching at an end doesn't count)."""
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    d1, d2, d3, d4 = side(c, d, a), side(c, d, b), side(a, b, c), side(a, b, d)
    return d1 * d2 < 0 and d3 * d4 < 0


def _flatten(polygon):
    """(Flat around the shape's middle, corners in metres anticlockwise), after checking the shape is usable.
    Raises ValueError with a plain message otherwise."""
    try:
        pts = [(float(p[0]), float(p[1])) for p in polygon]
    except (TypeError, ValueError, IndexError):
        raise ValueError("The area must be a list of (lat, lon) corners.") from None
    if any(not (math.isfinite(a) and math.isfinite(o) and -85 <= a <= 85 and -180 <= o <= 180) for a, o in pts):
        raise ValueError("Every corner needs a real latitude (-85..85) and longitude (-180..180).")
    if len(pts) > MAX_CORNERS:
        raise ValueError(f"The area has more than {MAX_CORNERS} corners: simplify it.")
    if max(o for _, o in pts) - min(o for _, o in pts) > 180:
        raise ValueError("Areas across the 180 degree meridian are not supported.")
    tidy = []
    for p in pts:                                         # drop repeated corners, including a closing repeat
        if not tidy or abs(p[0] - tidy[-1][0]) > 1e-9 or abs(p[1] - tidy[-1][1]) > 1e-9:
            tidy.append(p)
    while len(tidy) > 1 and abs(tidy[0][0] - tidy[-1][0]) <= 1e-9 and abs(tidy[0][1] - tidy[-1][1]) <= 1e-9:
        tidy.pop()
    if len(tidy) < 3:
        raise ValueError("The area needs at least 3 different corners.")
    flat = Flat(sum(a for a, _ in tidy) / len(tidy), sum(o for _, o in tidy) / len(tidy))
    m = [flat.metres(a, o) for a, o in tidy]
    n = len(m)
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue                                  # neighbours round the closing corner
            if _crosses(m[i], m[(i + 1) % n], m[j], m[(j + 1) % n]):
                raise ValueError("The area's edges cross each other: draw it as one simple outline.")
    area = _area(m)
    if abs(area) < MIN_AREA_M2:
        raise ValueError(f"The area is too small or flat ({abs(area):.0f} m^2): it must be at least "
                         f"{MIN_AREA_M2:.0f} m^2. Just fly to it and look.")
    if abs(area) > MAX_AREA_M2:
        raise ValueError(f"The area is too big ({abs(area) / 1e6:.1f} km^2): the most is "
                         f"{MAX_AREA_M2 / 1e6:.0f} km^2. Split it into smaller areas.")
    if area < 0:
        m.reverse()
    return flat, m


# ---------------------------------------------------------------- the lawnmower pattern

def _hull(pts):
    """Convex hull (Andrew's monotone chain), anticlockwise."""
    pts = sorted(set(pts))
    if len(pts) < 3:
        return pts

    def half(seq):
        out = []
        for p in seq:
            while len(out) >= 2 and ((out[-1][0] - out[-2][0]) * (p[1] - out[-2][1])
                                     - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0])) <= 0:
                out.pop()
            out.append(p)
        return out[:-1]
    return half(pts) + half(reversed(pts))


def _sweep_direction(m):
    """Unit vector along which the lines run: parallel to the hull edge across which the shape is narrowest
    (rotating callipers), so the fewest lines, and so the fewest turns, are needed."""
    hull = _hull(m)
    best = None
    for a, b in zip(hull, hull[1:] + hull[:1]):
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < 1e-9:
            continue
        d = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
        width = max(abs(d[0] * (p[1] - a[1]) - d[1] * (p[0] - a[0])) for p in hull)
        if best is None or width < best[0] - 1e-9:
            best = (width, d)
    return best[1]


def _pieces(rot, v):
    """Where the line v = constant is inside the shape (corners rot as (u, v)): a list of (u_start, u_end).
    Even-odd rule, each edge counted half-open so a line through a corner is counted once."""
    us = []
    for (u0, v0), (u1, v1) in zip(rot, rot[1:] + rot[:1]):
        if (v0 <= v < v1) or (v1 <= v < v0):
            us.append(u0 + (v - v0) * (u1 - u0) / (v1 - v0))
    us.sort()
    return [(us[i], us[i + 1]) for i in range(0, len(us) - 1, 2)]


def _plan_local(m, d, spacing, v_from=None, v_to=None):
    """The pattern in metres: (passes in flying order as [(start, end)], ...). Lines run along d; their offsets
    across are evenly spread between v_from and v_to (default the whole shape), half a spacing in from each side."""
    nrm = (-d[1], d[0])
    rot = [(p[0] * d[0] + p[1] * d[1], p[0] * nrm[0] + p[1] * nrm[1]) for p in m]
    lo = min(v for _, v in rot) if v_from is None else v_from
    hi = max(v for _, v in rot) if v_to is None else v_to
    count = max(1, math.ceil((hi - lo) / spacing - 1e-9))
    step = (hi - lo) / count                              # a touch closer than asked, so lines sit evenly
    pieces = []
    for i in range(count):
        v = lo + (i + 0.5) * step
        found = _pieces(rot, v)
        pieces += [(a, b, v) for a, b in found if b - a >= 0.5] or [(a, b, v) for a, b in found]
    if not pieces:
        return []
    # Nearest-next: start at the first line's low end, then always go to the closest unflown piece, entering it at
    # its nearer end. In a simple shape that gives the usual back-and-forth; in a concave one it finishes each lobe
    # before hopping to the next, as long as the gap between lobes is wider than the line spacing.
    order = []
    left = sorted(pieces, key=lambda p: (p[2], p[0]))
    a, b, v = left.pop(0)
    here = (b, v)
    order.append(((a, v), (b, v)))
    while left:
        best = min(range(len(left)), key=lambda k: min(math.dist(here, (left[k][0], left[k][2])),
                                                       math.dist(here, (left[k][1], left[k][2]))))
        a, b, v = left.pop(best)
        if math.dist(here, (b, v)) < math.dist(here, (a, v)):
            a, b = b, a
        order.append(((a, v), (b, v)))
        here = (b, v)
    back = [(u * d[0] + w * nrm[0], u * d[1] + w * nrm[1]) for line in order for u, w in line]
    return [(back[i], back[i + 1]) for i in range(0, len(back), 2)]


def _on_or_inside(m, p, tol=0.01):
    """True if p is inside the shape or within tol metres of its outline."""
    if _inside(m, p):
        return True
    for a, b in zip(m, m[1:] + m[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ((dx * dx + dy * dy) or 1)))
        if math.dist(p, (a[0] + t * dx, a[1] + t * dy)) <= tol:
            return True
    return False


def _leg_inside(m, p, q):
    """Does the straight leg p -> q stay inside the shape (the outline counts as inside)? Cut the leg wherever it
    meets an edge and test the middle of each bit."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    ts = [0.0, 1.0]
    for a, b in zip(m, m[1:] + m[:1]):
        ex, ey = b[0] - a[0], b[1] - a[1]
        den = dx * ey - dy * ex
        if abs(den) > 1e-12:
            t = ((a[0] - p[0]) * ey - (a[1] - p[1]) * ex) / den
            s = ((a[0] - p[0]) * dy - (a[1] - p[1]) * dx) / den
            if -1e-9 <= s <= 1 + 1e-9:
                ts.append(t)
    ts = sorted(t for t in ts if 0 <= t <= 1)
    return all(_on_or_inside(m, (p[0] + dx * (t0 + t1) / 2, p[1] + dy * (t0 + t1) / 2))
               for t0, t1 in zip(ts, ts[1:]) if t1 - t0 > 1e-9)


def _route(m, p, q, sees):
    """The corners to fly through to get from p to q without leaving the shape: none if the straight leg stays
    inside, else the shortest way round via the shape's own corners (Dijkstra over corners that can see each other).
    sees caches corner-to-corner checks between calls."""
    if _leg_inside(m, p, q):
        return []
    nodes = [p, q] + list(m)

    def visible(i, j):
        if i < 2 or j < 2:
            return _leg_inside(m, nodes[i], nodes[j])
        key = (min(i, j), max(i, j))
        if key not in sees:
            sees[key] = _leg_inside(m, nodes[i], nodes[j])
        return sees[key]

    best, back, todo = {0: 0.0}, {}, [(0.0, 0)]
    while todo:
        dist, i = heapq.heappop(todo)
        if i == 1:
            break
        if dist > best.get(i, math.inf):
            continue
        for j in range(1, len(nodes)):
            if j != i and visible(i, j):
                nd = dist + math.dist(nodes[i], nodes[j])
                if nd < best.get(j, math.inf):
                    best[j], back[j] = nd, i
                    heapq.heappush(todo, (nd, j))
    if 1 not in back:
        return []                                         # only from rounding at a corner: fly straight
    path, i = [], back[1]
    while i != 0:
        path.append(nodes[i])
        i = back[i]
    return path[::-1]


def _summary(flat, passes, spacing, m):
    """The plan() dict from passes in metres. The hop from one pass to the next goes straight when that stays inside
    the shape m, else round its corners, so in a concave shape the drone doesn't cut across the notch."""
    pts, sees = [], {}
    for s, e in passes:
        hop = _route(m, pts[-1], s, sees) if pts else []
        for p in hop + [s, e]:
            if not pts or math.dist(p, pts[-1]) > 0.01:
                pts.append(p)
    length = sum(math.dist(p, q) for p, q in zip(pts, pts[1:]))
    turns = 0
    for p, q, r in zip(pts, pts[1:], pts[2:]):          # a corner is a change of direction of more than 20 degrees
        a = math.atan2(q[1] - p[1], q[0] - p[0])
        b = math.atan2(r[1] - q[1], r[0] - q[0])
        if abs((b - a + math.pi) % (2 * math.pi) - math.pi) > math.radians(20):
            turns += 1
    return {
        "waypoints": [flat.latlon(e, n) for e, n in pts],
        "lines": [[flat.latlon(*s), flat.latlon(*e)] for s, e in passes],
        "spacing_m": spacing,
        "length_m": length,
        "est_minutes": (length / CRUISE_MS + TURN_S * turns) / 60,
    }


def plan(polygon, height_m, overlap=0.2):
    """A lawnmower search of polygon (list of (lat, lon)) flown height_m above the ground.
    Returns dict(waypoints=[(lat, lon), ...] in flying order, lines=[[(lat, lon), (lat, lon)], ...] the passes,
    spacing_m, length_m (all flying, hops included), est_minutes (6 m/s plus 4 s per corner)).
    Lines run the long way across the shape (fewest turns) and alternate direction; every waypoint, and every
    straight leg between waypoints, is on or inside the outline. Raises ValueError with a plain message for unusable shapes or heights."""
    spacing = spacing_for(height_m, overlap)
    flat, m = _flatten(polygon)
    return _summary(flat, _plan_local(m, _sweep_direction(m), spacing), spacing, m)


# ---------------------------------------------------------------- sharing an area between drones

def _clip(m, nrm, lo, hi):
    """The part of the shape whose offset along nrm is between lo and hi (Sutherland-Hodgman against two half-planes).
    For a concave shape cut into separate parts the result is one outline joined by zero-width seams along the cut,
    which still has the right area and still gives the right pieces on each line."""
    def cut(pts, keep):
        out = []
        for p, q in zip(pts, pts[1:] + pts[:1]):
            fp, fq = keep(p), keep(q)
            if fp >= 0:
                out.append(p)
            if (fp >= 0) != (fq >= 0):
                t = fp / (fp - fq)
                out.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        return out
    pts = cut(m, lambda p: p[0] * nrm[0] + p[1] * nrm[1] - lo)
    return cut(pts, lambda p: hi - (p[0] * nrm[0] + p[1] * nrm[1])) if pts else []


def split(polygon, n, height_m, overlap=0.2, *, weights=None):
    """Share polygon between n drones: n strips of about equal area, cut parallel to the search lines (so each drone
    still flies the long way and nobody gets extra turns), each with its own plan() dict. Together the strips are the
    whole shape. Strips are listed from one side of the shape to the other; each plan's "strip" is its outline
    ([(lat, lon), ...]). weights (n positive numbers, e.g. each drone's battery left) sizes strip k's area in
    proportion to weights[k], so a drone with less battery gets less to fly; None means equal shares."""
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= MAX_DRONES:
        raise ValueError(f"The number of drones must be a whole number from 1 to {MAX_DRONES}.")
    if weights is None:
        weights = [1.0] * n
    weights = [float(w) for w in weights]
    if len(weights) != n or not all(math.isfinite(w) and w > 0 for w in weights):
        raise ValueError("Weights must be one positive number per drone.")
    share = [sum(weights[:k]) / sum(weights) for k in range(n + 1)]     # share[k]: the fraction of the area below cut k
    spacing = spacing_for(height_m, overlap)
    flat, m = _flatten(polygon)
    d = _sweep_direction(m)
    nrm = (-d[1], d[0])
    offsets = [p[0] * nrm[0] + p[1] * nrm[1] for p in m]
    lo, hi = min(offsets), max(offsets)
    total = _area(m)

    def below(c):
        return _area(_clip(m, nrm, lo - 1, c)) if c > lo else 0.0

    cuts = [lo]
    for k in range(1, n):                                 # find each cut by halving: area below it = share[k] of the total
        a, b = cuts[-1], hi
        for _ in range(60):
            mid = (a + b) / 2
            a, b = (mid, b) if below(mid) < total * share[k] else (a, mid)
        cuts.append((a + b) / 2)
    cuts.append(hi)
    plans = []
    for v0, v1 in zip(cuts, cuts[1:]):
        if v1 - v0 < 1.0:
            raise ValueError(f"The area is too narrow to share between {n} drones: use fewer.")
        strip = _clip(m, nrm, v0, v1)
        passes = _plan_local(strip, d, spacing, v0, v1)
        plan = _summary(flat, passes, spacing, m)
        outline = []                                      # the strip itself, for asking that drone to search it
        for e, n_ in strip:
            p = flat.latlon(e, n_)
            if not outline or math.hypot(e - outline[-1][2], n_ - outline[-1][3]) > 0.05:
                outline.append((*p, e, n_))
        if len(outline) > 1 and math.hypot(outline[0][2] - outline[-1][2], outline[0][3] - outline[-1][3]) <= 0.05:
            outline.pop()
        plan["strip"] = [(a, o) for a, o, _, _ in outline]
        plans.append(plan)
    return plans


# ---------------------------------------------------------------- what has been seen so far

class Coverage:
    """A grid of square cells (cell_m wide) over the polygon; a cell counts as seen once its centre has been inside
    the camera's counted footprint (see footprint()). Cells whose centres are outside the polygon are not counted."""

    def __init__(self, polygon, cell_m=5):
        if not isinstance(cell_m, (int, float)) or not 1 <= cell_m <= 100:
            raise ValueError("Cell size must be between 1 and 100 m.")
        self.polygon = [(float(p[0]), float(p[1])) for p in polygon]
        self.cell_m = float(cell_m)
        self.flat, m = _flatten(self.polygon)
        self.x0 = min(x for x, _ in m)
        self.y0 = min(y for _, y in m)
        cols = math.ceil((max(x for x, _ in m) - self.x0) / self.cell_m)
        rows = math.ceil((max(y for _, y in m) - self.y0) / self.cell_m)
        self.cells = {(i, j) for i in range(cols) for j in range(rows) if _inside(m, self._centre(i, j))}
        if not self.cells:                                # a shape thinner than a cell: count the cell at its middle
            i, j = self._index(*m[0])
            self.cells = {(i, j)}
        self.seen = set()

    def _centre(self, i, j):
        return self.x0 + (i + 0.5) * self.cell_m, self.y0 + (j + 0.5) * self.cell_m

    def _index(self, x, y):
        return int((x - self.x0) // self.cell_m), int((y - self.y0) // self.cell_m)

    def see(self, lat, lon, heading_deg, height_m):
        """Mark the cells inside the camera's footprint for a drone here (height_m above flat ground)."""
        if not MIN_HEIGHT_M / 2 <= height_m <= MAX_HEIGHT_M * 1.5:
            return                                        # on the ground, climbing out or far too high: not searching
        quad = _footprint_local(*self.flat.metres(lat, lon), heading_deg, height_m)
        i0, j0 = self._index(min(x for x, _ in quad), min(y for _, y in quad))
        i1, j1 = self._index(max(x for x, _ in quad), max(y for _, y in quad))
        for i in range(i0, i1 + 1):
            for j in range(j0, j1 + 1):
                if (i, j) in self.cells and (i, j) not in self.seen and _in_convex(quad, self._centre(i, j)):
                    self.seen.add((i, j))

    def fraction(self):
        """How much of the polygon has been seen, 0..1."""
        return len(self.seen) / len(self.cells)

    def seen_cells(self):
        """(lat, lon) centres of the cells seen so far."""
        return [self.flat.latlon(*self._centre(i, j)) for i, j in sorted(self.seen)]

    def to_dict(self):
        return {"polygon": [list(p) for p in self.polygon], "cell_m": self.cell_m,
                "seen": [list(c) for c in sorted(self.seen)]}

    @classmethod
    def from_dict(cls, data):
        c = cls(data["polygon"], data["cell_m"])
        c.seen = {(int(i), int(j)) for i, j in data["seen"]} & c.cells
        return c


def _inside(m, p):
    """Even-odd point-in-polygon test, in metres."""
    x, y = p
    inside = False
    for (x0, y0), (x1, y1) in zip(m, m[1:] + m[:1]):
        if (y0 <= y < y1) or (y1 <= y < y0):
            if x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                inside = not inside
    return inside


def _in_convex(quad, p):
    """True if p is inside (or on) the convex quadrilateral quad, whichever way round its corners go."""
    signs = set()
    for (x0, y0), (x1, y1) in zip(quad, quad[1:] + quad[:1]):
        c = (x1 - x0) * (p[1] - y0) - (y1 - y0) * (p[0] - x0)
        if abs(c) > 1e-9:
            signs.add(c > 0)
    return len(signs) <= 1
