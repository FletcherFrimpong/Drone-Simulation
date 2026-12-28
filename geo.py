"""Latitude and longitude to metres east and north of a world's centre, and back. Used by every program here, so the
world builder, the steering page's map and the flying tools all agree on where things are."""
import json
import math
from pathlib import Path

PLACES = Path(__file__).parent / "places"


EQUATOR_RADIUS = 6378137.0            # the WGS84 ellipsoid, which GPS and the simulator both use: metres
SQUASH = 0.00669437999014            # its eccentricity squared: how far from a perfect sphere


def metres_per_degree(lat0):
    """(metres per degree of latitude, metres per degree of longitude) at latitude lat0, on the WGS84 ellipsoid.
    Treating the Earth as a sphere instead is 0.24% out east-west at Aberdeen: 1.7 m at 700 m, 17 m at 7 km."""
    s = math.sin(math.radians(lat0))
    across = EQUATOR_RADIUS / math.sqrt(1 - SQUASH * s * s)                      # radius of curvature going east-west
    along = EQUATOR_RADIUS * (1 - SQUASH) / (1 - SQUASH * s * s) ** 1.5          # and going north-south
    return math.radians(along), math.radians(across) * math.cos(math.radians(lat0))


class Flat:
    """A flat map of the ground around one centre point: fine for a few kilometres."""

    def __init__(self, lat0, lon0):
        self.lat0, self.lon0 = lat0, lon0
        self.north_m, self.east_m = metres_per_degree(lat0)

    def metres(self, lat, lon):
        """(east, north) in metres from the centre. Works on numbers and on numpy arrays."""
        return (lon - self.lon0) * self.east_m, (lat - self.lat0) * self.north_m

    def latlon(self, east, north):
        return self.lat0 + north / self.north_m, self.lon0 + east / self.east_m


CURRENT = Path(__file__).parent / "place.txt"     # the place being flown now (switch_place.py writes it)
DEFAULT_PLACE = "aberdeen"


def current_place():
    """The place being flown: the name in place.txt if it has a places/<name>.json, else Aberdeen."""
    name = CURRENT.read_text().strip() if CURRENT.exists() else ""
    return name if name and (PLACES / f"{name}.json").exists() else DEFAULT_PLACE


def centre_of(place="aberdeen"):
    """The flat map for a place listed in places/<place>.json."""
    c = json.loads((PLACES / f"{place}.json").read_text())["centre"]
    return Flat(c["lat"], c["lon"])
