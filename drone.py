"""Plain commands for the simulated drone, used by the exercises in EXERCISES.md.

    .venv/bin/python drone.py status              what the drone is doing right now
    .venv/bin/python drone.py watch 30            the same, every 2 seconds for 30 seconds
    .venv/bin/python drone.py takeoff             climb to 2.5 m and hover
    .venv/bin/python drone.py forward 20          move 20 m the way it faces; also back, left, right, up, down
    .venv/bin/python drone.py turn 90             turn 90 degrees to the right (use -90 for left)
    .venv/bin/python drone.py goto 100 0 30       fly to 100 m east, 0 m north of the world centre, 30 m up
    .venv/bin/python drone.py square 60 25        fly a 60 m square at 25 m up
    .venv/bin/python drone.py home                fly back to the take-off point and land
    .venv/bin/python drone.py land                land where it is
    .venv/bin/python drone.py break gps           make the autopilot lose GPS
    .venv/bin/python drone.py fix gps             give GPS back
    .venv/bin/python drone.py battery             how to test a low battery (steer.py is the drone's battery now)
    .venv/bin/python drone.py set NAME VALUE      change an autopilot setting, e.g. set NAV_RCL_ACT 2
    .venv/bin/python drone.py get NAME            read an autopilot setting

The simulator must be running first: ./run_gazebo_world.sh aberdeen
"""
import math
import subprocess
import sys
import time
from pathlib import Path

from pymavlink import mavutil

import geo

BATTERY = """The drone's battery is steer.py's (battery.py); the simulator's own is off (SIM_BAT_DRAIN=0).
To test a low battery, give steer.py a part-empty pack, e.g. 18 %, with the drone on the ground:
    pkill -f '[Pp]ython[0-9.]* ([^ ]*/)?steer\\.py'      stop the running one (or Ctrl-C in its terminal)
    BATTERY_START=0.18 .venv/bin/python steer.py          add BATTERY_FAST=5 to drain five times faster
then take off and run: drone.py watch 120
A full pack again: the page's FIT A FULL BATTERY with the drone on the ground, or start steer.py again without BATTERY_START."""
NEEDS = {"goto": 3, "square": 2, "set": 2, "get": 1, "break": 1, "fix": 1,       # how many values each command needs
         "forward": 1, "back": 1, "left": 1, "right": 1, "up": 1, "down": 1, "turn": 1}

HERE_MAP = geo.centre_of("aberdeen")     # latitude and longitude to metres from the world's centre
BIN = Path(__file__).parent / "PX4-Autopilot/build/px4_sitl_default/bin"


def px4(tool, *args):
    """Runs one of PX4's own console commands and returns what it printed."""
    try:
        out = subprocess.run([str(BIN / f"px4-{tool}"), *map(str, args)], capture_output=True, text=True, timeout=15)
        return (out.stdout + out.stderr).strip()
    except subprocess.TimeoutExpired:
        return "(the autopilot did not answer in 15 seconds: is the simulator running?)"


def from_autopilot(link, m):
    """True for a message from the autopilot itself. Others share the link: steer.py's ground-station heartbeat, the
    battery steer.py speaks as, the camera. Their heartbeats would make the drone look parked (mode 0, motors off)."""
    if m.get_type() == "HEARTBEAT":
        return (m.type != mavutil.mavlink.MAV_TYPE_GCS and m.autopilot != mavutil.mavlink.MAV_AUTOPILOT_INVALID
                and (m.get_srcSystem(), m.get_srcComponent()) == (link.target_system, link.target_component))
    return m.get_srcSystem() == link.target_system


def connect():
    link = mavutil.mavlink_connection("udpin:127.0.0.1:14540")
    end = time.time() + 15
    while time.time() < end:                          # the first heartbeat may be another program's: wait for the autopilot's
        m = link.recv_match(type="HEARTBEAT", blocking=True, timeout=1)
        if m is not None and m.type != mavutil.mavlink.MAV_TYPE_GCS and m.autopilot != mavutil.mavlink.MAV_AUTOPILOT_INVALID:
            link.target_system, link.target_component = m.get_srcSystem(), m.get_srcComponent()
            return link
    sys.exit("No drone heard. Start the simulator first: ./run_gazebo_world.sh aberdeen")


def latest(link, kind, timeout=5):
    """The next report of this kind from the autopilot, or None after timeout seconds."""
    end = time.time() + timeout
    while time.time() < end:
        m = link.recv_match(type=kind, blocking=True, timeout=max(0.01, end - time.time()))
        if m is not None and from_autopilot(link, m):
            return m
    return None


def read(link, seconds=2.5):
    """Collects the latest of each kind of report the autopilot sends."""
    seen, end = {}, time.time() + seconds
    while time.time() < end:
        m = link.recv_match(blocking=True, timeout=0.5)
        if m is not None and from_autopilot(link, m):
            seen[m.get_type()] = m
    return seen


def describe(link):
    s = read(link)
    parts = []
    if "HEARTBEAT" in s:
        armed = s["HEARTBEAT"].base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED
        parts.append(f"mode {mavutil.mode_string_v10(s['HEARTBEAT'])}, motors {'running' if armed else 'off'}")
    if "GLOBAL_POSITION_INT" in s:
        p = s["GLOBAL_POSITION_INT"]
        parts.append(f"east {HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[0]:.1f}, north {HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7)[1]:.1f}, height {p.relative_alt / 1000:.1f} m")
    else:
        parts.append("NO POSITION")
    if "GPS_RAW_INT" in s:
        parts.append(f"GPS {s['GPS_RAW_INT'].satellites_visible} satellites")
    if "SYS_STATUS" in s and s["SYS_STATUS"].battery_remaining >= 0:
        parts.append(f"battery {s['SYS_STATUS'].battery_remaining} %")
    if "ATTITUDE" in s:
        parts.append(f"tilt {math.degrees(math.hypot(s['ATTITUDE'].roll, s['ATTITUDE'].pitch)):.0f} deg")
    return "; ".join(parts)


def place(link):
    p = latest(link, "GLOBAL_POSITION_INT")
    if p is None:
        sys.exit("The drone is not reporting a position, so it cannot be sent anywhere.")
    return *HERE_MAP.metres(p.lat / 1e7, p.lon / 1e7), p.relative_alt / 1000.0, p.alt / 1000.0


def facing(link):
    """The way the drone faces, in radians (0 = north, clockwise)."""
    m = latest(link, "ATTITUDE")
    if m is None:
        sys.exit("The drone is not answering. Is the simulator running?")
    return m.yaw


def goto(link, east, north, height, limit=180, heading=float("nan"), near=2.0):
    e, n, rel, amsl = place(link)
    link.mav.command_int_send(link.target_system, link.target_component, mavutil.mavlink.MAV_FRAME_GLOBAL,
                              mavutil.mavlink.MAV_CMD_DO_REPOSITION, 0, 0, -1, 1, 0, heading,
                              *(int(v * 1e7) for v in HERE_MAP.latlon(east, north)), amsl - rel + height)
    start = time.time()
    while time.time() - start < limit:
        e, n, rel, _ = place(link)
        if math.hypot(e - east, n - north) < near and abs(rel - height) < min(1.5, near):
            print(f"  arrived at east {e:.1f}, north {n:.1f}, height {rel:.1f} m after {time.time() - start:.0f} s")
            return True
    print(f"  did not arrive within {limit} s; now at east {e:.1f}, north {n:.1f}, height {rel:.1f} m")
    return False


def main():
    if len(sys.argv) < 2 or len(sys.argv) - 2 < NEEDS.get(sys.argv[1], 0):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "status":
        print(describe(connect()))
    elif cmd == "watch":
        link, end = connect(), time.time() + float(args[0] if args else 30)
        while time.time() < end:
            print(time.strftime("%H:%M:%S "), describe(link), flush=True)
    elif cmd == "takeoff":
        px4("param", "set", "NAV_DLL_ACT", 0)   # there is no ground station connected, so do not treat that as a fault
        print(px4("commander", "takeoff") or "take-off requested")
        time.sleep(10)
        print(describe(connect()))
    elif cmd == "land":
        print(px4("commander", "land") or "landing requested")
    elif cmd == "home":
        print(px4("commander", "mode", "auto:rtl") or "return requested")
    elif cmd == "goto":
        goto(connect(), *(float(a) for a in args[:3]))
    elif cmd in ("forward", "back", "left", "right", "up", "down", "turn"):
        link, amount = connect(), float(args[0])
        e, n, rel, _ = place(link)
        yaw = facing(link)      # 0 = facing north, clockwise
        if cmd == "turn":                                                        # positive = clockwise (to the right)
            target = yaw + math.radians(amount)
            link.mav.command_int_send(link.target_system, link.target_component, mavutil.mavlink.MAV_FRAME_GLOBAL,
                                      mavutil.mavlink.MAV_CMD_DO_REPOSITION, 0, 0, -1, 1, 0, target,
                                      *(int(v * 1e7) for v in HERE_MAP.latlon(e, n)), float("nan"))
            end = time.time() + 30
            while time.time() < end:
                yaw = facing(link)
                if abs(math.remainder(yaw - target, 2 * math.pi)) < math.radians(3):
                    break
            print(f"  now facing {math.degrees(yaw) % 360:.0f} degrees (0 = north, 90 = east)")
        elif cmd in ("up", "down"):
            goto(link, e, n, rel + (amount if cmd == "up" else -amount), heading=yaw, near=0.5)
        else:
            way = yaw + {"forward": 0, "right": math.pi / 2, "back": math.pi, "left": -math.pi / 2}[cmd]
            goto(link, e + amount * math.sin(way), n + amount * math.cos(way), rel, heading=yaw, near=0.5)
    elif cmd == "square":
        link = connect()
        size, height = float(args[0]), float(args[1])
        e, n, _, _ = place(link)
        for de, dn in ((0, 0), (size, 0), (size, size), (0, size), (0, 0)):
            print(f"corner {de:+.0f} east, {dn:+.0f} north")
            goto(link, e + de, n + dn, height)
    elif cmd in ("break", "fix") and args[:1] == ["gps"]:
        # 0 tells the position estimator to ignore GPS, 7 is the normal setting (use position, height and speed)
        px4("param", "set", "EKF2_GPS_CTRL", 0 if cmd == "break" else 7)
        print("GPS is now ignored by the autopilot" if cmd == "break" else "GPS is in use again")
    elif cmd == "battery":
        print(BATTERY)
    elif cmd == "set":
        print(px4("param", "set", args[0], args[1]).splitlines()[-1])
    elif cmd == "get":
        print(px4("param", "show", "-q", args[0]).splitlines()[-1])
    else:
        print(__doc__, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
