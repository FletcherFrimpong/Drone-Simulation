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
Like a real drone, it does not let the pilot argue with an empty battery:
    15 %  warning                      7 %  the autopilot flies home (the pilot may take over)
     5 %  forced landing: the sticks only steer sideways, nothing can cancel it
     2 %  the pack cannot hold a hover: the drone sinks fast
     0 %  the motors stop and the drone drops
and it will not take off below 7 % until a full battery is fitted.
"""
import atexit
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# MAVLink 2 from the first message: otherwise pymavlink starts in MAVLink 1 until the autopilot's first message
# arrives, and the fence messages (whose mission_type field MAVLink 1 lacks) fail and stop the pilot loop
os.environ.setdefault("MAVLINK20", "1")
from pymavlink import mavutil  # noqa: E402  (must come after MAVLINK20 is set)

import geo
from battery import Battery

HERE_MAP = geo.centre_of("aberdeen")     # latitude and longitude to metres from the world's centre
# The Gazebo ground: the built 1.4 km square of Aberdeen in the middle, then plain flat ground at sea level out to
# WORLD_EDGE (build_real_world.py's OUTER), so the drone can fly anywhere over Google's 3D city in that square.
# Past it there is no ground, and a drone that comes down there falls for ever. So the pilot is warned at EDGE_WARN,
# the sticks stop pushing outwards at EDGE_STOP, and the autopilot's own fence at FENCE holds the drone.
WORLD_EDGE = 10000                       # metres east or north of the centre
EDGE_WARN, EDGE_STOP, FENCE = WORLD_EDGE - 500, WORLD_EDGE - 200, WORLD_EDGE - 100
FENCE_CORNERS = [HERE_MAP.latlon(e * FENCE, n * FENCE) for e, n in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
BIN = Path(__file__).parent / "PX4-Autopilot/build/px4_sitl_default/bin"
PORT = 8091

NAMES = {"POSCTL": "POSITION", "LOITER": "HOLD", "RTL": "RETURN", "TAKEOFF": "TAKE OFF", "ALTCTL": "ALTITUDE"}   # the autopilot's mode names, in plain words
sticks = {"forward": 0.0, "right": 0.0, "up": 0.0, "turn": 0.0, "at": 0.0}
state = {"text": "waiting for the drone ...", "mode": "", "steering": False, "last": "", "link": False}
order = threading.Lock()          # one mode change at a time, so an older "take control" cannot undo a newer Land
turn = {"n": 0, "taking": False}  # n counts commands given; a take-over that started before the latest one gives way
COMMANDS = ("takeoff", "land", "home", "hold", "battery")
pack = Battery()                  # the drone's battery, when this program provides it (see the top of this file)
if os.environ.get("BATTERY_START"):   # for testing low-battery behaviour: start with a part-empty pack, e.g. BATTERY_START=0.12
    pack.used_mah = (1 - float(os.environ["BATTERY_START"])) * 5000
pack.speed = float(os.environ.get("BATTERY_FAST", 1))   # for testing: drain this many times faster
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
    """Runs the ground-station loop, and starts it again on a fresh link if it ever fails: a loop that died quietly
    would leave the page showing LIVE while the sticks, the edge guard and the battery had all stopped."""
    while True:
        try:
            ground_station()
        except Exception:
            print("  the link to the drone failed and is starting again:", flush=True)
            traceback.print_exc()
            state.update(tel=None, link=False, steering=False, ours=None, text="the link to the drone failed: starting it again")
            time.sleep(1)


def ground_station():
    """Talks to the autopilot as a ground station: sends the sticks, reads back where the drone is."""
    link = mavutil.mavlink_connection("udpout:127.0.0.1:18570", source_system=255)
    seen, last_beat, last_pack = {}, 0.0, 0.0
    fence = {"sent": 0.0, "done": False}
    while True:
        now = time.time()
        state["loop_at"] = now                        # /status checks this loop is still turning
        # the autopilot's own fence, the backstop behind keep_inside: a square inside the Gazebo ground, sent with
        # MAVLink's mission protocol (fence items); on a breach the autopilot holds (GF_ACTION=2, set at start-up)
        if state["link"] and not fence["done"] and now - fence["sent"] > 5:
            link.mav.mission_count_send(1, 1, len(FENCE_CORNERS), mavutil.mavlink.MAV_MISSION_TYPE_FENCE)
            fence["sent"] = now
        if state.get("ours") is None and state["link"]:   # is the simulator's own battery off, so this program must be the battery?
            shown = re.search(r"SIM_BAT_DRAIN \[[^\]]*\] : (\S+)", px4("param", "show", "SIM_BAT_DRAIN"))
            state["ours"] = bool(shown) and float(shown.group(1)) == 0
            print("  battery: " + ("this program is the drone's battery (battery.py)" if state["ours"] else "the simulator's own battery"), flush=True)
            if not (state.get("tel") or {}).get("armed"):
                # the autopilot keeps its settings between starts, so an earlier run stopped mid-flight can have left
                # these changed: put them back to PX4's own defaults (the start script sets NAV_DLL_ACT and COM_RCL_EXCEPT)
                px4("param", "reset", "COM_RC_IN_MODE", "MPC_LAND_RC_HELP", "MPC_LAND_SPEED")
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
            live = (state["steering"] or state.get("forced")) and now - sticks["at"] < 0.5
            f, r, u, t = (sticks[k] if live else 0.0 for k in ("forward", "right", "up", "turn"))
            if state.get("tel"):
                f, r = keep_inside(f, r, state["tel"])
            if state.get("forced"):
                u = min(u, 0.0)                       # a forced landing can be steered and hurried, never stopped
            link.mav.manual_control_send(1, int(f * 1000), int(r * 1000), int(500 + u * 500), int(t * 1000), 0)
        while True:
            m = link.recv_match(blocking=False)
            if m is None:
                break
            if m.get_type() == "HEARTBEAT" and (m.get_srcComponent() != 1 or m.autopilot == mavutil.mavlink.MAV_AUTOPILOT_INVALID):
                continue                              # the camera's or another part's heartbeat: it has no flight mode
            seen[m.get_type()] = m
            if m.get_type() in ("MISSION_REQUEST_INT", "MISSION_REQUEST") and m.mission_type == mavutil.mavlink.MAV_MISSION_TYPE_FENCE:
                lat, lon = FENCE_CORNERS[m.seq]
                link.mav.mission_item_int_send(1, 1, m.seq, mavutil.mavlink.MAV_FRAME_GLOBAL,
                                               mavutil.mavlink.MAV_CMD_NAV_FENCE_POLYGON_VERTEX_INCLUSION, 0, 1,
                                               len(FENCE_CORNERS), 0, 0, 0, int(lat * 1e7), int(lon * 1e7), 0,
                                               mission_type=mavutil.mavlink.MAV_MISSION_TYPE_FENCE)
            elif m.get_type() == "MISSION_ACK" and m.mission_type == mavutil.mavlink.MAV_MISSION_TYPE_FENCE:
                fence["done"] = m.type == mavutil.mavlink.MAV_MISSION_ACCEPTED
                print(f"  map fence {'set' if fence['done'] else f'refused ({m.type})'}: {FENCE} m around the centre", flush=True)
            if m.get_type() == "HEARTBEAT":
                state["beat"] = now
        if seen and now - state.get("beat", 0.0) > LINK_LOST:    # the simulator stopped: do not show old readings as live
            seen.clear()
            fence.update(sent=0.0, done=False)        # a restarted simulator may have forgotten it: send it again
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
            east, north = HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)
            # 65535 means the autopilot does not know its heading yet: use the attitude's yaw, or north
            heading = p.hdg / 100 if p.hdg != 65535 else (math.degrees(att.yaw) % 360 if att else 0.0)
            ext = seen.get("EXTENDED_SYS_STATE")      # the autopilot's own judgement: on the ground, taking off, flying, landing
            in_air = ext.landed_state in (2, 3, 4) if ext and ext.landed_state else p.relative_alt / 1000 > 0.3
            state["tel"] = {
                "mode": NAMES.get(state["mode"], state["mode"]), "armed": bool(armed), "steering": state["steering"],
                "east": east, "north": north, "in_air": bool(armed) and in_air,
                "lat": p.lat / 1e7, "lon": p.lon / 1e7, "height": p.relative_alt / 1000, "heading": heading,
                "amsl": p.alt / 1000,                  # height above mean sea level (picture.py turns it into TAK's ellipsoid height)
                "speed": math.hypot(p.vx, p.vy) / 100, "climb": -p.vz / 100,
                # the autopilot's own velocities, turn rate and reading time, so the page can carry the drone on
                # smoothly between readings without guessing them from two positions
                "vn": p.vx / 100, "ve": p.vy / 100, "t_ms": p.time_boot_ms,
                "yaw_rate": math.degrees(att.yawspeed) if att else 0.0,
                "roll": math.degrees(att.roll) if att else 0.0, "pitch": math.degrees(att.pitch) if att else 0.0,
                "sats": gps.satellites_visible if gps else None,
                "throttle": hud.throttle if hud else None,            # 0 to 100: how hard the motors are working (the page's sound follows it)
                "battery": sys_.battery_remaining if sys_ and sys_.battery_remaining >= 0 else None,
                "battery_min": round(pack.minutes_left, 1) if state.get("ours") else None,      # flying time left at the recent rate
                "battery_v": round(pack.volts, 2) if state.get("ours") else None,
                "battery_a": round(pack.amps, 1) if state.get("ours") else None,
                "alarm": alarm(bool(armed), east, north),
                "flight": now - state["armed_at"] if state.get("armed_at") else 0,
                "home": [*HERE_MAP.metres(home.latitude / 1e7, home.longitude / 1e7)] if home else None,
            }
            state["link"] = True
            state["text"] = (f"{state['mode']} · motors {'running' if armed else 'off'} · "
                             f"east {HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[0]:.0f} m · north {HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[1]:.0f} m · "
                             f"height {p.relative_alt / 1000:.1f} m · facing {heading:.0f}°")
        time.sleep(0.05)


LOW, CRITICAL, FORCED, FAILING = 15, 7, 5, 2       # battery percentages (see the top of this file)


def keep_inside(forward, right, tel):
    """The sticks with any push further out past EDGE_STOP taken away: along the edge and back in still work."""
    psi = math.radians(tel.get("heading") or 0)
    east = forward * math.sin(psi) + right * math.cos(psi)      # what the sticks ask for, as east and north
    north = forward * math.cos(psi) - right * math.sin(psi)
    if abs(tel.get("east", 0)) > EDGE_STOP and east * tel["east"] > 0:
        east = 0.0
    if abs(tel.get("north", 0)) > EDGE_STOP and north * tel["north"] > 0:
        north = 0.0
    return east * math.sin(psi) + north * math.cos(psi), east * math.cos(psi) - north * math.sin(psi)


def alarm(armed, east=0.0, north=0.0):
    """The battery warning for the page (it comes first), then the edge-of-the-map warning, or None."""
    edge = "EDGE OF THE MAP · TURN BACK" if armed and max(abs(east), abs(north)) > EDGE_WARN else None
    if not state.get("ours"):
        return edge
    pct = pack.charge * 100
    if state.get("dead"):
        return "BATTERY DEAD · MOTORS STOPPED · FIT A FULL BATTERY"
    if not armed:
        return f"BATTERY {pct:.0f}% · TOO LOW TO FLY · FIT A FULL BATTERY" if pct <= CRITICAL else None
    if pct <= FAILING:
        return "BATTERY FAILING · CANNOT HOLD HEIGHT"
    if pct <= FORCED:
        return "BATTERY EMPTY · FORCED LANDING · STEER SIDEWAYS ONLY"
    if pct <= CRITICAL:
        return "BATTERY CRITICAL · FLYING HOME"
    if pct <= LOW:
        return f"LOW BATTERY · {pack.minutes_left:.0f} MIN LEFT · HEAD HOME"
    return edge


def put_back(*names):
    for name in names:
        if borrowed.get(name) is not None:
            px4("param", "set", name, borrowed.pop(name))


def battery_guard():
    """Enforces the empty-battery behaviour that the autopilot alone leaves to the pilot."""
    while True:
        time.sleep(0.5)
        t = state.get("tel") or {}
        if not state.get("ours") or not t.get("armed"):
            if state.get("forced"):                   # landed (or dropped): settings back to normal
                put_back("MPC_LAND_RC_HELP", "MPC_LAND_SPEED")
            state.update(forced=False, sinking=False, returned=False)
            continue
        # in the air by the autopilot's own judgement, not by height: over lower ground than the take-off spot the
        # height goes below zero while still flying, and the battery stages must still happen there
        pct, airborne = pack.charge * 100, t.get("in_air", t.get("height", 0) > 0.3)
        if pct <= 0 and airborne:                     # the pack is flat: the motors stop
            state["dead"] = True
            state["last"] = "battery: dead, motors stopped"
            print("  battery: flat in the air, motors stopped", flush=True)
            px4("commander", "disarm", "-f")
            continue
        if FORCED < pct <= CRITICAL and airborne and not state.get("returned"):
            state["returned"] = True                  # the autopilot's battery failsafe flies home (BAT_CRIT_THR): this
            print("  battery: critical, the autopilot flies home", flush=True)   # program only stops steering
            with order:
                turn["n"] += 1
                state["steering"] = False
                state["last"] = "battery critical: flying home"
        if pct <= FORCED and airborne:
            if not state.get("forced"):
                borrow("MPC_LAND_RC_HELP", 1)         # during the landing the sticks may move it sideways
                state.update(forced=True, ever=True)
                print("  battery: empty, forced landing", flush=True)
            if pct <= FAILING and not state.get("sinking"):
                borrow("MPC_LAND_SPEED", 2.5)         # too weak to hover: comes down fast
                state["sinking"] = True
            # the landing itself is the autopilot's (BAT_EMERGEN_THR); this program only keeps UP from stopping it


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
        if self.headers.get("Host") not in HOSTS:     # a website that points its own name at this computer gets nothing
            return self.send_error(403)
        if self.path == "/status":
            stalled = time.time() - state.get("loop_at", 0.0) > LINK_LOST     # the pilot loop has stopped turning
            self.reply(json.dumps({"text": "the steering program has lost the drone" if stalled else state["text"],
                                   "steering": state["steering"], "tel": None if stalled else state.get("tel"),
                                   "link": state["link"] and not stalled, "last": state["last"]}))
        elif self.path.split("?")[0] == "/gkey.js":      # the Google Maps key for the "Real city" view, if one has been saved
            # only to this program's own page: a browser too old to say where a request comes from gets nothing either,
            # or any website could load this script and read the key
            if self.headers.get("Sec-Fetch-Site") not in ("same-origin", "none"):
                return self.send_error(403)
            kept = HERE / ".google_maps_key"
            self.reply("window.GKEY=" + json.dumps(kept.read_text().strip() if kept.exists() else "") + ";", "text/javascript")
        elif re.fullmatch(r"/models/[a-z_]+\.glb", self.path.split("?")[0]):   # the drone drawn in the real city, made by make_drone_model.py
            model = HERE / "maps" / self.path.split("?")[0].removeprefix("/models/")
            if not model.exists():
                return self.send_error(404)
            self.reply(model.read_bytes(), "model/gltf-binary")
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
                seq = float(body.get("seq", 0))       # the page numbers its messages: an older one arriving late is dropped
                if not all(math.isfinite(v) for v in (*values.values(), seq)):
                    raise ValueError("not a number")
            elif self.path == "/cmd" and body.get("name") not in COMMANDS:
                raise ValueError("unknown command")
        except (ValueError, TypeError):
            return self.send_error(400)
        if self.path == "/stick":
            if seq and seq <= sticks.get("seq", 0):
                return self.reply("{}")
            sticks["seq"] = seq
            for k, v in values.items():
                sticks[k] = max(-1.0, min(1.0, v))
            sticks["at"] = time.time()
            moving = any(v != 0 for v in values.values())    # the page's closing all-zero message must not take control back
            if moving and not state["steering"] and not turn["taking"] and not state.get("forced"):
                turn["taking"] = True
                threading.Thread(target=take_control, args=(turn["n"],), daemon=True).start()
        elif self.path == "/cmd" and body["name"] == "battery":    # swap for a full pack: only on the ground with the motors off
            if (state.get("tel") or {}).get("armed") or not state.get("ours"):
                return self.send_error(409)
            pack.swap()
            state["dead"] = False
            state["last"] = "battery: fresh pack fitted"
        elif self.path == "/cmd" and state.get("forced") and body["name"] != "land":
            state["last"] = f"{body['name']}: refused, the battery is empty and the drone is landing"
            return self.send_error(409)
        elif self.path == "/cmd" and body["name"] == "takeoff" and state.get("ours") and pack.charge * 100 <= CRITICAL:
            state["last"] = "takeoff: refused, battery too low: fit a full battery"
            return self.send_error(409)
        elif self.path == "/cmd":
            threading.Thread(target=command, args=(body["name"],), daemon=True).start()
        else:
            return self.send_error(404)
        self.reply("{}")


if __name__ == "__main__":                 # (the tests import this file without starting anything)
    atexit.register(give_back)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))     # so a plain "kill" also puts the settings back
    threading.Thread(target=pilot, daemon=True).start()
    threading.Thread(target=battery_guard, daemon=True).start()
    print(f"Fly the drone at http://localhost:{PORT}", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
