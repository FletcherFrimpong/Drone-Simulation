"""Flies the Aberdeen beach tour as an autopilot mission: take off, along the beach, over the well-known places, and home.

    .venv/bin/python fly_tour.py            upload the tour and fly it (the drone must be on the ground, motors off)
    .venv/bin/python fly_tour.py --upload   only upload it

The route is a PX4 mission (MAVLink mission protocol), so the autopilot flies it smoothly and the same every time.
It talks on PX4's second link (UDP 14540), leaving steer.py's link alone. Every point stays inside the Gazebo ground
(within 600 m of the world's centre; the built part of the world ends at 700 m).
"""
import math
import subprocess
import sys
import time
from pathlib import Path

from pymavlink import mavutil

import geo

BIN = Path(__file__).parent / "PX4-Autopilot/build/px4_sitl_default/bin"
HEIGHT = 45            # metres above the take-off spot: over the roofs, low enough to know the places
SPEED = 9              # metres a second along the route
LONGEST = 20 * 60      # seconds: the tour takes about 7 minutes, so one not over by then has gone wrong
ROUTE = [              # (east, north, what is there, seconds to hover, heading to face while hovering)
    (-100, -6, "Beach Ballroom", 0, None),
    (40, -60, "the beach", 0, None),
    (40, -350, "along the beach, south", 0, None),
    (-83, -467, "Codona's", 0, None),
    (-260, -120, "Transition Extreme", 0, None),
    (-355, 209, "Broad Hill", 0, None),
    (-590, 380, "Pittodrie Stadium", 5, 270),
    (-182, 115, "Linx Ice Arena", 0, None),
    (20, 420, "the beach, north end", 0, None),
    (40, 150, "along the beach, south", 0, None),
]


def items(place, start):
    """The mission as (command, params 1-4, lat, lon, alt)."""
    out = [(mavutil.mavlink.MAV_CMD_NAV_TAKEOFF, (0, 0, 0, math.nan), *start, HEIGHT)]
    for east, north, _, hover, face in ROUTE:
        assert max(abs(east), abs(north)) <= 600, f"{east},{north} is too near the edge of the ground"
        out.append((mavutil.mavlink.MAV_CMD_NAV_WAYPOINT, (hover, 8, 0, math.nan if face is None else face),
                    *place.latlon(east, north), HEIGHT))
    out.append((mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH, (0, 0, 0, 0), 0, 0, 0))
    return out


def upload(link, mission):
    link.mav.mission_count_send(1, 1, len(mission), mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
    deadline = time.time() + 15
    while time.time() < deadline:
        m = link.recv_match(type=["MISSION_REQUEST_INT", "MISSION_REQUEST", "MISSION_ACK"], blocking=True, timeout=2)
        if m is None:
            continue
        if m.get_type() == "MISSION_ACK":
            return m.type == mavutil.mavlink.MAV_MISSION_ACCEPTED
        cmd, (p1, p2, p3, p4), lat, lon, alt = mission[m.seq]
        # a step with no place of its own (return home) goes in the mission frame: a map position of 0,0 is refused
        frame = mavutil.mavlink.MAV_FRAME_MISSION if lat == 0 else mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
        link.mav.mission_item_int_send(1, 1, m.seq, frame, cmd, 0, 1,
                                       p1, p2, p3, p4, int(lat * 1e7), int(lon * 1e7), alt,
                                       mission_type=mavutil.mavlink.MAV_MISSION_TYPE_MISSION)
    return False


def main():
    if geo.current_place() != "aberdeen":           # the route is Aberdeen beach's: elsewhere it would fly blind
        sys.exit(f"the tour flies Aberdeen beach, but the simulator is at {geo.current_place()}: choose Aberdeen in the cockpit (P)")
    place = geo.centre_of("aberdeen")
    link = mavutil.mavlink_connection("udpin:0.0.0.0:14540", source_system=254)
    if not link.wait_heartbeat(timeout=10):
        sys.exit("no heartbeat from the autopilot on UDP 14540: is the simulator running?")
    pos = link.recv_match(type="GLOBAL_POSITION_INT", blocking=True, timeout=5)     # take off where the drone stands
    if pos is None:
        sys.exit("the autopilot sent no position in 5 seconds (no GPS yet?): nothing was uploaded; try again in a minute")
    mission = items(place, (pos.lat / 1e7, pos.lon / 1e7))
    if not upload(link, mission):
        sys.exit("the autopilot did not accept the tour")
    print(f"tour uploaded: {len(ROUTE)} places, {HEIGHT} m up, {SPEED} m/s", flush=True)
    if "--upload" in sys.argv:
        return
    # the speed along the route is the autopilot's cruise setting (a speed item in the mission was refused)
    subprocess.run([str(BIN / "px4-param"), "set", "MPC_XY_CRUISE", str(SPEED)], capture_output=True, timeout=15)
    # mission mode, then arm: on the ground with a take-off item first, the autopilot takes off and flies the route
    for args in (("mode", "auto:mission"), ("arm",)):
        out = subprocess.run([str(BIN / "px4-commander"), *args], capture_output=True, text=True, timeout=15)
        print(f"commander {' '.join(args)}:", (out.stdout + out.stderr).strip().splitlines()[-1:] or "ok", flush=True)
        time.sleep(1)
    reached, end = -1, time.time() + LONGEST
    while time.time() < end:
        m = link.recv_match(type=["MISSION_ITEM_REACHED", "HEARTBEAT"], blocking=True, timeout=5)
        if m and m.get_type() == "MISSION_ITEM_REACHED" and m.seq != reached:
            reached = m.seq
            name = ROUTE[m.seq - 1][2] if 1 <= m.seq <= len(ROUTE) else ("take-off" if m.seq == 0 else "home")
            print(f"  reached {m.seq}: {name}", flush=True)
        if m and m.get_type() == "HEARTBEAT" and m.autopilot == mavutil.mavlink.MAV_AUTOPILOT_PX4 and reached >= 1 \
                and not m.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED:
            print("landed: tour over", flush=True)
            return
    sys.exit(f"the tour was not over after {LONGEST // 60} minutes (last reached: step {reached}); "
             "the drone may still be flying: check with  .venv/bin/python drone.py status")


if __name__ == "__main__":
    main()
