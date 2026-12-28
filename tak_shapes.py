"""The drone's surroundings on TAK maps: where it has been (its trail), where it took off (home), the safety fence,
where it is going (a route to its destination) and which way it is looking (a sensor cone). picture.py sends the
drone itself; this file only writes the extra CoT events (XML text) for it to send. Nothing here touches the network.

Every shape keeps one fixed ID (the drone's ID plus .trail, .home, .fence, .route, .goto), so sending it again
moves or redraws the one already on the phones instead of adding a second copy.

The forms are the ones ATAK writes itself (ATAK-CIV source on GitHub, deptofdefense/AndroidTacticalAssaultKit-CIV),
which iTAK reads too:
- a line or outline is type u-d-f with one <link point="lat,lon,hae"/> per corner; repeating the first corner at the
  end closes it (EditablePolyline.setPoints). Colours are <strokeColor value=.../> and <fillColor value=.../>, each an
  ARGB colour written as a signed 32-bit number (StrokeFillDetailHandler).
- a route is type b-m-r with <link uid type="b-m-p-w" point callsign relation="c"/> per waypoint and a <link_attr>
  whose color must be present (RouteImporter).
- the sensor cone is a <sensor azimuth fov range .../> inside the drone's own event (SensorDetailHandler): azimuth in
  degrees from true north, fov edge to edge in degrees, range in metres (at most 15 km). iTAK draws it since 2.4.1.
- t-x-d-d with <link uid relation="none"/> and <__forcedelete/> removes something at once (CotDeleteImporter).
Drawings (u-d-*) are not removed when they go stale in ATAK, so remove them with delete_event when done.
None of these carry <archive/>: they are live pictures, not something the phone should keep after a restart.
"""
import math
from datetime import datetime, timezone
from xml.sax.saxutils import quoteattr

DRONE_UID = "aberdeen-sim-x500"          # the same fixed ID as picture.py's drone
FENCE_HALF = 9900                         # metres east, west, north and south of the place's centre (steer.py's FENCE)
NOWHERE = 'ce="9999999.0" le="9999999.0"'   # CoT's "accuracy unknown"

# How long phones keep each thing if it stops being sent (seconds). Send each one well inside its time.
HOME_STALE = 600
FENCE_STALE = 600
TRAIL_STALE = 60
ROUTE_STALE = 30


def stamp(t):
    """A time as CoT writes it: UTC, ISO 8601, milliseconds, a Z on the end (the same as picture.stamp)."""
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def argb(alpha, red, green, blue):
    """A colour as TAK writes it: alpha, red, green, blue (each 0-255) packed into one signed 32-bit number,
    as Android's Color does. Opaque red is -65536; a see-through fill is a positive number."""
    value = (alpha & 255) << 24 | (red & 255) << 16 | (green & 255) << 8 | (blue & 255)
    return value - (1 << 32) if value >= 1 << 31 else value


TRAIL_COLOUR = argb(255, 0, 200, 255)     # cyan, like the drone's friendly icon
FENCE_COLOUR = argb(255, 255, 60, 60)     # red outline
FENCE_FILL = argb(0, 0, 0, 0)             # no fill: a filled 20 km square would hide the whole map
ROUTE_COLOUR = argb(255, 255, 200, 0)     # amber


def clean(text):
    """Text safe to put between XML tags (remarks): no markup characters."""
    return str(text).replace("&", "and").replace("<", "").replace(">", "")


def ll(lat, lon, hae=0.0):
    """One corner as a link's point attribute: "lat,lon,hae"."""
    return f"{lat:.7f},{lon:.7f},{hae:.1f}"


def head(uid, kind, now, stale, lat, lon, hae=0.0, how="h-g-i-g-o"):
    """The opening of a CoT event and its <point>: one place per shape (its centre or start)."""
    return (f'<event version="2.0" uid={quoteattr(uid)} type="{kind}" how="{how}" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + stale)}">'
            f'<point lat="{lat:.7f}" lon="{lon:.7f}" hae="{hae:.1f}" {NOWHERE}/>')


def style(stroke, fill=None, weight=3.0, labels=False):
    """Line colour, width, optional fill and whether ATAK labels the shape, as ATAK writes them."""
    text = f'<strokeColor value="{stroke}"/><strokeWeight value="{weight:.1f}"/>'
    if fill is not None:
        text += f'<fillColor value="{fill}"/>'
    return text + f'<labels_on value="{"true" if labels else "false"}"/>'


def home_marker(lat, lon, hae, now, base_uid=DRONE_UID, callsign="X500 home"):
    """Where the drone took off (and flies back to): a spot marker (b-m-p-s-m), linked to the drone."""
    return (head(f"{base_uid}.home", "b-m-p-s-m", now, HOME_STALE, lat, lon, hae)
            + f'<detail><contact callsign={quoteattr(callsign)}/><color argb="{argb(255, 0, 200, 255)}"/>'
            + f'<link uid={quoteattr(base_uid)} relation="p-p" type="a-f-A-M-H-Q"/>'
            + '<remarks>take-off point: the drone flies back here when told to come home or the battery runs low</remarks>'
            + '</detail></event>')


def fence_corners(flat, half=FENCE_HALF):
    """The fence's four corners (lat, lon), south-west first and going anticlockwise, from a geo.Flat map of the
    place: the same square as steer.py's FENCE_CORNERS."""
    return [flat.latlon(e * half, n * half) for e, n in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def fence_polygon(corners, now, hae=0.0, base_uid=DRONE_UID, callsign="Drone fence"):
    """The safety fence as a closed outline (u-d-f; the first corner repeated at the end closes it). The drone's
    autopilot will not fly outside it."""
    lat = sum(c[0] for c in corners) / len(corners)
    lon = sum(c[1] for c in corners) / len(corners)
    links = "".join(f'<link point="{ll(a, b, hae)}"/>' for a, b in [*corners, corners[0]])
    return (head(f"{base_uid}.fence", "u-d-f", now, FENCE_STALE, lat, lon, hae)
            + f'<detail>{links}<contact callsign={quoteattr(callsign)}/>'
            + style(FENCE_COLOUR, FENCE_FILL, weight=4.0)
            + '<remarks>the drone may not fly outside this square</remarks></detail></event>')


def trail_polyline(points, now, base_uid=DRONE_UID, callsign="X500 track"):
    """Where the drone has been: an open line (u-d-f) through points [(lat, lon, hae), ...], oldest first.
    None with fewer than two points (TAK refuses a line of one)."""
    if len(points) < 2:
        return None
    if points[0][:2] == points[-1][:2]:          # a line that ends where it began would be read as a closed outline
        points = points[1:]
        if len(points) < 2:
            return None
    lat, lon, hae = points[-1]
    links = "".join(f'<link point="{ll(*p)}"/>' for p in points)
    return (head(f"{base_uid}.trail", "u-d-f", now, TRAIL_STALE, lat, lon, hae)
            + f'<detail>{links}<contact callsign={quoteattr(callsign)}/>'
            + style(TRAIL_COLOUR, weight=3.0)
            + '<remarks>where the drone has flown recently</remarks></detail></event>')


def destination_marker(lat, lon, hae, now, base_uid=DRONE_UID, callsign="X500 going to"):
    """Where the drone is heading: a waypoint marker (b-m-p-w), linked to the drone."""
    return (head(f"{base_uid}.goto", "b-m-p-w", now, ROUTE_STALE, lat, lon, hae)
            + f'<detail><contact callsign={quoteattr(callsign)}/>'
            + f'<link uid={quoteattr(base_uid)} relation="p-p" type="a-f-A-M-H-Q"/>'
            + '<remarks>the drone is flying here</remarks></detail></event>')


def route(waypoints, now, base_uid=DRONE_UID, callsign="X500 route", names=None):
    """The drone's route as a TAK route (b-m-r): waypoints [(lat, lon, hae), ...], normally the drone's position
    first and its destination last. Each waypoint keeps its own fixed ID, so updates move the old ones.
    None with fewer than two waypoints."""
    if len(waypoints) < 2:
        return None
    names = names or ["X500"] + [f"WP{i}" for i in range(1, len(waypoints) - 1)] + ["Destination"]
    links = "".join(f'<link uid={quoteattr(f"{base_uid}.route.{i}")} callsign={quoteattr(name)} type="b-m-p-w" '
                    f'point="{ll(*p)}" remarks="" relation="c"/>' for i, (p, name) in enumerate(zip(waypoints, names)))
    lat, lon, hae = waypoints[0]
    return (head(f"{base_uid}.route", "b-m-r", now, ROUTE_STALE, lat, lon, hae)
            + f'<detail>{links}'
            + f'<link_attr color="{ROUTE_COLOUR}" stroke="3" type="Vehicle" method="Flying" direction="Infil" '
            + 'routetype="Primary" order="Ascending Check Points" planningmethod="Infil" prefix="WP"/>'
            + f'<strokeColor value="{ROUTE_COLOUR}"/><strokeWeight value="3.0"/>'
            + f'<__routeinfo><__navcues/></__routeinfo><contact callsign={quoteattr(callsign)}/>'
            + '<remarks>where the drone is going</remarks></detail></event>')


def sensor_detail(azimuth, fov=60.0, range_m=150.0, vfov=45.0, elevation=-30.0, model="X500 camera"):
    """The camera's view cone, to put inside the drone's own <detail>: azimuth (the way it looks, degrees from true
    north), fov (edge to edge, degrees), range (how far to draw it, metres). Drawn pale white with a grey edge."""
    return (f'<sensor azimuth="{azimuth % 360:.0f}" fov="{fov:.0f}" vfov="{vfov:.0f}" elevation="{elevation:.0f}" '
            f'roll="0" range="{min(max(range_m, 1), 15000):.0f}" model={quoteattr(model)} '
            f'fovRed="1" fovGreen="1" fovBlue="1" fovAlpha="0.3" strokeColor="{argb(255, 200, 200, 200)}" '
            f'strokeWeight="1" displayMagneticReference="0"/>')


# the simulated camera (sim_models/x500_feed): 640x360 pictures, 1.2 radians wide, pitched 45 degrees down (search_plan)
CAMERA_FOV = math.degrees(1.2)                                                  # about 69 degrees across
CAMERA_VFOV = math.degrees(2 * math.atan(math.tan(0.6) * 360 / 640))            # about 41 degrees top to bottom
CAMERA_PITCH = 45.0


def camera_cone(tel, model="X500 camera"):
    """The drone camera's real view cone for the drone's own <detail> (iTAK draws it since 2.4.1): its heading,
    width, pitch, and drawn out to where the middle of the picture meets the ground. "" without a heading."""
    if not tel or tel.get("heading") is None:
        return ""
    agl = tel.get("clear") if tel.get("clear") is not None else tel.get("height") or 0
    reach = max(30.0, 1.5 * max(agl, 0) / math.sin(math.radians(CAMERA_PITCH)))
    return sensor_detail(tel["heading"], fov=CAMERA_FOV, range_m=reach, vfov=CAMERA_VFOV, elevation=-CAMERA_PITCH, model=model)


def looking_at(tel, uid, callsign, now, geoid):
    """The spot the middle of the camera's picture is on (a sensor point of interest, b-m-p-s-p-i), linked to the
    drone so iTAK draws the line from it: straight ahead along the heading, as far as the drone is high (45 degrees
    down). None on the ground, or without the readings."""
    if not tel or tel.get("lat") is None or tel.get("amsl") is None or tel.get("heading") is None or not tel.get("in_air"):
        return None
    agl = tel.get("clear") if tel.get("clear") is not None else tel.get("height")
    if agl is None or agl < 2:
        return None
    ahead = agl / math.tan(math.radians(CAMERA_PITCH))
    h = math.radians(tel["heading"])
    lat = tel["lat"] + ahead * math.cos(h) / 111_320.0
    lon = tel["lon"] + ahead * math.sin(h) / (111_320.0 * math.cos(math.radians(tel["lat"])))
    ground = tel["amsl"] - agl + geoid
    return (f'<event version="2.0" uid={quoteattr(f"{uid}.spi")} type="b-m-p-s-p-i" how="m-g" time="{stamp(now)}" '
            f'start="{stamp(now)}" stale="{stamp(now + 10)}"><point lat="{lat:.7f}" lon="{lon:.7f}" hae="{ground:.1f}" '
            f'ce="10.0" le="10.0"/><detail><contact callsign={quoteattr(f"{callsign} looking")}/>'
            f'<link uid={quoteattr(uid)} relation="p-p" type="a-f-A-M-H-Q"/><precisionlocation altsrc="DTED0"/></detail></event>')


def delete_event(uid, now):
    """Removes something from every phone at once (when the drone lands, the route ends, or the hub closes)."""
    return (f'<event version="2.0" uid={quoteattr(f"{uid}.delete.{int(now)}")} type="t-x-d-d" how="h-g-i-g-o" '
            f'time="{stamp(now)}" start="{stamp(now)}" stale="{stamp(now + 20)}">'
            f'<point lat="0.0" lon="0.0" hae="0.0" {NOWHERE}/>'
            f'<detail><link uid={quoteattr(uid)} relation="none" type="none"/><__forcedelete/></detail></event>')


def metres_apart(a, b):
    """Ground distance in metres between two (lat, lon, ...) points: flat-Earth, fine for the short hops here."""
    north = (a[0] - b[0]) * 111_132.0
    east = (a[1] - b[1]) * 111_320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(north, east)


class Trail:
    """The drone's recent positions: the last `minutes`, about one every `spacing` metres, never more than
    `most` points (so one trail event stays small, well under picture.py's 64 kB limit)."""

    def __init__(self, minutes=5.0, spacing=10.0, most=300):
        self.keep, self.spacing, self.most = minutes * 60, spacing, most
        self.crumbs = []          # [(time, lat, lon, hae)], oldest first
        self.changed = False      # True when there is something new to send

    def add(self, lat, lon, hae, t):
        """One position report. It is kept only if the drone has moved `spacing` metres since the last kept one."""
        if lat is None or lon is None:
            return
        if self.crumbs and metres_apart(self.crumbs[-1][1:], (lat, lon)) < self.spacing:
            return
        self.crumbs.append((t, lat, lon, hae))
        self.changed = True
        if len(self.crumbs) > self.most:          # too many: drop every other old point, keep the newest half whole
            half = len(self.crumbs) // 2
            self.crumbs = self.crumbs[:half:2] + self.crumbs[half:]

    def points(self, now):
        """The trail as [(lat, lon, hae)], oldest first, after forgetting anything older than `minutes`."""
        old = len(self.crumbs)
        self.crumbs = [c for c in self.crumbs if now - c[0] <= self.keep]
        self.changed |= len(self.crumbs) != old
        return [c[1:] for c in self.crumbs]

    def clear(self):
        self.crumbs, self.changed = [], True
