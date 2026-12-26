"""Shows two live pictures from the simulator in a web page.

    .camvenv/bin/python camera_view.py          then open  http://localhost:8090

    /video    what the drone's own forward camera sees
    /chase    the drone seen from just behind it (a second camera this program adds and keeps there)

Uses its own small Python environment (.camvenv), which can see Gazebo's message tools.
The simulator must already be running (./run_gazebo_world.sh aberdeen).
"""
import math
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer

os.environ.setdefault("GZ_IP", "127.0.0.1")
import cv2
import numpy as np
from gz.msgs10.boolean_pb2 import Boolean
from gz.msgs10.entity_factory_pb2 import EntityFactory
from gz.msgs10.image_pb2 import Image
from gz.msgs10.pose_pb2 import Pose
from gz.msgs10.pose_v_pb2 import Pose_V
from gz.msgs10.twist_pb2 import Twist
from gz.transport13 import Node

WORLD, DRONE = "aberdeen", "x500_mono_cam_0"
TOPICS = {"video": f"/world/{WORLD}/model/{DRONE}/link/camera_link/sensor/camera/image", "chase": "/chase_cam2/image"}
BEHIND, ABOVE = 2.6, 0.9          # where the chase camera sits, in metres from the drone
LAG = 0.25                        # seconds the chase camera takes to swing round behind the drone when it turns
PULL = 5.0                        # how firmly the camera is drawn back to its place behind the drone (per second)
TILT = math.atan2(ABOVE - 0.35, BEHIND)      # the camera looks down this much, at a point just above the drone

# The chase camera is a weightless body that the simulator itself moves, at a speed this program sets: the drone's own
# speed plus a gentle pull towards its place behind the drone. It used to be placed afresh fifty times a second, which
# made the drone seem to shake in the picture whenever it moved, because each placing arrived a little early or late.
CHASE_SDF = """<sdf version='1.9'><model name='chase_cam2'><link name='link'><gravity>false</gravity>
<inertial><mass>0.1</mass><inertia><ixx>0.01</ixx><iyy>0.01</iyy><izz>0.01</izz></inertia></inertial>
<sensor name='camera' type='camera'><pose>0 0 0 0 %.4f 0</pose><topic>chase_cam2/image</topic><camera><horizontal_fov>1.2</horizontal_fov>
<image><width>960</width><height>540</height></image><clip><near>0.1</near><far>3000</far></clip></camera>
<always_on>1</always_on><update_rate>30</update_rate></sensor></link>
<plugin filename='gz-sim-velocity-control-system' name='gz::sim::systems::VelocityControl'></plugin></model></sdf>""" % TILT

latest = {name: {"jpeg": None, "at": 0.0} for name in TOPICS}
drone = {"pose": None, "at": 0.0, "sim": 0.0, "cam": None}
node = Node()


def on_image(name):
    slot = latest[name]

    def handle(msg):
        if time.time() - slot["at"] < 0.06:      # fifteen pictures a second is plenty for a web page
            return
        rgb = np.frombuffer(msg.data, dtype=np.uint8).reshape(msg.height, msg.width, 3)
        ok, jpeg = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            slot["jpeg"], slot["at"] = jpeg.tobytes(), time.time()
    return handle


def on_poses(msg):
    for p in msg.pose:
        if p.name == DRONE:
            drone["pose"], drone["at"], drone["sim"] = p, time.time(), msg.header.stamp.sec + msg.header.stamp.nsec / 1e9
        elif p.name == "chase_cam2":
            drone["cam"] = p


def heading_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


def chase():
    """Keeps the chase camera just behind the drone, facing the way the drone faces."""
    speed = node.advertise("/model/chase_cam2/cmd_vel", Twist)
    asked = time.time()                           # give an existing camera a few seconds to be heard before adding one
    before, vel, follow, seen = None, [0.0, 0.0, 0.0], None, 0.0
    while True:
        time.sleep(0.01)
        now = time.time()
        p, sim, c = drone["pose"], drone["sim"], drone["cam"]
        if p is None or now - drone["at"] > 1.0:  # no drone heard: the simulator is stopped or still starting
            before, follow, drone["cam"] = None, None, None
            continue
        if sim == seen:                           # nothing new from the simulator yet
            continue
        seen = sim
        heading = heading_of(p.orientation)
        if (c is None or now - latest["chase"]["at"] > 3.0) and now - asked > 5.0:
            # no picture is arriving, so the camera is not in the world yet (first run, or the simulator restarted)
            asked = now
            req = EntityFactory(sdf=CHASE_SDF, name="chase_cam2")
            req.pose.position.x = p.position.x - BEHIND * math.cos(heading)
            req.pose.position.y = p.position.y - BEHIND * math.sin(heading)
            req.pose.position.z = p.position.z + ABOVE
            req.pose.orientation.w, req.pose.orientation.z = math.cos(heading / 2), math.sin(heading / 2)
            node.request(f"/world/{WORLD}/create", req, EntityFactory, Boolean, 3000)
        here = (p.position.x, p.position.y, p.position.z)
        if before and 0 < sim - before[0] < 0.5:  # the drone's own speed, lightly smoothed
            for i in range(3):
                vel[i] += 0.5 * ((here[i] - before[1][i]) / (sim - before[0]) - vel[i])
            dt = sim - before[0]
        else:
            vel, dt = [0.0, 0.0, 0.0], 0.0
        before = (sim, here)
        if c is None:
            continue
        follow = heading if follow is None else follow + (1 - math.exp(-dt / LAG)) * math.remainder(heading - follow, 2 * math.pi)
        want = (here[0] - BEHIND * math.cos(follow), here[1] - BEHIND * math.sin(follow), here[2] + ABOVE)
        off = [want[0] - c.position.x, want[1] - c.position.y, want[2] - c.position.z]
        if math.hypot(*off) > 15:                 # far away (the drone was moved, or the camera is new): jump there once
            pose = Pose(name="chase_cam2")
            pose.position.x, pose.position.y, pose.position.z = want
            pose.orientation.w, pose.orientation.z = math.cos(follow / 2), math.sin(follow / 2)
            node.request(f"/world/{WORLD}/set_pose", pose, Pose, Boolean, 300)
            continue
        facing = heading_of(c.orientation)
        world = [vel[i] + PULL * off[i] for i in range(3)]
        cmd = Twist()                             # speeds are given in the camera's own frame: forward, left, up
        cmd.linear.x = world[0] * math.cos(facing) + world[1] * math.sin(facing)
        cmd.linear.y = -world[0] * math.sin(facing) + world[1] * math.cos(facing)
        cmd.linear.z = world[2]
        aim = math.atan2(here[1] - c.position.y, here[0] - c.position.x)
        cmd.angular.z = PULL * math.remainder(aim - facing, 2 * math.pi)
        speed.publish(cmd)


PAGE = b"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Drone camera</title>
<style>body{margin:0;background:#111;color:#ddd;font:14px -apple-system,sans-serif;text-align:center}
img{max-width:100%;max-height:92vh;display:block;margin:0 auto}p{margin:8px}a{color:#8ab4ff}</style></head>
<body><img id="v" src="/chase" alt="Live picture of the drone"><p><a href="#" id="s">Switch to the drone's own camera</a></p>
<script>let chase = true;
document.getElementById('s').onclick = e => { e.preventDefault(); chase = !chase;
  document.getElementById('v').src = chase ? '/chase' : '/video';
  e.target.textContent = chase ? "Switch to the drone's own camera" : 'Switch to seeing the drone'; };</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Host") not in ("localhost:8090", "127.0.0.1:8090"):   # a website pointing its own name here gets nothing
            return self.send_error(403)
        name = self.path.strip("/").split("?")[0]
        if name.endswith(".jpg") and latest.get(name[:-4], {}).get("jpeg"):
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(latest[name[:-4]]["jpeg"])
        elif name in latest:
            slot = latest[name]
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            sent = 0.0
            try:
                while True:
                    if slot["jpeg"] and slot["at"] != sent:
                        sent = slot["at"]
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + slot["jpeg"] + b"\r\n")
                    time.sleep(0.03)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)


for name, topic in TOPICS.items():
    if not node.subscribe(Image, topic, on_image(name)):
        raise SystemExit("Could not listen to the simulator's cameras. Is the simulator running?")
node.subscribe(Pose_V, f"/world/{WORLD}/dynamic_pose/info", on_poses)
threading.Thread(target=chase, daemon=True).start()
print("Drone camera at http://localhost:8090", flush=True)


class Server(ThreadingHTTPServer):
    def server_bind(self):                        # the standard version looks up this computer's network name, which can take 15 s
        TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", 8090


Server(("127.0.0.1", 8090), Handler).serve_forever()
