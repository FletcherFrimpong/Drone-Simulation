"""Weather at the search area and a Go / Hold call before take-off, for the command view's weather panel.

Live conditions come from Open-Meteo (https://open-meteo.com/en/docs: free, no key; only the area's latitude and
longitude are sent), kept 10 minutes. go_hold() compares them with what a small quadcopter like the X500 can fly in:

    wind  over 10 m/s, or gusts over 13 m/s    HOLD   (over 7 / 10 m/s: CAUTION)
    rain  over 0.5 mm in the hour                HOLD   (the X500 is not waterproof; any: CAUTION)
    visibility under 1 km                        HOLD   (the pilot must keep the drone in sight; under 3 km: CAUTION)
    air below -10 or above 40 C                  HOLD   (the battery; below 0 or above 35: CAUTION)

These are this project's own working limits for a small multirotor, not a rule from an aviation authority: the
pilot in charge decides, as always. In the simulator nothing stops a flight on weather; the call is advice.
"""
import json
import threading
import time
import urllib.parse
import urllib.request

URL = "https://api.open-meteo.com/v1/forecast"
FIELDS = "temperature_2m,relative_humidity_2m,precipitation,weather_code,cloud_cover,wind_speed_10m,wind_direction_10m,wind_gusts_10m,visibility"
KEEP = 600                      # seconds a reading is reused
GO, CAUTION, HOLD = "GO", "CAUTION", "HOLD"
LIMITS = {  # name: (caution above, hold above) or for "low" kinds (caution below, hold below)
    "wind": (7.0, 10.0), "gust": (10.0, 13.0), "rain": (0.0, 0.5),
}
CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
         51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
         71: "light snow", 73: "snow", 75: "heavy snow", 80: "showers", 81: "heavy showers", 82: "violent showers",
         95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail"}
_cache = {}
_lock = threading.Lock()


def fetch(lat, lon, opener=urllib.request.urlopen, now=None):
    """The current weather at (lat, lon) as a dict, or {"error": why}. Cached per 0.01 degree for KEEP seconds."""
    now = now or time.time()
    key = (round(lat, 2), round(lon, 2))
    with _lock:
        got = _cache.get(key)
        if got and now - got[0] < KEEP:
            return got[1]
    query = urllib.parse.urlencode({"latitude": f"{lat:.3f}", "longitude": f"{lon:.3f}", "current": FIELDS,
                                    "wind_speed_unit": "ms", "timezone": "auto"})
    try:
        req = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": "drone-sim-weather/1"})
        with opener(req, timeout=6) as r:
            data = json.loads(r.read())
        c = data["current"]
        out = {"temp": c.get("temperature_2m"), "humidity": c.get("relative_humidity_2m"), "rain": c.get("precipitation"),
               "code": c.get("weather_code"), "sky": CODES.get(c.get("weather_code"), "unknown"), "cloud": c.get("cloud_cover"),
               "wind": c.get("wind_speed_10m"), "wind_from": c.get("wind_direction_10m"), "gust": c.get("wind_gusts_10m"),
               "visibility": c.get("visibility"), "time": c.get("time"), "source": "Open-Meteo", "fetched": now}
    except (OSError, ValueError, KeyError, TypeError) as e:
        return {"error": f"no weather ({type(e).__name__})"}
    with _lock:
        _cache[key] = (now, out)
    return out


def go_hold(w):
    """(GO | CAUTION | HOLD, [reasons]) for a weather dict from fetch()."""
    if not w or w.get("error"):
        return CAUTION, ["no weather reading: check conditions yourself"]
    worst, why = GO, []

    def flag(level, text):
        nonlocal worst
        why.append(text)
        if level == HOLD or worst == GO:
            worst = level if worst != HOLD else HOLD

    for key, label in (("wind", "wind"), ("gust", "gusts")):
        v = w.get(key)
        if isinstance(v, (int, float)):
            caution, hold = LIMITS[key]
            if v > hold:
                flag(HOLD, f"{label} {v:.0f} m/s (limit {hold:.0f})")
            elif v > caution:
                flag(CAUTION, f"{label} {v:.0f} m/s")
    rain = w.get("rain")
    if isinstance(rain, (int, float)):
        if rain > LIMITS["rain"][1]:
            flag(HOLD, f"rain {rain:.1f} mm/h: the drone is not waterproof")
        elif rain > 0:
            flag(CAUTION, f"light rain {rain:.1f} mm/h")
    vis = w.get("visibility")
    if isinstance(vis, (int, float)):
        if vis < 1000:
            flag(HOLD, f"visibility {vis / 1000:.1f} km: keep the drone in sight")
        elif vis < 3000:
            flag(CAUTION, f"visibility {vis / 1000:.1f} km")
    t = w.get("temp")
    if isinstance(t, (int, float)):
        if t < -10 or t > 40:
            flag(HOLD, f"{t:.0f} C is hard on the battery")
        elif t < 0 or t > 35:
            flag(CAUTION, f"{t:.0f} C: the battery will not last as long")
    if w.get("code") in (95, 96, 99):
        flag(HOLD, "thunderstorm")
    return worst, why or ["within limits"]
