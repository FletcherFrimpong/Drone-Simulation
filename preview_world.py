"""Takes pictures of a built world without touching a running flight.

    .camvenv/bin/python preview_world.py aberdeen_preview out_folder ['[[x,y,z, look_x,look_y,look_z], ...]']

Starts a second, separate copy of the simulator (its own "partition", so it cannot see or disturb the one PX4 is
flying in), puts a camera at a few viewpoints and saves a picture from each. A viewpoint is where the camera stands
and the point it looks at, in metres east, north and up from the world's centre.
"""
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

if len(sys.argv) < 3:
    print(__doc__, file=sys.stderr)
    sys.exit(2)
NAME, OUT = sys.argv[1], Path(sys.argv[2])
HERE = Path(__file__).parent
GZ = HERE / "PX4-Autopilot/Tools/simulation/gz"
os.environ.update(GZ_PARTITION="preview", GZ_IP="127.0.0.1",
                  GZ_SIM_RESOURCE_PATH=f"{GZ / 'models'}:{GZ / 'worlds'}")
import cv2
import numpy as np
from gz.msgs10.boolean_pb2 import Boolean
from gz.msgs10.entity_factory_pb2 import EntityFactory
from gz.msgs10.image_pb2 import Image
from gz.msgs10.pose_pb2 import Pose
from gz.transport13 import Node

world = OUT / "world.sdf"
OUT.mkdir(parents=True, exist_ok=True)
plugins = """<plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
    <plugin filename="gz-sim-user-commands-system" name="gz::sim::systems::UserCommands"/>
    <plugin filename="gz-sim-scene-broadcaster-system" name="gz::sim::systems::SceneBroadcaster"/>
    <plugin filename="gz-sim-sensors-system" name="gz::sim::systems::Sensors"><render_engine>ogre2</render_engine></plugin>"""
text = (GZ / "worlds" / f"{NAME}.sdf").read_text()
world.write_text(text.replace("<gravity>", plugins + "\n    <gravity>", 1))
sim = subprocess.Popen(["gz", "sim", "-s", "-r", str(world)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    node, got = Node(), {}
    node.subscribe(Image, "/preview_cam/image", lambda m: got.update(m=m, n=got.get("n", 0) + 1))
    sdf = """<sdf version='1.9'><model name='preview_cam'><static>true</static><link name='link'>
    <sensor name='camera' type='camera'><topic>preview_cam/image</topic><camera><horizontal_fov>1.2</horizontal_fov>
    <image><width>1280</width><height>720</height></image><clip><near>0.1</near><far>3000</far></clip></camera>
    <always_on>1</always_on><update_rate>10</update_rate></sensor></link></model></sdf>"""
    req = EntityFactory(sdf=sdf, name="preview_cam")
    req.pose.position.z, req.pose.orientation.w = 100, 1
    for _ in range(40):                       # the world takes a while to load
        ok, rep = node.request(f"/world/{NAME}/create", req, EntityFactory, Boolean, 3000)
        if ok:
            break
        time.sleep(1)
    views = json.loads(sys.argv[3]) if len(sys.argv) > 3 else [[-205, 76, 41, 60, 20, 5]]
    for i, (x, y, z, tx, ty, tz) in enumerate(views):   # camera position, then the point it looks at
        yaw, pitch = math.atan2(ty - y, tx - x), -math.atan2(tz - z, math.hypot(tx - x, ty - y))
        p = Pose(name="preview_cam")
        p.position.x, p.position.y, p.position.z = x, y, z
        p.orientation.w, p.orientation.x = math.cos(yaw / 2) * math.cos(pitch / 2), -math.sin(yaw / 2) * math.sin(pitch / 2)
        p.orientation.y, p.orientation.z = math.cos(yaw / 2) * math.sin(pitch / 2), math.sin(yaw / 2) * math.cos(pitch / 2)
        node.request(f"/world/{NAME}/set_pose", p, Pose, Boolean, 3000)
        start = got.get("n", 0)
        end = time.time() + 60
        while got.get("n", 0) < start + 4 and time.time() < end:
            time.sleep(0.2)
        if got.get("n", 0) >= start + 4:                # only a picture taken after the camera moved: never the last viewpoint's
            m = got["m"]
            a = np.frombuffer(m.data, np.uint8).reshape(m.height, m.width, 3)
            cv2.imwrite(str(OUT / f"view{i}.jpg"), cv2.cvtColor(a, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 88])
            print("saved", OUT / f"view{i}.jpg", flush=True)
        else:
            print("no picture for view", i, flush=True)
finally:
    sim.terminate()
    subprocess.run(["pkill", "-f", str(world)])
