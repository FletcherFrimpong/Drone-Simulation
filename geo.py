"""Latitude and longitude to metres east and north of a world's centre, and back. Used by every program here, so the
world builder, the steering page's map and the flying tools all agree on where things are."""
import json
import math
from pathlib import Path

PLACES = Path(__file__).parent / "places"


def metres_per_degree(lat0):
    """(metres per degree of latitude, metres per degree of longitude) at latitude lat0."""
    return 111320.0, 111320.0 * math.cos(math.radians(lat0))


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


def centre_of(place="aberdeen"):
    """The flat map for a place listed in places/<place>.json."""
    c = json.loads((PLACES / f"{place}.json").read_text())["centre"]
    return Flat(c["lat"], c["lon"])
