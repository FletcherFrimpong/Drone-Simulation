"""The cockpit's place picker, on the server side (steer.py calls these):

    listing(current)        the ready list by country (places/cities.json), which are built, and where we are now
    search(words)           any city, town or landmark, from OpenStreetMap's free search (Nominatim)
    start_switch(choice)    starts switch_place.py on its own, to build the place if needed and restart there
    switch_status()         how that is going (switch_status.json)

OpenStreetMap's search asks for at most one request a second and an application name; results are kept, so asking
again is free. https://operations.osmfoundation.org/policies/nominatim/
"""
import json
import math
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import geo
from switch_place import SLUG, STATUS, built, slug_for

HERE = Path(__file__).parent
SEARCH = "https://nominatim.openstreetmap.org/search"
AGENT = "drone-sim-viewer/1.0 (open-source drone flight simulator)"
_asked = {"at": 0.0}
_lock = threading.Lock()
_found = {}


class Refused(Exception):
    """A switch that can't be done now; the message says why, for the cockpit to show."""


def place_info(place):
    path = geo.PLACES / f"{place}.json"
    info = json.loads(path.read_text()) if path.exists() else {}
    names = {c.get("place"): (c["name"], g["country"]) for g in ready() for c in g["cities"] if c.get("place")}
    name, country = names.get(place, (info.get("name") or place.replace("_", " ").title(), info.get("country", "")))
    return {"place": place, "name": name, "country": country}


def ready():
    return json.loads((geo.PLACES / "cities.json").read_text())["countries"]


def listing(current):
    countries = []
    for g in ready():
        cities = []
        for c in g["cities"]:
            place = c.get("place") or slug_for(c["name"])
            cities.append({**c, "place": place, "country": g["country"], "built": built(place)})
        countries.append({"country": g["country"], "cities": cities})
    return {"current": place_info(current), "countries": countries}


def parse(results):
    """OpenStreetMap's answers, as places the picker can offer: a name, its country, where it is, and what it is."""
    found = []
    for r in results if isinstance(results, list) else []:
        try:
            lat, lon = float(r["lat"]), float(r["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (-85 <= lat <= 85 and -180 <= lon <= 180):
            continue
        address = r.get("address") or {}
        name = r.get("name") or (r.get("display_name") or "").split(",")[0].strip()
        if not name:
            continue
        country = address.get("country", "")
        town = address.get("city") or address.get("town") or address.get("village") or ""
        found.append({"name": name[:80], "country": country[:60], "lat": round(lat, 5), "lon": round(lon, 5),
                      "kind": (r.get("type") or r.get("category") or "").replace("_", " ")[:30],
                      "near": town[:60] if town and town != name else "",
                      "place": slug_for(f"{name} {country}")})
    return found


def search(words):
    words = " ".join(str(words).split())[:120]
    if len(words) < 2:
        return []
    key = words.lower()
    if key in _found:
        return _found[key]
    with _lock:                                       # one request a second at most, as OpenStreetMap asks
        wait = 1.0 - (time.time() - _asked["at"])
        if wait > 0:
            time.sleep(wait)
        _asked["at"] = time.time()
        url = SEARCH + "?" + urllib.parse.urlencode({"q": words, "format": "jsonv2", "addressdetails": 1, "limit": 8})
        request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "en"})
        with urllib.request.urlopen(request, timeout=10) as r:
            found = parse(json.loads(r.read()))
    _found[key] = found
    return found


def switch_status():
    try:
        return json.loads(STATUS.read_text())
    except (OSError, ValueError):
        return None


def switching():
    s = switch_status()
    return bool(s and not s.get("done") and not s.get("failed") and time.time() - s.get("at", 0) < 1800)


def checked(choice):
    """The picker's choice, checked: (place, name, country, lat, lon). Raises Refused."""
    if not isinstance(choice, dict):
        raise Refused("not a place")
    name = " ".join(str(choice.get("name", "")).split())[:80]
    country = " ".join(str(choice.get("country", "")).split())[:60]
    place = str(choice.get("place") or slug_for(f"{name} {country}"))
    if not name or not SLUG.match(place):
        raise Refused("not a place")
    lat, lon = choice.get("lat"), choice.get("lon")
    if (geo.PLACES / f"{place}.json").exists():
        return place, name, country, None, None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        raise Refused("a new place needs a latitude and longitude") from None
    if not (math.isfinite(lat) and math.isfinite(lon) and -85 <= lat <= 85 and -180 <= lon <= 180):
        raise Refused("that position is not on the map")
    return place, name, country, lat, lon


def start_switch(choice, current, airborne):
    place, name, country, lat, lon = checked(choice)
    if airborne:
        raise Refused("land first: the simulator restarts when you change place")
    if switching():
        raise Refused("already changing place")
    if place == current:
        raise Refused(f"already at {name}")
    command = [sys.executable, str(HERE / "switch_place.py"), place, "--name", name, "--country", country]
    if lat is not None:
        command += ["--lat", repr(lat), "--lon", repr(lon)]
    STATUS.write_text(json.dumps({"place": place, "name": name, "stage": f"Getting ready to fly at {name}",
                                  "done": False, "failed": None, "at": time.time()}))
    # fully on its own, through a shell that leaves at once: it carries on while this server restarts, and this server
    # is not its ancestor, which macOS's pkill skips, so stop_all.sh could not stop this server (found switching to Accra)
    subprocess.Popen(["/bin/sh", "-c", 'nohup "$@" > switch.log 2>&1 < /dev/null &', "switch", *command], cwd=HERE,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True).wait(timeout=10)
    return {"place": place, "name": name}
