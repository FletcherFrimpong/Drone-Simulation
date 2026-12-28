"""Steer the simulated drone with the keyboard or a game controller, from a web page.

    .venv/bin/python steer.py          then open  http://localhost:8091

The page (steer_page.html and steer_page.js, beside this file) shows the drone from just behind, or what its own
camera sees, over Google's photo-real 3D Aberdeen, with its readings and controls, and sends your stick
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
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# MAVLink 2 from the first message: otherwise pymavlink starts in MAVLink 1 until the autopilot's first message
# arrives, and the fence messages (whose mission_type field MAVLink 1 lacks) fail and stop the pilot loop
os.environ.setdefault("MAVLINK20", "1")
from pymavlink import mavutil  # noqa: E402  (must come after MAVLINK20 is set)

import audit
import nofly            # no-fly zones every task leg is checked against
import weather          # the command view's weather and Go / Hold
import command as command_view    # the command view (command.py): every drone on one screen
import drones
import fleet
import flightlog
import geo
import ground
import hardware
import places
import look_again
import search_run
import separation           # its refusal(): when picture.py's automatic "keep apart" hold may not be obeyed
import wpml
from battery import Battery

PLACE = geo.current_place()            # where the simulator is (place.txt; switch_place.py restarts this program to change it)
HERE_MAP = geo.centre_of(PLACE)          # latitude and longitude to metres from the world's centre
GROUND = ground.Ground.load(PLACE)       # the ground's height everywhere, for "clear of the ground" (None in an older build)
ON_LEGS = 0.25                           # the autopilot's height for the drone standing on the ground is this far above it
# The Gazebo ground: the built 1.4 km square of Aberdeen in the middle, then plain flat ground at sea level out to
# WORLD_EDGE (build_real_world.py's OUTER), so the drone can fly anywhere over Google's 3D city in that square.
# Past it there is no ground, and a drone that comes down there falls for ever. So the pilot is warned at EDGE_WARN,
# the sticks stop pushing outwards at EDGE_STOP, and the autopilot's own fence at FENCE holds the drone.
WORLD_EDGE = 10000                       # metres east or north of the centre
EDGE_WARN, EDGE_STOP, FENCE = WORLD_EDGE - 500, WORLD_EDGE - 200, WORLD_EDGE - 100
FENCE_CORNERS = [HERE_MAP.latlon(e * FENCE, n * FENCE) for e, n in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
BIN = Path(__file__).parent / "PX4-Autopilot/build/px4_sitl_default/bin"
# One steer.py per drone (DRONE=n, default 0): its own page port, MAVLink port, PX4 instance and system id (fleet.py)
ME = fleet.drone()
PORT = ME["cockpit_port"]
SYS = drones.sysid(ME)                   # PX4 sets MAV_SYS_ID to instance + 1: messages for another id are ignored
INSTANCE = () if ME["px4_instance"] == 0 else ("--instance", str(ME["px4_instance"]))   # px4-<tool> wants this first
SIBLINGS = drones.sibling_origins(ME["n"])   # the other drones' cockpit pages, which may read /status

NAMES = {"POSCTL": "POSITION", "LOITER": "HOLD", "RTL": "RETURN", "TAKEOFF": "TAKE OFF", "ALTCTL": "ALTITUDE"}   # the autopilot's mode names, in plain words
sticks = {"forward": 0.0, "right": 0.0, "up": 0.0, "turn": 0.0, "at": 0.0}
state = {"text": "waiting for the drone ...", "mode": "", "steering": False, "last": "", "link": False,
         "auto": True}     # AUTO takes tasks (searches, gotos, looks); MANUAL is flown by hand only (the command view's switch)
MANUAL_SAID = "it is set to MANUAL: flown by hand from its cockpit (switch it to AUTO to give it tasks)"
order = threading.Lock()          # one mode change at a time, so an older "take control" cannot undo a newer Land
turn = {"n": 0, "taking": False}  # n counts commands given; a take-over that started before the latest one gives way
COMMANDS = ("takeoff", "land", "home", "hold", "battery")
pack = Battery()                  # the drone's battery, when this program provides it (see the top of this file)
if os.environ.get("BATTERY_START"):   # for testing low-battery behaviour: start with a part-empty pack, e.g. BATTERY_START=0.12
    pack.used_mah = (1 - float(os.environ["BATTERY_START"])) * 5000
pack.speed = float(os.environ.get("BATTERY_FAST", 1))   # for testing: drain this many times faster
HOSTS = (f"localhost:{PORT}", f"127.0.0.1:{PORT}")
GOTO_LOW, GOTO_HIGH, GOTO_CLEAR = 10.0, 120.0, 5.0   # /goto: metres above take-off, and least metres above the ground there
LINK_LOST = 3.0                   # seconds without a heartbeat before the readings are treated as stale
# ---- a REAL drone (hardware.py, HARDWARE.md): only when MAVLINK_URL is set; unset, everything below is the simulator's.
# Then the link is MAVLINK_URL, px4() sends MAVLink commands instead of running the simulator's tools, battery.py is
# never the battery, the simulator's map fence and map edge are not applied, and /status says REAL DRONE.
REAL = hardware.url()             # None: the simulator
REAL_OUT = hardware.Commands() if REAL else None
if REAL:
    SYS = hardware.sysid(SYS)     # a real PX4's MAV_SYS_ID (MAVLINK_SYSID, default the simulator's)


def px4(tool, *args):
    if REAL:                      # a real drone has no px4-<tool> programs: MAVLink commands, or a plain refusal
        return REAL_OUT.px4(tool, *args)
    try:
        out = subprocess.run([str(BIN / f"px4-{tool}"), *INSTANCE, *map(str, args)], capture_output=True, text=True, timeout=15)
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
    if REAL:                                          # a real drone: MAVLINK_URL (a radio, WiFi or a companion computer)
        link = hardware.connect(REAL, source_system=255)
    else:
        link = mavutil.mavlink_connection(f"udpout:127.0.0.1:{ME['gcs_port']}", source_system=255)
    seen, last_beat, last_pack = {}, 0.0, 0.0
    fence = {"sent": 0.0, "done": False}
    while True:
        now = time.time()
        state["loop_at"] = now                        # /status checks this loop is still turning
        # the autopilot's own fence, the backstop behind keep_inside: a square inside the Gazebo ground, sent with
        # MAVLink's mission protocol (fence items); on a breach the autopilot holds (GF_ACTION=2, set at start-up)
        if state["link"] and not fence["done"] and now - fence["sent"] > 5 and not REAL:    # (the simulator's map only)
            link.mav.mission_count_send(SYS, 1, len(FENCE_CORNERS), mavutil.mavlink.MAV_MISSION_TYPE_FENCE)
            fence["sent"] = now
        if REAL and state.get("ours") is None:
            state["ours"] = False                     # a real drone's battery is its own, read from SYS_STATUS: never battery.py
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
            link.mav.srcSystem, link.mav.srcComponent = SYS, 180    # speak as the drone's own battery (its system, a battery component)
            pack.send(link)
            link.mav.srcSystem, link.mav.srcComponent = 255, 0
            last_pack = now
        if now - last_beat > 1.0:
            link.mav.heartbeat_send(mavutil.mavlink.MAV_TYPE_GCS, mavutil.mavlink.MAV_AUTOPILOT_INVALID, 0, 0, 0)
            last_beat = now
        if REAL:
            REAL_OUT.send_all(link, SYS)              # take off, land, home, hold, take control: queued by px4()
        fresh = now - sticks["at"] < 2.0
        if state["steering"] and not fresh:           # the page went quiet: stop and hold
            state["steering"] = False
            threading.Thread(target=px4, args=("commander", "mode", "auto:loiter"), daemon=True).start()
        if state["steering"] or state.get("ever"):
            # Once the autopilot has seen sticks it must keep seeing them, or it decides the pilot is
            # lost and flies home. So when nobody is steering, keep sending centred sticks.
            live = (state["steering"] or state.get("forced")) and now - sticks["at"] < 0.5
            f, r, u, t = (sticks[k] if live else 0.0 for k in ("forward", "right", "up", "turn"))
            if state.get("tel") and not REAL:         # the simulator's map edge: a real drone has none
                f, r = keep_inside(f, r, state["tel"])
            if state.get("forced"):
                u = min(u, 0.0)                       # a forced landing can be steered and hurried, never stopped
            link.mav.manual_control_send(SYS, int(f * 1000), int(r * 1000), int(500 + u * 500), int(t * 1000), 0)
        goal = state.pop("goto", None)                # a goto from /goto (a TAK task): fly there and hold, in Hold mode
        if goal:
            lat, lon, amsl, *yaw = goal
            # a look-again goto (look_again.py) adds the nose's compass bearing. PX4 1.18 copies param 4 straight into
            # the setpoint's yaw, which is in radians (-pi..pi, 0 north), although MAVLink says degrees; NaN: the
            # autopilot points the nose along the way, as for every other goto
            yaw = math.radians((yaw[0] + 180) % 360 - 180) if yaw else float("nan")
            link.mav.command_int_send(SYS, 1, mavutil.mavlink.MAV_FRAME_GLOBAL, mavutil.mavlink.MAV_CMD_DO_REPOSITION, 0, 0,
                                      -1, mavutil.mavlink.MAV_DO_REPOSITION_FLAGS_CHANGE_MODE, 0, yaw,
                                      int(lat * 1e7), int(lon * 1e7), amsl)
        while True:
            m = link.recv_match(blocking=False)
            if m is None:
                break
            if m.get_type() == "HEARTBEAT" and (m.get_srcComponent() != 1 or m.autopilot == mavutil.mavlink.MAV_AUTOPILOT_INVALID):
                continue                              # the camera's or another part's heartbeat: it has no flight mode
            seen[m.get_type()] = m
            if m.get_type() in ("MISSION_REQUEST_INT", "MISSION_REQUEST") and m.mission_type == mavutil.mavlink.MAV_MISSION_TYPE_FENCE:
                lat, lon = FENCE_CORNERS[m.seq]
                link.mav.mission_item_int_send(SYS, 1, m.seq, mavutil.mavlink.MAV_FRAME_GLOBAL,
                                               mavutil.mavlink.MAV_CMD_NAV_FENCE_POLYGON_VERTEX_INCLUSION, 0, 1,
                                               len(FENCE_CORNERS), 0, 0, 0, int(lat * 1e7), int(lon * 1e7), 0,
                                               mission_type=mavutil.mavlink.MAV_MISSION_TYPE_FENCE)
            elif m.get_type() == "MISSION_ACK" and m.mission_type == mavutil.mavlink.MAV_MISSION_TYPE_FENCE:
                fence["done"] = m.type == mavutil.mavlink.MAV_MISSION_ACCEPTED
                print(f"  map fence {'set' if fence['done'] else f'refused ({m.type})'}: {FENCE} m around the centre", flush=True)
            if m.get_type() == "HEARTBEAT":
                state["beat"] = now
            if m.get_type() == "COMMAND_ACK" and m.command == mavutil.mavlink.MAV_CMD_DO_REPOSITION:
                state["last"] = "goto: " + ("on its way" if m.result == mavutil.mavlink.MAV_RESULT_ACCEPTED else f"refused by the autopilot ({m.result})")
            elif REAL and m.get_type() == "COMMAND_ACK":
                state["last"] = REAL_OUT.ack(m) or state["last"]     # the autopilot's answer to a take off, land, ...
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
                link.mav.command_long_send(SYS, 1, mavutil.mavlink.MAV_CMD_REQUEST_MESSAGE, 0, 242, 0, 0, 0, 0, 0, 0)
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
                "fix": gps.fix_type if gps else None,      # 3 = 3D fix (MAVLink GPS_FIX_TYPE)
                "faults": sensor_faults(sys_),             # the autopilot's own sensor health (SYS_STATUS), for the command view
                "throttle": hud.throttle if hud else None,            # 0 to 100: how hard the motors are working (the page's sound follows it)
                "battery": sys_.battery_remaining if sys_ and sys_.battery_remaining >= 0 else None,
                "battery_min": round(pack.minutes_left, 1) if state.get("ours") else None,      # flying time left at the recent rate
                "battery_v": round(pack.volts, 2) if state.get("ours") else None,
                "battery_a": round(pack.amps, 1) if state.get("ours") else None,
                "alarm": alarm(bool(armed), east, north),
                "clear": clearance(p.alt / 1000, east, north),     # metres between the drone's legs and the ground below
                "flight": now - state["armed_at"] if state.get("armed_at") else 0,
                "home": [*HERE_MAP.metres(home.latitude / 1e7, home.longitude / 1e7)] if home else None,
                "home_ll": [home.latitude / 1e7, home.longitude / 1e7] if home else None,   # the command view's distance home
            }
            FLIGHT.update(state["tel"], now)          # flightlog.py: take-off and landing, with the flight's figures, to audit.log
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


def clearance(amsl, east, north):
    """How far the drone is above the ground beneath it, in metres (None if the ground there isn't known)."""
    below = GROUND.height(east, north) if GROUND else None
    return None if below is None else round(amsl - ON_LEGS - below, 1)


def alarm(armed, east=0.0, north=0.0):
    """The battery warning for the page (it comes first), then the edge-of-the-map warning, or None."""
    edge = "EDGE OF THE MAP · TURN BACK" if armed and not REAL and max(abs(east), abs(north)) > EDGE_WARN else None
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
            state.pop("goto", None)                   # the sticks take over from any point not sent yet
            borrow("COM_RC_IN_MODE", 1)               # accept sticks sent over the data link (no radio handset)
            borrow("NAV_DLL_ACT", 0)
            borrow("COM_RCL_EXCEPT", 7)               # if this program is closed while the drone is holding, do not fly home
            sticks["at"] = time.time()
            state["steering"] = True
            state["ever"] = True
            audit.record("sticks", drone=ME["n"])     # audit.py: the pilot's sticks took over (once per take-over)
            time.sleep(0.6)                           # let a few stick messages arrive before changing mode
            state["last"] = px4("commander", "mode", "posctl")
    finally:
        turn["taking"] = False


SENSORS = {1: "gyro", 2: "accelerometer", 4: "compass", 8: "barometer", 32: "GPS", 32768: "motors", 65536: "radio",
           2097152: "logging", 33554432: "battery", 268435456: "pre-arm checks"}


def sensor_faults(sys_status):
    """Names of the sensors the autopilot has switched on but reports unhealthy (MAVLink SYS_STATUS), or None
    when it has not said."""
    if sys_status is None:
        return None
    bad = sys_status.onboard_control_sensors_enabled & ~sys_status.onboard_control_sensors_health
    return [name for bit, name in SENSORS.items() if bad & bit]


def goto_refusal(goal, tel):
    """Why the drone may not fly to goal ({lat, lon, alt: metres above take-off}) now, or None. tak_tasking.py checks the
    same before asking; this is the cockpit's own last word, so nothing that reaches /goto can skip it."""
    tel = tel or {}
    east, north = HERE_MAP.metres(goal["lat"], goal["lon"])
    if not state["auto"]:
        return MANUAL_SAID
    if state["steering"] or turn["taking"]:
        return "a pilot is steering"
    if state.get("forced") or (state.get("ours") and pack.charge * 100 <= LOW):
        return "the battery is too low"
    if not (tel.get("armed") and tel.get("in_air")):
        return "the drone is not flying"
    if tel.get("lat") is not None and (why := nofly.refusal((tel["lat"], tel["lon"]), (goal["lat"], goal["lon"]))):
        return why                                     # nofly.py: the leg from here would enter a no-fly zone
    if max(abs(east), abs(north)) > EDGE_WARN:
        return "that point is past the edge of the map"
    if not GOTO_LOW <= goal["alt"] <= GOTO_HIGH:
        return f"heights from {GOTO_LOW:.0f} to {GOTO_HIGH:.0f} m only"
    below = GROUND.height(east, north) if GROUND else None
    if below is not None and tel["amsl"] - tel["height"] + goal["alt"] - ON_LEGS - below < GOTO_CLEAR:
        return "that is too close to the ground there"
    return None


def path_refusal(points, alt, tel, every=25.0):
    """Why flying straight through points ([(lat, lon), ...]) at alt metres above take-off would pass too close to the
    ground anywhere along the way (sampled every `every` m), or None. goto_refusal checks only where a leg ends."""
    tel = tel or {}
    if not GROUND or tel.get("amsl") is None or len(points) < 2:
        return None
    level = tel["amsl"] - tel["height"] + alt - ON_LEGS        # the drone's sea-level height on the legs
    flat = [HERE_MAP.metres(lat, lon) for lat, lon in points]
    for i, ((e0, n0), (e1, n1)) in enumerate(zip(flat, flat[1:])):
        steps = max(1, int(math.hypot(e1 - e0, n1 - n0) // every))
        for k in range(steps + 1):
            e, n = e0 + (e1 - e0) * k / steps, n0 + (n1 - n0) * k / steps
            below = GROUND.height(e, n)
            if below is not None and level - below < GOTO_CLEAR:
                return f"leg {i + 1} passes too close to the ground ({level - below:.0f} m clear): search higher"
    return None


def goto(goal, by):
    """Hands a goto to the pilot loop, which owns the link to the autopilot. A newer command or the sticks win."""
    with order:
        turn["n"] += 1
        state["steering"] = False
        tel = state.get("tel") or {}
        state["goto"] = (goal["lat"], goal["lon"], tel["amsl"] - tel["height"] + goal["alt"])   # sea level, as drone.py does
        state["last"] = f"goto from {by}: {goal['alt']:.0f} m up"


def command(name):
    with order:
        turn["n"] += 1
        state["steering"] = False
        state.pop("goto", None)        # a search or look point not sent yet must never follow (and undo) this command
        state["last_cmd"] = (name, time.time())     # a separation hold may not undo a Land or Fly home just pressed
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


# "Search this area" (search_run.py): a search shape from iTAK waits for Approve here, then is flown waypoint by
# waypoint through goto_refusal and goto, exactly like a /goto; any other command or the sticks end it
def search_goto(goal, expected=None):
    """A search's next waypoint, sent only if no other command (a Land, Hold, a goto, the sticks) came since the search
    last sent one or was approved: the check and the send are one step under the command lock."""
    with order:
        if expected is not None and turn["n"] != expected:
            return search_run.TOOK_OVER
        refusal = goto_refusal(goal, state.get("tel"))
        if refusal is None:
            turn["n"] += 1
            state["steering"] = False
            tel = state.get("tel") or {}
            state["goto"] = (goal["lat"], goal["lon"], tel["amsl"] - tel["height"] + goal["alt"])   # as goto() does
            state["last"] = f"goto from search: {goal['alt']:.0f} m up"
        return refusal


SEARCH = search_run.Runner(fly=search_goto, check=lambda goal: goto_refusal(goal, state.get("tel")), turn=lambda: turn["n"],
                           looking=lambda: (LOOK.current or {}).get("state") == look_again.FLYING,
                           hold=lambda: threading.Thread(target=command, args=("hold",), daemon=True).start(), drone=ME["n"],
                           clear=lambda points, alt: path_refusal(points, alt, state.get("tel")),
                           # the ground's height above sea level, so a search follows the hills (terrain.py)
                           ground=(lambda lat, lon: GROUND.height(*HERE_MAP.metres(lat, lon))) if GROUND else None)


# "Look again" (look_again.py): the drone circles a possible find with its nose pointing in, point by point through
# goto_refusal and the command counter exactly like a search's waypoints; any other command or the sticks end it
def look_goto(goal, expected):
    """A look's next point ({lat, lon, alt, yaw}), sent only if no other command came since the look last sent one."""
    with order:
        if turn["n"] != expected:
            return look_again.TOOK_OVER
        refusal = goto_refusal(goal, state.get("tel"))
        if refusal is None:
            turn["n"] += 1
            state["steering"] = False
            tel = state.get("tel") or {}
            state["goto"] = (goal["lat"], goal["lon"], tel["amsl"] - tel["height"] + goal["alt"], goal["yaw"])
            state["last"] = f"look again: {goal['alt']:.0f} m up, facing {goal['yaw']:.0f}°"
        return refusal


LOOK = look_again.Runner(fly=look_goto, check=lambda goal: goto_refusal(goal, state.get("tel")), turn=lambda: turn["n"],
                         clear=lambda points, alt: path_refusal(points, alt, state.get("tel")),
                         hold=lambda: threading.Thread(target=command, args=("hold",), daemon=True).start(),
                         searching=lambda: (SEARCH.current or {}).get("state") in (search_run.APPROVED, search_run.FLYING),
                         drone=ME["n"])
FLIGHT = flightlog.Tracker(ME["n"], PLACE)     # flightlog.py: watches the readings for take-off and landing
command_view.ROUTES.clear = path_refusal         # routes.py: each route's legs checked against the ground up front


HERE = Path(__file__).parent
FILES = {"/": ("steer_page.html", "text/html; charset=utf-8"), "/steer_page.js": ("steer_page.js", "text/javascript; charset=utf-8"),
         "/team_layer.js": ("team_layer.js", "text/javascript; charset=utf-8"),    # the iTAK / ATAK team on the maps
         "/landing_view.js": ("landing_view.js", "text/javascript; charset=utf-8"),    # the drone's drawn size and the landing camera
         "/finds_layer.js": ("finds_layer.js", "text/javascript; charset=utf-8"),  # possible people the camera spotted
         "/fleet_layer.js": ("fleet_layer.js", "text/javascript; charset=utf-8"),  # the other drones: a switcher and their markers
         "/search_layer.js": ("search_layer.js", "text/javascript; charset=utf-8"),    # "search this area": approve, progress, stop
         "/export_layer.js": ("export_layer.js", "text/javascript; charset=utf-8"),    # Export KML / GPX links (export.py)
         "/join_layer.js": ("join_layer.js", "text/javascript; charset=utf-8"),    # Scan to watch: invite a viewer by QR (tak_join.py)
         "/command": ("command.html", "text/html; charset=utf-8"),      # the command view: every drone on one screen
         "/command.js": ("command.js", "text/javascript; charset=utf-8"),
         "/chat_layer.js": ("chat_layer.js", "text/javascript; charset=utf-8"),    # the command view's team chat and emergency
         "/ops_layer.js": ("ops_layer.js", "text/javascript; charset=utf-8"),      # mission chip, weather Go/Hold, health, no-fly zones
         "/route_layer.js": ("route_layer.js", "text/javascript; charset=utf-8"),     # routes, live video, layers (command view)
         "/panel_layer.js": ("panel_layer.js", "text/javascript; charset=utf-8"),  # the Fuselab-style command panel layout
         "/draw_layer.js": ("draw_layer.js", "text/javascript; charset=utf-8"),    # command view: markers, shapes, measure, MGRS
         "/map.json": (f"maps/{PLACE}.json", "application/json")}   # where the place is and where the sea starts, made by build_real_world.py


TEAM = "http://127.0.0.1:8092/team"     # picture.py, the TAK hub: who is connected with iTAK / ATAK, and the chat


def ask_team(path="", body=None):
    """picture.py's /team (or a POST to /team/chat) as a dict; an empty team if the hub is not running."""
    req = urllib.request.Request(TEAM + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return {"people": [], "chat": [], "hub": False, "error": "the team picture (picture.py) is not running"}


def ask_hub(path, body=None):
    """picture.py's GET or POST <path> as a dict (the command view's map objects); an error if it is not running."""
    req = urllib.request.Request("http://127.0.0.1:8092" + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return {"error": "the team picture (picture.py) is not running", "objects": []}


FINDS = "http://127.0.0.1:8092/finds"   # picture.py: possible people the camera spotted (tak_finds.py)


def ask_finds(path="", body=None):
    """picture.py's /finds, /finds/<n>.jpg or a POST to /finds/<n>, passed through: (status, content type, bytes)."""
    req = urllib.request.Request(FINDS + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, r.headers.get("Content-Type", "application/json"), r.read()
    except urllib.error.HTTPError as e:            # picture.py said no (no such find): pass its answer on
        return e.code, e.headers.get("Content-Type", "application/json"), e.read()
    except OSError:
        return 200, "application/json", json.dumps({"finds": [], "hub": False, "error": "the team picture (picture.py) is not running"}).encode()


JOIN = "http://127.0.0.1:8092/join"     # picture.py: Scan to watch, one-time iTAK links for viewers (tak_join.py)


def ask_join(path, body=None):
    """picture.py's GET /join/people or POST /join/invite|revoke, passed through: (status, bytes)."""
    req = urllib.request.Request(JOIN + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:     # an invite makes a 2048-bit key: a second or two
            return r.status, r.read()
    except urllib.error.HTTPError as e:            # picture.py said no (a bad or revoked name): pass its answer on
        return e.code, e.read()
    except OSError:
        return 503, json.dumps({"people": [], "error": "the team picture (picture.py) is not running"}).encode()


def asked_by(body, origin):
    """audit.py: who asked, for the audit log: the operator's name the cockpit page sends as "by", else "cockpit" (a
    page that sent none), else picture.py (a phone's task, which picture.py records with the phone's name)."""
    return str(body.get("by") or ("cockpit" if origin else "phone (picture.py)"))[:40]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body, kind="application/json", headers=()):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else body.encode())

    def do_GET(self):
        if self.headers.get("Host") not in HOSTS:     # a website that points its own name at this computer gets nothing
            return self.send_error(403)
        if self.path == "/status":
            stalled = time.time() - state.get("loop_at", 0.0) > LINK_LOST     # the pilot loop has stopped turning
            said = {"text": "the steering program has lost the drone" if stalled else state["text"],
                    "steering": state["steering"], "tel": None if stalled else state.get("tel"), "auto": state["auto"],
                    "link": state["link"] and not stalled, "last": state["last"]}
            if REAL:                                  # a real aircraft: say so first, on every reading (HARDWARE.md)
                said.update(hardware.status(REAL), text=hardware.mark(said["text"]))
            self.reply(json.dumps(said),
                       # the other drones' cockpit pages draw this drone too: only they may read it, each origin by name
                       headers=[("Access-Control-Allow-Origin", self.headers["Origin"]), ("Vary", "Origin")] if self.headers.get("Origin") in SIBLINGS else ())
        elif self.path == "/command/nofly":          # the no-fly zones (nofly.py)
            self.reply(json.dumps({"zones": nofly.load()}))
        elif self.path == "/command/weather":        # weather at the drones, and Go / Hold (weather.py)
            tel = state.get("tel") or {}
            lat, lon = (tel["lat"], tel["lon"]) if tel.get("lat") is not None else (HERE_MAP.lat0, HERE_MAP.lon0)
            w = weather.fetch(lat, lon)
            call, why = weather.go_hold(w)
            self.reply(json.dumps({**w, "call": call, "why": why}))
        elif self.path == "/command/objects":        # markers, shapes and routes, the phones' and the command view's
            self.reply(json.dumps(ask_hub("/objects")))
        elif self.path == "/command/state":          # the command view (command.py): every drone, the team, finds, events
            self.reply(json.dumps(command_view.state()))
        elif self.path == "/fleet":                  # the drones being flown, so the page can switch between their cockpits
            self.reply(json.dumps({"me": ME["n"], "drones": drones.listing()}))
        elif self.path.split("?")[0] == "/gkey.js":      # the Google Maps key for the "Real city" view, if one has been saved
            # only to this program's own page: a browser too old to say where a request comes from gets nothing either,
            # or any website could load this script and read the key
            if self.headers.get("Sec-Fetch-Site") not in ("same-origin", "none"):
                return self.send_error(403)
            kept = HERE / ".google_maps_key"
            self.reply("window.GKEY=" + json.dumps(kept.read_text().strip() if kept.exists() else "") + ";", "text/javascript")
        elif self.path == "/search":                 # the search waiting or flying, its plan and coverage (search_run.py)
            self.reply(json.dumps(SEARCH.status(state.get("tel"))))
        elif self.path == "/look":                   # the look-again circle flying or last flown (look_again.py)
            self.reply(json.dumps(LOOK.status()))
        elif self.path in ("/search/export.kmz", "/search/area.kml"):   # the latest search for DJI Pilot 2 (wpml.py, HARDWARE.md)
            s = SEARCH.status().get("search")
            if not s:
                return self.send_error(404, "no search yet")
            try:
                kmz = self.path.endswith(".kmz")
                # the DJI route is flown at one height above take-off: refuse one that would pass too near the ground
                if kmz and (why := path_refusal([tuple(p) for p in s["plan"]["waypoints"]], float(s["height"]),
                                                state.get("tel"))):
                    raise ValueError(f"at one fixed height of {s['height']:.0f} m (DJI): {why}")
                body = wpml.from_search(s) if kmz else wpml.area_kml(s["polygon"], s.get("name") or "Search area")
            except ValueError as e:
                return self.send_error(409, str(e))
            self.reply(body, "application/vnd.google-earth.kmz" if kmz else "application/vnd.google-earth.kml+xml",
                       headers=[("Content-Disposition", f'attachment; filename="search_{s["id"]}.{"kmz" if kmz else "kml"}"'),
                                ("Cache-Control", "no-store")])
        elif self.path == "/team":                   # the iTAK / ATAK team and their chat, from picture.py
            self.reply(json.dumps(ask_team()))
        elif re.fullmatch(r"/finds(/\d{1,5}\.jpg)?", self.path):     # possible people and their pictures, from picture.py
            status, kind, body = ask_finds(self.path.removeprefix("/finds"))
            self.send_response(status)
            self.send_header("Content-Type", kind if kind in ("application/json", "image/jpeg") else "text/plain")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/join/people":            # Scan to watch: who was invited, and whether their link was used
            status, body = ask_join("/people")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/places":                 # the place picker: the ready list and where we are
            self.reply(json.dumps({**places.listing(PLACE), "switch": places.switch_status()}))
        elif self.path == "/switch":                 # how a change of place is going
            self.reply(json.dumps({"current": PLACE, "switch": places.switch_status()}))
        elif self.path.startswith("/places/search?"):    # any city, town or landmark, from OpenStreetMap
            words = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0]
            try:
                self.reply(json.dumps({"found": places.search(words)}))
            except (OSError, ValueError):
                self.reply(json.dumps({"found": [], "error": "the map search is not answering: try again"}))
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
            # a relief search carries its waypoints (relief.py); so does a route drawn on the command view (routes.py)
            most = 65536 if self.path in ("/search/request", "/command/route") else 4096
            body = json.loads(self.rfile.read(size) or "{}") if 0 <= size <= most else None
            if not isinstance(body, dict):
                raise ValueError("not an object")
            if self.path == "/stick":
                values = {k: float(body.get(k, 0)) for k in ("forward", "right", "up", "turn")}
                seq = float(body.get("seq", 0))       # the page numbers its messages: an older one arriving late is dropped
                if not all(math.isfinite(v) for v in (*values.values(), seq)):
                    raise ValueError("not a number")
            elif self.path == "/command/act":        # the command view: an action passed to one drone's own cockpit
                ok, said = command_view.act(body)
                return self.reply(json.dumps({"ok": True, "said": said} if ok else {"error": said}))
            elif self.path == "/command/nofly":       # a new no-fly zone: kept, and drawn on every phone
                ok, zone = nofly.add(body.get("name"), body.get("polygon") or [], asked_by(body, origin))
                if not ok:
                    return self.reply(json.dumps({"error": zone}))
                audit.record("nofly", drone=ME["n"], id=zone["id"], name=zone["name"], by=asked_by(body, origin))
                ask_hub("/objects", {"xml": nofly.cot(zone, time.time()), "by": asked_by(body, origin)})
                return self.reply(json.dumps({"ok": True, "zone": zone}))
            elif self.path == "/command/nofly/delete":
                zid = str(body.get("id") or "")
                if not nofly.remove(zid):
                    return self.reply(json.dumps({"error": "no such zone"}))
                audit.record("nofly_delete", drone=ME["n"], id=zid, by=asked_by(body, origin))
                ask_hub("/objects/delete", {"uid": f"cmd.nofly.{zid}", "by": asked_by(body, origin)})
                return self.reply(json.dumps({"ok": True}))
            elif self.path in ("/command/objects", "/command/objects/delete"):    # to every phone (map_objects.py)
                return self.reply(json.dumps(ask_hub(self.path.removeprefix("/command"), {**body, "by": asked_by(body, origin)})))
            elif self.path == "/command/search":     # a search drawn on the command view's map, for one drone or several
                ok, said = command_view.MISSION.start(body)
                return self.reply(json.dumps({"ok": True, "said": said} if ok else {"error": said}))
            elif self.path in ("/command/route", "/command/route/stop"):    # routes.py: a waypoint route, or stop it
                if self.path == "/command/route":
                    ok, said = command_view.ROUTES.start({**body, "by": asked_by(body, origin)})
                elif isinstance(body.get("drone"), int):
                    ok, said = command_view.ROUTES.stop(body["drone"], asked_by(body, origin))
                else:
                    ok, said = False, "which drone?"
                audit.record("route" if self.path == "/command/route" else "route_stop", drone=body.get("drone"),    # audit.py
                             by=asked_by(body, origin), name=str(body.get("name") or "")[:30], ok=ok, said=said)
                return self.reply(json.dumps({"ok": True, "said": said} if ok else {"error": said}))
            elif self.path == "/command/launch":     # "+ Drone": another simulated drone (launcher.py)
                if REAL:
                    return self.reply(json.dumps({"error": "a real drone is connected: launching works in the simulator only"}))
                ok, said = command_view.LAUNCHER.launch(asked_by(body, origin))
                audit.record("launch", drone=ME["n"], by=asked_by(body, origin), ok=ok, said=said)    # audit.py
                return self.reply(json.dumps({"ok": True, "said": said} if ok else {"error": said}))
            elif self.path == "/team/chat":          # a line from the cockpit to the whole team
                text = body.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 300:
                    raise ValueError("no text")
                to = body.get("to")                  # chat_layer.js: {uid, callsign} for a direct message to one phone
                if to is not None and not (isinstance(to, dict) and isinstance(to.get("uid"), str) and isinstance(to.get("callsign"), str)):
                    raise ValueError("to: {uid, callsign}")
                ask = {"text": text.strip(), **({"to": {"uid": to["uid"][:120], "callsign": to["callsign"][:40]}} if to else {})}
                return self.reply(json.dumps(ask_team("/chat", ask)))
            elif self.path == "/command/alert":      # chat_layer.js: "Alert all", an emergency to every phone, or cancel it
                if body.get("kind") not in ("911", "cancel"):
                    raise ValueError("kind: 911 or cancel")
                ask = {"kind": body["kind"], "text": str(body.get("text") or "")[:300], "by": asked_by(body, origin)}
                return self.reply(json.dumps(ask_hub("/alert", ask)))
            elif re.fullmatch(r"/finds/\d{1,5}", self.path):     # the pilot confirms a possible person, or calls it false
                if body.get("state") not in ("confirmed", "false"):
                    raise ValueError("not a state")
                status, _, said = ask_finds(self.path.removeprefix("/finds"), {"state": body["state"]})
                return self.reply(said if status == 200 else json.dumps({"error": f"picture.py said {status}"}))
            elif self.path in ("/join/invite", "/join/revoke"):     # Scan to watch: a viewer's QR, or cutting one off
                name = body.get("name")
                if not isinstance(name, str) or not name.strip() or len(name) > 32:
                    raise ValueError("no name")
                ask = {"name": name.strip(), **({"replace": bool(body["replace"])} if "replace" in body else {})}
                status, said = ask_join(self.path.removeprefix("/join"), ask)
                try:
                    answer = json.loads(said or b"{}")
                except ValueError:
                    answer = {"error": f"picture.py said {status}"}
                audit.record(self.path.replace("/", "_").strip("_"), who=ask["name"], by=asked_by(body, origin),    # audit.py
                             ok=status == 200, said=answer.get("error"), dropped=answer.get("dropped"))
                self.send_response(200 if status == 200 else status if 400 <= status < 600 else 502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return self.wfile.write(json.dumps(answer).encode())
            elif self.path == "/place":
                if REAL:                              # changing place restarts the simulator: nothing to do with a real drone
                    return self.reply(json.dumps({"error": "a real drone is connected (MAVLINK_URL): the place is not changed from here"}))
                tel = state.get("tel") or {}
                try:
                    chosen = places.start_switch(body, PLACE, bool(tel.get("armed") or tel.get("in_air")))
                except places.Refused as e:
                    return self.reply(json.dumps({"error": str(e)}))
                state["last"] = f"moving to {chosen['name']}"
                audit.record("place", drone=ME["n"], to=chosen["name"], by=asked_by(body, origin))    # audit.py
                return self.reply(json.dumps({"ok": True, **chosen}))
            elif self.path == "/mode":                # the command view's MANUAL / AUTO switch for this drone
                if not isinstance(body.get("auto"), bool):
                    raise ValueError("auto: true or false")
                state["auto"] = body["auto"]
                state["last"] = f"set to {'AUTO' if body['auto'] else 'MANUAL'}"
                audit.record("mode", drone=ME["n"], auto=body["auto"], by=asked_by(body, origin))    # audit.py
                return self.reply(json.dumps({"ok": True, "said": state["last"]}))
            elif self.path in ("/search/request", "/search/approve", "/look") and not state["auto"]:
                return self.reply(json.dumps({"error": MANUAL_SAID}))     # a MANUAL drone takes no tasks
            elif self.path.startswith("/search/"):    # request (picture.py), approve, stop, refuse (the cockpit)
                return self.reply(json.dumps(search_run.post(SEARCH, self.path, body)))
            elif self.path in ("/look", "/look/stop"):    # look again: circle a possible find, or stop (look_again.py)
                answer = look_again.post(LOOK, self.path, body, state.get("tel"))
                audit.record("look_stop" if self.path == "/look/stop" else "look", drone=ME["n"],      # audit.py
                             by=str(body.get("by") or "cockpit")[:40], lat=body.get("lat"), lon=body.get("lon"),
                             ok="error" not in answer, said=answer.get("said") or answer.get("error"))
                return self.reply(json.dumps(answer))
            elif self.path == "/cmd" and body.get("name") not in COMMANDS:
                raise ValueError("unknown command")
            elif self.path == "/goto":                # a TAK task from picture.py: {lat, lon, alt (above take-off), by}
                goal = {k: float(body[k]) for k in ("lat", "lon", "alt")}
                if not all(math.isfinite(v) for v in goal.values()):
                    raise ValueError("not a number")
        except (ValueError, TypeError, KeyError):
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
            audit.record("battery_swap", drone=ME["n"], by=asked_by(body, origin))    # audit.py
            state["dead"] = False
            state["last"] = "battery: fresh pack fitted"
        elif self.path == "/cmd" and state.get("forced") and body["name"] != "land":
            state["last"] = f"{body['name']}: refused, the battery is empty and the drone is landing"
            return self.send_error(409)
        elif self.path == "/cmd" and body["name"] == "takeoff" and state.get("ours") and pack.charge * 100 <= CRITICAL:
            state["last"] = "takeoff: refused, battery too low: fit a full battery"
            return self.send_error(409)
        # picture.py's separation monitor (separation.py) holding this drone to keep it from another: the cockpit has
        # the last word, so a pilot who took the sticks a moment ago, or a drone on the ground or landing, is left alone
        elif self.path == "/cmd" and body.get("by") == separation.BY and (
                refusal := separation.refusal(state.get("tel"), state["steering"] or turn["taking"], state.get("last_cmd"))):
            state["last"] = f"separation hold: refused, {refusal}"
            return self.send_error(409, refusal)
        elif self.path == "/cmd":
            audit.record("command", drone=ME["n"], name=body["name"], by=asked_by(body, origin))    # audit.py
            threading.Thread(target=command, args=(body["name"],), daemon=True).start()
        elif self.path == "/goto":
            refusal = goto_refusal(goal, state.get("tel"))
            if refusal:
                state["last"] = f"goto: refused, {refusal}"
                audit.record("goto_refused", drone=ME["n"], by=asked_by(body, origin), reason=refusal, **goal)    # audit.py
                return self.send_error(409, refusal)
            goto(goal, str(body.get("by", "?"))[:40])
            audit.record("goto", drone=ME["n"], by=asked_by(body, origin), **goal)    # audit.py
        else:
            return self.send_error(404)
        self.reply("{}")


if __name__ == "__main__":                 # (the tests import this file without starting anything)
    atexit.register(give_back)
    audit.start()                          # audit.py: this drone's commands, searches and flights go to audit.log
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))     # so a plain "kill" also puts the settings back
    threading.Thread(target=pilot, daemon=True).start()
    threading.Thread(target=battery_guard, daemon=True).start()
    threading.Thread(target=search_run.loop, args=(SEARCH, lambda: state.get("tel")), daemon=True).start()
    threading.Thread(target=search_run.loop, args=(LOOK, lambda: state.get("tel")), daemon=True).start()   # moves a look on
    print(f"Fly the drone at http://localhost:{PORT}", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
