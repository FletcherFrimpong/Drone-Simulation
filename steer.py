"""Steer the simulated drone with the keyboard or a game controller, from a web page.

    .venv/bin/python steer.py          then open  http://localhost:8091

The page (steer_page.html and steer_page.js, beside this file) shows the drone from just behind, or its own
camera (if camera_view.py is running), with its readings and controls, and sends your stick
positions here 20 times a second. This program passes them to the autopilot as a pilot's
sticks, in the autopilot's "Position" mode: let go and the drone stops and holds its spot.

Keys:   up / down arrows  forward / back      left / right arrows  turn
        W S  climb / descend                  A D  slide left / right
        T take off    L land    H fly home    Space stop and hold
        V switch between seeing the drone and seeing through its camera
Controller (standard layout): left stick climb + turn, right stick forward + sideways.

If the page is closed or stops sending for 2 seconds, the drone is told to hold its spot.

When the simulator's own battery is off (run_gazebo_world.sh sets SIM_BAT_DRAIN=0), this program is the
drone's battery: a realistic pack (battery.py) that drains with flight time and effort, reported to the autopilot.
"""
import atexit
import json
import math
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from pymavlink import mavutil

import geo
from battery import Battery

HERE_MAP = geo.centre_of("aberdeen")     # latitude and longitude to metres from the world's centre
BIN = Path(__file__).parent / "PX4-Autopilot/build/px4_sitl_default/bin"
PORT = 8091

NAMES = {"POSCTL": "POSITION", "LOITER": "HOLD", "RTL": "RETURN", "TAKEOFF": "TAKE OFF", "ALTCTL": "ALTITUDE"}   # the autopilot's mode names, in plain words
sticks = {"forward": 0.0, "right": 0.0, "up": 0.0, "turn": 0.0, "at": 0.0}
state = {"text": "waiting for the drone ...", "mode": "", "steering": False, "last": "", "link": False}
order = threading.Lock()          # one mode change at a time, so an older "take control" cannot undo a newer Land
turn = {"n": 0, "taking": False}  # n counts commands given; a take-over that started before the latest one gives way
COMMANDS = ("takeoff", "land", "home", "hold", "battery")
pack = Battery()                  # the drone's battery, when this program provides it (see the top of this file)
HOSTS = (f"localhost:{PORT}", f"127.0.0.1:{PORT}")
LINK_LOST = 3.0                   # seconds without a heartbeat before the readings are treated as stale


def px4(tool, *args):
    try:
        out = subprocess.run([str(BIN / f"px4-{tool}"), *map(str, args)], capture_output=True, text=True, timeout=15)
        return (out.stdout + out.stderr).strip()
    except subprocess.TimeoutExpired:
        return "no answer from the autopilot"
    except OSError as e:                              # the autopilot's tools are missing: it has not been built
        return f"could not run px4-{tool}: {e}"


borrowed = {}                     # autopilot settings this program changed, with the values they had before


def borrow(name, value):
    """Changes an autopilot setting, remembering what it was so it can be put back when this program closes."""
    if name not in borrowed:
        shown = re.search(rf"{name} \[[^\]]*\] : (\S+)", px4("param", "show", name))
        borrowed[name] = shown.group(1) if shown else None
        if shown and shown.group(1) != str(value):
            print(f"  autopilot setting {name}: {shown.group(1)} -> {value} while steering (put back when this program closes)", flush=True)
    px4("param", "set", name, value)


def give_back(*_):
    """On closing: puts the autopilot's settings back, unless the drone is in the air and would then fly home on its own."""
    flying = bool((state.get("tel") or {}).get("armed"))
    for name, old in list(borrowed.items()):
        if old is None:
            continue
        if flying:
            print(f"  left {name} as it is: the drone is flying. It goes back to normal when the simulator next starts.", flush=True)
        else:
            px4("param", "set", name, old)
            print(f"  autopilot setting {name} put back to {old}", flush=True)
    borrowed.clear()


def pilot():
    """Talks to the autopilot as a ground station: sends the sticks, reads back where the drone is."""
    link = mavutil.mavlink_connection("udpout:127.0.0.1:18570", source_system=255)
    seen, last_beat, last_pack = {}, 0.0, 0.0
    while True:
        now = time.time()
        if state.get("ours") is None and state["link"]:   # is the simulator's own battery off, so this program must be the battery?
            shown = re.search(r"SIM_BAT_DRAIN \[[^\]]*\] : (\S+)", px4("param", "show", "SIM_BAT_DRAIN"))
            state["ours"] = bool(shown) and float(shown.group(1)) == 0
            print("  battery: " + ("this program is the drone's battery (battery.py)" if state["ours"] else "the simulator's own battery"), flush=True)
        if state.get("ours") and now - last_pack > 0.5:
            t = state.get("tel") or {}
            pack.update(t.get("armed", False), (t["throttle"] / 100) if t.get("throttle") is not None else None,
                        steady=t.get("speed", 9) < 0.3 and abs(t.get("climb", 9)) < 0.2, now=now)
            link.mav.srcSystem, link.mav.srcComponent = 1, 180    # speak as the drone's own battery (system 1, a battery component)
            pack.send(link)
            link.mav.srcSystem, link.mav.srcComponent = 255, 0
            last_pack = now
        if now - last_beat > 1.0:
            link.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS, mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
            last_beat = now
        fresh = now - sticks["at"] < 2.0
        if state["steering"] and not fresh:           # the page went quiet: stop and hold
            state["steering"] = False
            threading.Thread(target=px4, args=("commander", "mode", "auto:loiter"), daemon=True).start()
        if state["steering"] or state.get("ever"):
            # Once the autopilot has seen sticks it must keep seeing them, or it decides the pilot is
            # lost and flies home. So when nobody is steering, keep sending centred sticks.
            live = state["steering"] and now - sticks["at"] < 0.5
            f, r, u, t = (sticks[k] if live else 0.0 for k in ("forward", "right", "up", "turn"))
            link.mav.manual_control_send(1, int(f * 1000), int(r * 1000), int(500 + u * 500), int(t * 1000), 0)
        while True:
            m = link.recv_match(blocking=False)
            if m is None:
                break
            seen[m.get_type()] = m
            if m.get_type() == "HEARTBEAT":
                state["beat"] = now
        if seen and now - state.get("beat", 0.0) > LINK_LOST:    # the simulator stopped: do not show old readings as live
            seen.clear()
            state.update(tel=None, link=False, steering=False, ours=None, text="no link to the drone (is the simulator running?)")
        if "HEARTBEAT" in seen and "GLOBAL_POSITION_INT" in seen:
            hb, p = seen["HEARTBEAT"], seen["GLOBAL_POSITION_INT"]
            state["mode"] = mavutil.mode_string_v10(hb)
            armed = hb.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
            if armed and not state.get("armed_at"):
                state["armed_at"] = now
            elif not armed:
                state["armed_at"] = None
            if "HOME_POSITION" not in seen and now - state.get("asked_home", 0) > 5:
                state["asked_home"] = now          # ask where home is (message 242) until the autopilot says
                link.mav.command_long_send(1, 1, mavutil.mavlink.MAV_CMD_REQUEST_MESSAGE, 0, 242, 0, 0, 0, 0, 0, 0)
            att, gps, sys_, home, hud = (seen.get(k) for k in ("ATTITUDE", "GPS_RAW_INT", "SYS_STATUS", "HOME_POSITION", "VFR_HUD"))
            state["tel"] = {
                "mode": NAMES.get(state["mode"], state["mode"]), "armed": bool(armed), "steering": state["steering"],
                "east": HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[0], "north": HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[1],
                "lat": p.lat / 1e7, "lon": p.lon / 1e7, "height": p.relative_alt / 1000, "heading": p.hdg / 100,
                "speed": math.hypot(p.vx, p.vy) / 100, "climb": -p.vz / 100,
                "roll": math.degrees(att.roll) if att else 0.0, "pitch": math.degrees(att.pitch) if att else 0.0,
                "sats": gps.satellites_visible if gps else None,
                "throttle": hud.throttle if hud else None,            # 0 to 100: how hard the motors are working (the page's sound follows it)
                "battery": sys_.battery_remaining if sys_ and sys_.battery_remaining >= 0 else None,
                "battery_min": round(pack.minutes_left, 1) if state.get("ours") else None,      # flying time left at the recent rate
                "battery_v": round(pack.volts, 2) if state.get("ours") else None,
                "battery_a": round(pack.amps, 1) if state.get("ours") else None,
                "flight": now - state["armed_at"] if state.get("armed_at") else 0,
                "home": [*HERE_MAP.metres(home.latitude / 1e7, home.longitude / 1e7)] if home else None,
            }
            state["link"] = True
            state["text"] = (f"{state['mode']} · motors {'running' if armed else 'off'} · "
                             f"east {HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[0]:.0f} m · north {HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[1]:.0f} m · "
                             f"height {p.relative_alt / 1000:.1f} m · facing {p.hdg / 100:.0f}°")
        time.sleep(0.05)


def take_control(started):
    """Puts the autopilot in Position mode, where it listens to the sticks."""
    try:
        with order:
            if turn["n"] != started:                  # Land, Fly home or Hold was pressed meanwhile: that wins
                return
            borrow("COM_RC_IN_MODE", 1)               # accept sticks sent over the data link (no radio handset)
            borrow("NAV_DLL_ACT", 0)
            borrow("COM_RCL_EXCEPT", 7)               # if this program is closed while the drone is holding, do not fly home
            sticks["at"] = time.time()
            state["steering"] = True
            state["ever"] = True
            time.sleep(0.6)                           # let a few stick messages arrive before changing mode
            state["last"] = px4("commander", "mode", "posctl")
    finally:
        turn["taking"] = False


def command(name):
    with order:
        turn["n"] += 1
        state["steering"] = False
        if name == "takeoff":
            borrow("NAV_DLL_ACT", 0)
            out = px4("commander", "takeoff")
        elif name == "land":
            out = px4("commander", "land")
        elif name == "home":
            out = px4("commander", "mode", "auto:rtl")
        else:
            out = px4("commander", "mode", "auto:loiter")
        state["last"] = f"{name}: {out.splitlines()[-1] if out else 'sent'}"[:160]


HERE = Path(__file__).parent
FILES = {"/": ("steer_page.html", "text/html; charset=utf-8"), "/steer_page.js": ("steer_page.js", "text/javascript; charset=utf-8"),
         "/map.jpg": ("maps/aberdeen.jpg", "image/jpeg"), "/map.json": ("maps/aberdeen.json", "application/json")}   # the place from above, made by build_real_world.py


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else body.encode())

    def do_GET(self):
        if self.path == "/status":
            self.reply(json.dumps({"text": state["text"], "steering": state["steering"], "tel": state.get("tel"),
                                   "link": state["link"], "last": state["last"]}))
        elif self.path.split("?")[0] == "/gkey.js":      # the Google Maps key for the "Real city" view, if one has been saved
            if self.headers.get("Host") not in HOSTS or self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
                return self.send_error(403)           # another website must not be able to load the key
            kept = HERE / ".google_maps_key"
            self.reply("window.GKEY=" + json.dumps(kept.read_text().strip() if kept.exists() else "") + ";", "text/javascript")
        elif self.path.split("?")[0] in FILES:        # read fresh each time, so the page can be edited without restarting this
            name, kind = FILES[self.path.split("?")[0]]
            if not (HERE / name).exists():
                return self.send_error(404)
            self.reply((HERE / name).read_bytes(), kind)
        else:
            self.send_error(404)

    def do_POST(self):
        # Only this program's own page may fly the drone: not another website open in the same browser.
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in HOSTS or (origin and origin.split("//")[-1] not in HOSTS):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(size) or "{}") if 0 <= size <= 4096 else None
            if not isinstance(body, dict):
                raise ValueError("not an object")
            if self.path == "/stick":
                values = {k: float(body.get(k, 0)) for k in ("forward", "right", "up", "turn")}
                if not all(math.isfinite(v) for v in values.values()):
                    raise ValueError("not a number")
            elif self.path == "/cmd" and body.get("name") not in COMMANDS:
                raise ValueError("unknown command")
        except (ValueError, TypeError):
            return self.send_error(400)
        if self.path == "/stick":
            for k, v in values.items():
                sticks[k] = max(-1.0, min(1.0, v))
            sticks["at"] = time.time()
            moving = any(v != 0 for v in values.values())    # the page's closing all-zero message must not take control back
            if moving and not state["steering"] and not turn["taking"]:
                turn["taking"] = True
                threading.Thread(target=take_control, args=(turn["n"],), daemon=True).start()
        elif self.path == "/cmd" and body["name"] == "battery":    # swap for a full pack: only on the ground with the motors off
            if (state.get("tel") or {}).get("armed") or not state.get("ours"):
                return self.send_error(409)
            pack.swap()
            state["last"] = "battery: fresh pack fitted"
        elif self.path == "/cmd":
            threading.Thread(target=command, args=(body["name"],), daemon=True).start()
        else:
            return self.send_error(404)
        self.reply("{}")


atexit.register(give_back)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))     # so a plain "kill" also puts the settings back
threading.Thread(target=pilot, daemon=True).start()
print(f"Fly the drone at http://localhost:{PORT}", flush=True)
try:
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
except KeyboardInterrupt:
    pass
