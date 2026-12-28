"""The simulated drones: one dict per drone, with every number that must differ between them.

Drone 0 is the one there always was, and its values are exactly what they were before there could be more:
TAK uid "aberdeen-sim-x500" (phones keep their one icon), autopilot ports 18570 and 14540, cockpit 8091, camera
/drone_camera. Drone n (1, 2, 3) is PX4 instance n in the same Gazebo world: PX4 itself moves its MAVLink ports up by
n and makes its system id n + 1 (PX4's rcS and px4-rc.mavlink), so these numbers follow PX4, they are not chosen here.

    DRONES            the drones flying this session (env DRONES, default 1; start_all.sh with DRONES=2 flies two)
    drone(n=None)     one drone's dict; n None = this program's own drone, env DRONE (default 0)
    count()           how many drones fly: 1 to 4

Also used by start_all.sh and start_drone.sh (stdlib only, so any Python runs it):
    python fleet.py count                           how many drones fly
    python fleet.py get N cockpit_port              one of drone N's numbers
    python fleet.py pose N "x,y,z,roll,pitch,yaw"   drone 0's Gazebo start pose -> drone N's
    python fleet.py model N                         writes sim_models/x500_feed_N: drone 0's camera model, own topic
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).parent
MAX = 4                        # one Mac runs four PX4s and a Gazebo world at a push; more would not keep real time
# metres (east, north) from drone 0's take-off spot. The start spot is chosen level for 5 m around and well clear of
# buildings and trees (switch_place's find_start), so 5 m keeps every drone on that level ground, far enough apart
# that a take-off wobble cannot touch the next one
SPAWN = ((0, 0), (5, 0), (-5, 0), (0, 5))
LIFT = 0.6                     # drones 1+ start this much higher: the ground 5 m away may be a little higher than at drone 0


def drone(n=None):
    """Drone n's numbers. n None means this program's own drone: the DRONE setting, 0 when not set."""
    if n is None:
        n = int(os.environ.get("DRONE", "0"))
    if not 0 <= n < MAX:
        raise ValueError(f"drone {n}: there are drones 0 to {MAX - 1}")
    first = n == 0
    return {
        "n": n,
        "name": "X500" if first else f"X500-{n + 1}",
        "uid": "aberdeen-sim-x500" if first else f"aberdeen-sim-x500-{n + 1}",
        "callsign": "X500 (sim)" if first else f"X500-{n + 1} (sim)",
        "px4_instance": n,
        "sysid": n + 1,                                   # the autopilot's MAVLink system id (PX4 sets MAV_SYS_ID = instance + 1)
        "gcs_port": 18570 + n,                            # steer.py's udpout port
        "offboard_port": 14540 + n,
        "cockpit_port": 8091 if first else 8100 + n,
        "camera_topic": "/drone_camera" if first else f"/drone_camera_{n}",
        "model": "x500_feed" if first else f"x500_feed_{n}",    # the Gazebo model, in sim_models/; PX4 names it <model>_<n> in the world
        "log": "gz_world.log" if first else f"gz_drone{n}.log",  # the autopilot's log, in this folder
        "spawn_offset_m": SPAWN[n],
    }


COUNT_FILE = Path(__file__).parent / "fleet_count.txt"   # launcher.py: drones added while the session runs
READ_COUNT_FILE = False        # tests that check the file itself set this


def count():
    """How many drones fly this session: the DRONES setting, or more if drones were launched since (launcher.py writes
    fleet_count.txt), kept to 1 to MAX (a mistyped value means one)."""
    try:
        wanted = int(os.environ.get("DRONES", "1"))
    except ValueError:
        wanted = 1
    if READ_COUNT_FILE or ("unittest" not in sys.modules and os.environ.get("FLEET_COUNT_FILE") != "off"):   # not in tests
        try:
            wanted = max(wanted, int(COUNT_FILE.read_text().strip()))
        except (OSError, ValueError):
            pass
    return max(1, min(MAX, wanted))


def set_count(n):
    """launcher.py: n drones fly from now on (stop_all.sh removes the file, so a fresh start goes by DRONES again)."""
    COUNT_FILE.write_text(f"{max(1, min(MAX, int(n)))}\n")


DRONES = [drone(n) for n in range(count())]


def spawn_pose(base, n):
    """Drone n's Gazebo start pose "x,y,z,roll,pitch,yaw" from drone 0's (Gazebo's x is east, y north)."""
    parts = [float(v) for v in base.split(",")] + [0.0] * 6
    x, y, z, roll, pitch, yaw = parts[:6]
    east, north = drone(n)["spawn_offset_m"]
    lift = LIFT if n else 0.0
    return ",".join(f"{v:g}" for v in (x + east, y + north, z + lift, roll, pitch, yaw))


def model_files(n, template=HERE / "sim_models/x500_feed"):
    """Drone n's camera model, made from drone 0's: the same X500 and camera, only its name and camera topic differ,
    so two cameras never publish on one topic. {file name: text}."""
    d = drone(n)
    swaps = {"model.sdf": ((" name='x500_feed'>", f" name='{d['model']}'>"),
                           ("<topic>drone_camera</topic>", f"<topic>{d['camera_topic'].lstrip('/')}</topic>")),
             "model.config": (("<name>x500_feed</name>", f"<name>{d['model']}</name>"),)}
    out = {}
    for name, pairs in swaps.items():
        text = (Path(template) / name).read_text()
        for old, new in pairs:
            if text.count(old) != 1:              # the template changed shape: better to stop than to fly two drones on one camera topic
                raise ValueError(f"{template}/{name}: expected one {old!r}")
            text = text.replace(old, new)
        out[name] = text
    return out


def write_model(n, folder=HERE / "sim_models"):
    """Writes drone n's model folder (start_drone.sh does this at every start, so it always matches drone 0's)."""
    target = Path(folder) / drone(n)["model"]
    target.mkdir(exist_ok=True)
    for name, text in model_files(n, Path(folder) / "x500_feed").items():
        (target / name).write_text(text)
    return target


if __name__ == "__main__":
    if sys.argv[1:] == ["count"]:
        print(count())
    elif len(sys.argv) == 4 and sys.argv[1] == "get":
        print(drone(int(sys.argv[2]))[sys.argv[3]])
    elif len(sys.argv) == 4 and sys.argv[1] == "pose":
        print(spawn_pose(sys.argv[3], int(sys.argv[2])))
    elif len(sys.argv) == 3 and sys.argv[1] == "model" and int(sys.argv[2]) > 0:
        print(write_model(int(sys.argv[2])))
    else:
        sys.exit(__doc__)
