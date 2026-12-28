"""A search plan (search_plan.plan) handed to a DJI drone without DJI's SDK: as a WPML route file (KMZ) that DJI
Pilot 2 imports, and the searched area as a plain KML polygon.

WPML is DJI's open route file format: a ZIP (".kmz") holding wpmz/template.kml (the route as planned, which DJI Pilot 2
edits) and wpmz/waylines.wpml (the same route as the aircraft flies it), both KML with DJI's extra wpml: elements.
Written from DJI's specification (Cloud API v1.23, read 27 Dec 2026):
    https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/overview.html
    https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/template-kml.html
    https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/waylines-wpml.html
    https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/common-element.html
    https://developer.dji.com/doc/cloud-api-tutorial/en/overview/product-support.html   (drone and camera numbers)
Standard library only (zipfile, ElementTree).

The route, as chosen here (each a plain default the pilot can change in DJI Pilot 2 after importing):
- a "waypoint" route through the plan's waypoints in order, heights relative to the take-off point (DJI's
  relativeToStartPoint, the same as the cockpit's "metres above take-off"), 6 m/s (search_plan's CRUISE_MS),
  nose along the route, stopping at each corner (straight legs, as search_plan planned them);
- the camera pitched 45 degrees down (search_plan.PITCH_DEG, the angle the plan's line spacing assumes);
- video from the first waypoint to the last (default), or a photo every so many metres;
- climb to 20 m before setting off, fly home at the end, and fly home if the handset's signal is lost.
Not verified on an aircraft or in DJI Pilot 2: there was none to try. Check the route on Pilot 2's map before flying.
"""
import io
import math
import time
import xml.etree.ElementTree as ET
import zipfile

KML = "http://www.opengis.net/kml/2.2"
WPML = "http://www.dji.com/wpmz/1.0.2"         # the version in DJI's published samples
ET.register_namespace("", KML)
ET.register_namespace("wpml", WPML)

# drone and main camera numbers (product-support page): name -> (droneEnumValue, droneSubEnumValue, payloadEnumValue, lenses)
DRONES = {
    "m3e": (77, 0, 66, "wide"),            # Mavic 3 Enterprise (M3E camera)
    "m3t": (77, 1, 67, "wide,ir"),         # Mavic 3 Thermal: the colour and the heat camera both record
    "m30": (67, 0, 52, "wide"),            # Matrice 30
    "m30t": (67, 1, 53, "wide,ir"),        # Matrice 30T
}
DEFAULT_DRONE = "m3t"                      # the commonest search and rescue drone with a heat camera
SPEED_MS = 6.0                             # search_plan.CRUISE_MS: the plan's timings assume it
PITCH_DEG = -45.0                          # camera 45 degrees below the horizon, as search_plan.PITCH_DEG
TAKEOFF_SAFE_M = 20.0                      # climb this high above take-off before heading to the first waypoint
MIN_GAP_M = 2.0                            # DJI skips a waypoint closer than 2 m to the one before
MIN_HEIGHT_M, MAX_HEIGHT_M = 10.0, 120.0   # search_plan's heights (120 m is also the usual legal ceiling)
MAX_SPEED_MS = 15.0                        # globalTransitionalSpeed's range is [0, 15]
CAPTURES = ("video", "photo")


def _q(tag):
    """A tag in the KML or wpml namespace: 'wpml:index' or 'Placemark'."""
    prefix, _, name = tag.rpartition(":")
    return f"{{{WPML if prefix == 'wpml' else KML}}}{name}"


def _add(parent, tag, text=None):
    el = ET.SubElement(parent, _q(tag))
    if text is not None:
        el.text = _num(text) if isinstance(text, (int, float)) else str(text)
    return el


def _num(v):
    """Numbers as DJI writes them: no exponent, no trailing zeros."""
    if isinstance(v, bool) or (isinstance(v, int)):
        return str(int(v))
    out = f"{v:.8f}".rstrip("0").rstrip(".")
    return "0" if out in ("-0", "") else out


def _fill(parent, pairs):
    for tag, value in pairs:
        _add(parent, tag, value)


def _metres(a, b):
    """Rough ground distance in metres between two (lat, lon): plenty for the 2 m rule."""
    k = 111_320.0
    return math.hypot((b[0] - a[0]) * k, (b[1] - a[1]) * k * math.cos(math.radians((a[0] + b[0]) / 2)))


def route_points(waypoints):
    """The plan's waypoints as (lat, lon), dropping any within MIN_GAP_M of the one kept before it."""
    out = []
    for w in waypoints:
        p = (float(w[0]), float(w[1]))
        if not (-90 <= p[0] <= 90 and -180 <= p[1] <= 180) or not all(map(math.isfinite, p)):
            raise ValueError(f"not a latitude, longitude: {w!r}")
        if not out or _metres(out[-1], p) > MIN_GAP_M:
            out.append(p)
    return out


def _check(points, height_m, speed_ms, drone, capture, photo_every_m):
    if len(points) < 2:
        raise ValueError("a route needs at least two waypoints more than 2 m apart")
    if len(points) > 65535:
        raise ValueError("too many waypoints for a DJI route (65535 at most)")
    if not MIN_HEIGHT_M <= height_m <= MAX_HEIGHT_M:
        raise ValueError(f"heights from {MIN_HEIGHT_M:.0f} to {MAX_HEIGHT_M:.0f} m only")
    if not 0 < speed_ms <= MAX_SPEED_MS:
        raise ValueError(f"speed must be above 0 and at most {MAX_SPEED_MS:.0f} m/s")
    if drone not in DRONES:
        raise ValueError(f"drone must be one of {', '.join(DRONES)}")
    if capture not in CAPTURES:
        raise ValueError(f"capture must be one of {', '.join(CAPTURES)}")
    if capture == "photo" and not (photo_every_m and 1 <= photo_every_m <= 500):
        raise ValueError("photos need photo_every_m between 1 and 500 m")


def _mission_config(doc, height_m, speed_ms, drone):
    enum, sub, payload, _ = DRONES[drone]
    cfg = _add(doc, "wpml:missionConfig")
    _fill(cfg, [("wpml:flyToWaylineMode", "safely"),          # climb first, then fly level to the first waypoint
                ("wpml:finishAction", "goHome"),
                ("wpml:exitOnRCLost", "executeLostAction"),   # handset signal lost: leave the route and ...
                ("wpml:executeRCLostAction", "goBack"),       # ... fly back to the take-off point
                ("wpml:takeOffSecurityHeight", TAKEOFF_SAFE_M),
                ("wpml:globalTransitionalSpeed", speed_ms),
                ("wpml:globalRTHHeight", max(height_m, 50.0))])   # come home no lower than 50 m: check it clears the area
    info = _add(cfg, "wpml:droneInfo")
    _fill(info, [("wpml:droneEnumValue", enum), ("wpml:droneSubEnumValue", sub)])
    info = _add(cfg, "wpml:payloadInfo")
    _fill(info, [("wpml:payloadEnumValue", payload), ("wpml:payloadPositionIndex", 0)])


def _point(placemark, lat, lon):
    point = _add(placemark, "Point")
    _add(point, "coordinates", f"{_num(lon)},{_num(lat)}")      # KML order: longitude first


def _gimbal(group, action_id):
    action = _add(group, "wpml:action")
    _fill(action, [("wpml:actionId", action_id), ("wpml:actionActuatorFunc", "gimbalRotate")])
    p = _add(action, "wpml:actionActuatorFuncParam")
    _fill(p, [("wpml:gimbalHeadingYawBase", "north"), ("wpml:gimbalRotateMode", "absoluteAngle"),
              ("wpml:gimbalPitchRotateEnable", 1), ("wpml:gimbalPitchRotateAngle", PITCH_DEG),
              ("wpml:gimbalRollRotateEnable", 0), ("wpml:gimbalRollRotateAngle", 0),
              ("wpml:gimbalYawRotateEnable", 0), ("wpml:gimbalYawRotateAngle", 0),
              ("wpml:gimbalRotateTimeEnable", 0), ("wpml:gimbalRotateTime", 0),
              ("wpml:payloadPositionIndex", 0)])


def _camera(group, action_id, func, lenses, suffix=None):
    action = _add(group, "wpml:action")
    _fill(action, [("wpml:actionId", action_id), ("wpml:actionActuatorFunc", func)])
    p = _add(action, "wpml:actionActuatorFuncParam")
    _add(p, "wpml:payloadPositionIndex", 0)
    if suffix:
        _add(p, "wpml:fileSuffix", suffix)
    _add(p, "wpml:payloadLensIndex", lenses)
    if func != "stopRecord":
        _add(p, "wpml:useGlobalPayloadLensIndex", 0)


def _group(placemark, group_id, start, end, trigger, every=None):
    group = _add(placemark, "wpml:actionGroup")
    _fill(group, [("wpml:actionGroupId", group_id), ("wpml:actionGroupStartIndex", start),
                  ("wpml:actionGroupEndIndex", end), ("wpml:actionGroupMode", "sequence")])
    t = _add(group, "wpml:actionTrigger")
    _add(t, "wpml:actionTriggerType", trigger)
    if every is not None:
        _add(t, "wpml:actionTriggerParam", every)
    return group


def _actions(placemark, i, last, drone, capture, photo_every_m):
    """The camera's work: at the first waypoint tilt the camera down and start the video (or the photos, every
    photo_every_m metres until the last waypoint); at the last waypoint stop the video."""
    lenses = DRONES[drone][3]
    if i == 0:
        group = _group(placemark, 0, 0, 0, "reachPoint")
        _gimbal(group, 0)
        if capture == "video":
            _camera(group, 1, "startRecord", lenses, "search")
        else:
            group = _group(placemark, 1, 0, last, "multipleDistance", photo_every_m)
            _camera(group, 0, "takePhoto", lenses, "search")
    if i == last and capture == "video":
        group = _group(placemark, 2, last, last, "reachPoint")
        _camera(group, 0, "stopRecord", lenses)


def _document(author, now_ms):
    root = ET.Element(_q("kml"))
    doc = _add(root, "Document")
    if author is not None:
        _fill(doc, [("wpml:author", author), ("wpml:createTime", now_ms), ("wpml:updateTime", now_ms)])
    return root, doc


def template_kml(points, height_m, speed_ms=SPEED_MS, drone=DEFAULT_DRONE, capture="video", photo_every_m=None,
                 author="search_plan", now_ms=None):
    """wpmz/template.kml: the route as planned (DJI Pilot 2 shows and edits this one). points: [(lat, lon), ...]."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    root, doc = _document(author, now_ms)
    _mission_config(doc, height_m, speed_ms, drone)
    folder = _add(doc, "Folder")
    _fill(folder, [("wpml:templateType", "waypoint"), ("wpml:templateId", 0)])
    sys_ = _add(folder, "wpml:waylineCoordinateSysParam")
    _fill(sys_, [("wpml:coordinateMode", "WGS84"), ("wpml:heightMode", "relativeToStartPoint")])
    _fill(folder, [("wpml:autoFlightSpeed", speed_ms), ("wpml:globalHeight", height_m),
                   ("wpml:gimbalPitchMode", "usePointSetting")])
    head = _add(folder, "wpml:globalWaypointHeadingParam")
    _fill(head, [("wpml:waypointHeadingMode", "followWayline"), ("wpml:waypointHeadingPathMode", "followBadArc")])
    _add(folder, "wpml:globalWaypointTurnMode", "toPointAndStopWithDiscontinuityCurvature")
    pp = _add(folder, "wpml:payloadParam")
    _fill(pp, [("wpml:payloadPositionIndex", 0), ("wpml:imageFormat", DRONES[drone][3])])
    last = len(points) - 1
    for i, (lat, lon) in enumerate(points):
        pm = _add(folder, "Placemark")
        _point(pm, lat, lon)
        _fill(pm, [("wpml:index", i), ("wpml:useGlobalHeight", 1), ("wpml:useGlobalSpeed", 1),
                   ("wpml:useGlobalHeadingParam", 1), ("wpml:useGlobalTurnParam", 1),
                   ("wpml:gimbalPitchAngle", PITCH_DEG)])
        _actions(pm, i, last, drone, capture, photo_every_m)
    return root


def waylines_wpml(points, height_m, speed_ms=SPEED_MS, drone=DEFAULT_DRONE, capture="video", photo_every_m=None):
    """wpmz/waylines.wpml: the same route as the aircraft executes it, every value spelled out per waypoint."""
    root, doc = _document(None, None)
    _mission_config(doc, height_m, speed_ms, drone)
    folder = _add(doc, "Folder")
    _fill(folder, [("wpml:templateId", 0), ("wpml:executeHeightMode", "relativeToStartPoint"),
                   ("wpml:waylineId", 0), ("wpml:autoFlightSpeed", speed_ms)])
    last = len(points) - 1
    for i, (lat, lon) in enumerate(points):
        pm = _add(folder, "Placemark")
        _point(pm, lat, lon)
        _fill(pm, [("wpml:index", i), ("wpml:executeHeight", height_m), ("wpml:waypointSpeed", speed_ms)])
        head = _add(pm, "wpml:waypointHeadingParam")
        _fill(head, [("wpml:waypointHeadingMode", "followWayline"), ("wpml:waypointHeadingPathMode", "followBadArc")])
        turn = _add(pm, "wpml:waypointTurnParam")
        _fill(turn, [("wpml:waypointTurnMode", "toPointAndStopWithDiscontinuityCurvature"), ("wpml:waypointTurnDampingDist", 0)])
        _actions(pm, i, last, drone, capture, photo_every_m)
    return root


def _xml(root):
    ET.indent(root, "  ")
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


def kmz(waypoints, height_m, speed_ms=SPEED_MS, drone=DEFAULT_DRONE, capture="video", photo_every_m=None, now_ms=None):
    """The DJI route file (KMZ bytes) for a plan's waypoints [(lat, lon), ...] flown height_m above take-off.
    Raises ValueError with a plain message for a route DJI would not accept."""
    points = route_points(waypoints)
    _check(points, height_m, speed_ms, drone, capture, photo_every_m)
    args = (points, height_m, speed_ms, drone, capture, photo_every_m)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        stamp = time.gmtime((now_ms or time.time() * 1000) / 1000)[:6]
        for name, data in (("wpmz/template.kml", _xml(template_kml(*args, now_ms=now_ms))),
                           ("wpmz/waylines.wpml", _xml(waylines_wpml(*args)))):
            z.writestr(zipfile.ZipInfo(name, date_time=max(stamp, (1980, 1, 1, 0, 0, 0))), data, zipfile.ZIP_DEFLATED)
        z.writestr(zipfile.ZipInfo("wpmz/res/", date_time=max(stamp, (1980, 1, 1, 0, 0, 0))), b"")   # DJI's resources folder: empty
    return out.getvalue()


def area_kml(polygon, name="Search area"):
    """The searched area as a plain KML polygon (bytes), for DJI Pilot 2's area (mapping) missions or any map program.
    polygon: [(lat, lon), ...] in either direction, with or without the first corner repeated."""
    ring = [(float(a), float(b)) for a, b in polygon]
    if ring and ring[0] == ring[-1]:
        ring = ring[:-1]
    if len(ring) < 3 or not all(-90 <= a <= 90 and -180 <= b <= 180 for a, b in ring):
        raise ValueError("an area needs at least three corners, each a latitude and longitude")
    signed = sum(b0 * a1 - b1 * a0 for (a0, b0), (a1, b1) in zip(ring, ring[1:] + ring[:1]))
    if signed < 0:                                   # KML's outer boundary goes counter-clockwise (east = x, north = y)
        ring.reverse()
    root, doc = _document(None, None)
    _add(doc, "name", name)
    pm = _add(doc, "Placemark")
    _add(pm, "name", name)
    poly = _add(pm, "Polygon")
    ring_el = _add(_add(poly, "outerBoundaryIs"), "LinearRing")
    _add(ring_el, "coordinates", " ".join(f"{_num(lon)},{_num(lat)},0" for lat, lon in ring + ring[:1]))
    return _xml(root)


def from_search(search, **options):
    """The route file for the cockpit's search record (search_run.Runner.public: its plan's waypoints and height)."""
    return kmz(search["plan"]["waypoints"], float(search["height"]), **options)
