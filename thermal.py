"""Finds warm bodies in the drone's thermal camera pictures (the x500_thermal model), for woodland searches: look
thermal-first, then check each warm spot with the colour camera.

    .camvenv/bin/python thermal.py              every drone in fleet.py (or just the one drone if there is no fleet.py)
    DRONE=1 .camvenv/bin/python thermal.py      one drone only
    python thermal.py model N                   writes sim_models/x500_thermal_N: drone 0's thermal model, own topics
    python thermal.py people                    writes sim_models/people_warm: the people at body temperature
                                                (people_spawn.py --warm, or THERMAL=1, makes and uses them itself)

Serves http://127.0.0.1:8095/detections (this Mac only) in detector.py's shape, so finds.py can read it the same way:
    {"frames": [{"t", "drone", "pose", "pose_age_s", "width": 320, "height": 240,
                 "boxes": [{"x0", "y0", "x1", "y1", "score", "label": "warm", "temp_k"}], "find": "thermal_finds/<ms>.png"
                 or null}, ...], "running": bool, "model": str}
Box corners are thermal-camera pixels. The thermal camera is as wide (1.2 rad) and tilted as far (45 degrees) as the
colour one, so finds.py's ray() turns a box into a spot on the ground with the frame's own width and height.

The pictures: Gazebo's thermal camera (gz-sensors ThermalCameraSensor) publishes gz.msgs.Image with pixel format
L_INT16, each pixel the temperature in kelvin divided by 0.01 (its default "linear resolution"), little-endian as the
Mac writes it; or, with <format>L8</format>, L_INT8 pixels of kelvin / 3 (it forces a 3 K resolution for 8 bits, and
any sensor plugin <resolution> overrides both). Things without a temperature of their own show the world's air
temperature (<atmosphere>, 288.15 K unless the world says otherwise), shaded by about a kelvin across the picture.

Finding warm spots needs only numpy: the picture's middle temperature (the median) is the background; pixels at least
MIN_CONTRAST warmer, but not hotter than a body can be, are joined into blobs (8-neighbour connected components); a blob
of a few pixels up to a quarter of the picture is a warm spot. Its score grows with how much warmer than the background
its warmest pixel is: 5 K over scores 0.25, 20 K over (a person on cool ground) scores 1. Gazebo's messages and numpy
both work in .camvenv, so this is one program (detector.py needs two because onnxruntime clashes with Gazebo's protobuf).
"""
import json
import os
import struct
import sys
import threading
import time
import urllib.request
import zlib
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PORT = 8095
FINDS = HERE / "thermal_finds"
KEEP_FINDS = 500           # thermal_finds/ holds the newest 500 pictures with warm spots
KEEP_FRAMES = 20           # /detections shows the last 20 pictures looked at
RATE = 4.0                 # pictures looked at each second, per drone (the camera makes 5)
L_INT8, L_INT16 = 1, 2     # gz.msgs.PixelFormatType
RESOLUTION = {L_INT16: 0.01, L_INT8: 3.0}    # kelvin per count: gz-sensors' defaults for 16 and 8 bits
MIN_CONTRAST = 5.0         # kelvin above the background before a pixel counts as warm
FULL_CONTRAST = 20.0       # kelvin above the background that scores 1.0
HOTTEST_BODY = 320.0       # kelvin: hotter than this is an engine, a fire or a sunlit roof, not a person
MIN_PIXELS = 3             # a smaller blob is noise (a person at 300 m is still about 3 pixels at 320 wide)
MOST_OF_PICTURE = 0.25     # a blob covering more than this share of the picture is warm ground, not a body
BODY_K = 306.0             # the temperature people_spawn.py's warm people are given (clothed skin, roughly)
POSE_KEYS = ("lat", "lon", "height", "amsl", "heading", "pitch", "roll")
PEOPLE = HERE / "sim_models" / "people"
WARM_PEOPLE = HERE / "sim_models" / "people_warm"


def topic_for(n):
    """Drone n's thermal camera topic: /drone_thermal for drone 0, /drone_thermal_<n> after (as fleet.py's cameras)."""
    return "/drone_thermal" if n == 0 else f"/drone_thermal_{n}"


def drones():
    """The drones to watch: [{n, thermal_topic, cockpit_port}]. From fleet.py when it is there; DRONE=n picks one."""
    try:
        import fleet
    except ImportError:
        n = int(os.environ.get("DRONE", "0"))
        return [{"n": n, "thermal_topic": topic_for(n), "cockpit_port": 8091 if n == 0 else 8100 + n}]
    chosen = [fleet.drone()] if "DRONE" in os.environ else [d for d in fleet.DRONES if d["n"] < fleet.count()]
    return [{"n": d["n"], "thermal_topic": topic_for(d["n"]), "cockpit_port": d["cockpit_port"]} for d in chosen]


# ---- the picture as temperatures ----

def kelvin(data, width, height, pixel_format, resolution=None):
    """A thermal message's bytes as an HxW float32 array of kelvin, or None when it is not a thermal picture."""
    size = {L_INT16: 2, L_INT8: 1}.get(pixel_format)
    if size is None or width <= 0 or height <= 0 or len(data) != width * height * size:
        return None
    counts = np.frombuffer(data, "<u2" if size == 2 else np.uint8).reshape(height, width)
    return counts.astype(np.float32) * (resolution or RESOLUTION[pixel_format])


# ---- warm spots ----

def blobs(mask):
    """8-neighbour connected components of a boolean HxW mask: a list of (ys, xs) index arrays, one per blob. Only the
    marked pixels are visited, so a mostly cold picture costs almost nothing."""
    h, w = mask.shape
    left = set(zip(*map(list, np.nonzero(mask))))
    out = []
    while left:
        start = left.pop()
        stack, ys, xs = [start], [], []
        while stack:
            y, x = stack.pop()
            ys.append(y)
            xs.append(x)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    p = (y + dy, x + dx)
                    if p in left:
                        left.remove(p)
                        stack.append(p)
        out.append((np.array(ys), np.array(xs)))
    return out


def hot_spots(k, min_contrast=MIN_CONTRAST, full=FULL_CONTRAST, hottest=HOTTEST_BODY, min_pixels=MIN_PIXELS,
              most=MOST_OF_PICTURE):
    """Warm spots in an HxW kelvin array: [(x0, y0, x1, y1, score, warmest kelvin)], best first, in pixels (x1, y1 one
    past the last pixel, as detector.py's boxes)."""
    finite = np.isfinite(k)
    if not finite.any():
        return []
    background = float(np.median(k[finite]))
    warm = finite & (k >= background + min_contrast) & (k <= hottest)
    found = []
    for ys, xs in blobs(warm):
        if not min_pixels <= len(ys) <= most * k.size:
            continue
        peak = float(k[ys, xs].max())
        score = min(1.0, (peak - background) / full)
        found.append((float(xs.min()), float(ys.min()), float(xs.max() + 1), float(ys.max() + 1), score, peak))
    return sorted(found, key=lambda b: -b[4])


# ---- a picture of what was found (no PIL in .camvenv: a greyscale PNG written by hand) ----

def picture(k, boxes):
    """The kelvin array as 8-bit grey (coolest black, warmest white) with each box outlined in white."""
    lo, hi = float(np.nanmin(k)), float(np.nanmax(k))
    grey = ((np.nan_to_num(k, nan=lo) - lo) / max(hi - lo, 1e-6) * 200).astype(np.uint8)   # 200: boxes stand out at 255
    h, w = grey.shape
    for x0, y0, x1, y1, *_ in boxes:
        a, b = int(max(0, x0 - 1)), int(min(w - 1, x1))
        c, d = int(max(0, y0 - 1)), int(min(h - 1, y1))
        grey[c, a:b + 1] = grey[d, a:b + 1] = 255
        grey[c:d + 1, a] = grey[c:d + 1, b] = 255
    return grey


def png(grey):
    """An HxW uint8 array as the bytes of a greyscale PNG."""
    h, w = grey.shape

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    rows = b"".join(b"\0" + grey[y].tobytes() for y in range(h))          # filter 0 (none) before each row
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


# ---- where the drone was ----

class Poses:
    """steer.py's telemetry, read ten times a second in the background, the last 5 s kept to match pictures against
    (the same as detector.py's, kept here so this program needs nothing from the detector's)."""

    def __init__(self, port, keep=50):
        self.url = f"http://127.0.0.1:{port}/status"
        self.readings = deque(maxlen=keep)
        self.lock = threading.Lock()

    def add(self, at, tel):
        if tel and all(isinstance(tel.get(k), (int, float)) for k in POSE_KEYS):
            with self.lock:
                self.readings.append((at, {k: tel[k] for k in POSE_KEYS}))

    def nearest(self, t):
        with self.lock:
            if not self.readings:
                return None, None
            at, pose = min(self.readings, key=lambda r: abs(r[0] - t))
        return pose, round(abs(at - t), 3)

    def poll(self):
        while True:
            tick = time.monotonic()
            try:
                with urllib.request.urlopen(self.url, timeout=0.5) as r:
                    self.add(time.time(), json.load(r).get("tel"))
            except (OSError, ValueError):
                pass
            time.sleep(max(0.0, tick + 0.1 - time.monotonic()))


# ---- what was seen ----

class Detections:
    """The last 20 thermal pictures looked at, and thermal_finds/ with the pictures that had warm spots."""
    model_name = f"thermal hot spots (>= {MIN_CONTRAST:g} K over the background, <= {HOTTEST_BODY:g} K)"

    def __init__(self, finds=FINDS, keep_frames=KEEP_FRAMES, keep_finds=KEEP_FINDS):
        self.frames = deque(maxlen=keep_frames)
        self.finds, self.keep_finds = Path(finds), keep_finds
        self.lock = threading.Lock()
        self.last_picture = 0.0

    def add(self, drone, t, k, boxes, pose, pose_age):
        frame = {"t": round(t, 3), "drone": drone, "pose": pose, "pose_age_s": pose_age,
                 "width": int(k.shape[1]), "height": int(k.shape[0]),
                 "boxes": [{"x0": round(b[0], 1), "y0": round(b[1], 1), "x1": round(b[2], 1), "y1": round(b[3], 1),
                            "score": round(b[4], 3), "label": "warm", "temp_k": round(b[5], 1)} for b in boxes],
                 "find": None}
        if boxes:
            frame["find"] = f"{self.finds.name}/{self.save(t, k, boxes).name}"
        with self.lock:
            self.frames.append(frame)
            self.last_picture = time.time()
        return frame

    def save(self, t, k, boxes):
        """thermal_finds/<unix_ms>.png with the boxes drawn on; the oldest beyond 500 are deleted."""
        self.finds.mkdir(exist_ok=True)
        path = self.finds / f"{int(t * 1000)}.png"
        path.write_bytes(png(picture(k, boxes)))
        for old in sorted(self.finds.glob("*.png"))[:-self.keep_finds]:
            old.unlink(missing_ok=True)
        return path

    def snapshot(self, now=None):
        with self.lock:
            running = (now or time.time()) - self.last_picture < 3.0
            return {"frames": list(self.frames), "running": running, "model": self.model_name}


def serve(detections, port=PORT):
    """GET http://127.0.0.1:8095/detections. This Mac only, and only asked for by name (Host checked), as detector.py."""
    hosts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.headers.get("Host") not in hosts:      # a website that points its own name at this computer gets nothing
                return self.send_error(403)
            if self.path != "/detections":
                return self.send_error(404)
            body = json.dumps(detections.snapshot()).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "http://localhost:8091")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    hosts += [f"127.0.0.1:{server.server_address[1]}", f"localhost:{server.server_address[1]}"]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---- the thermal camera (Gazebo; only in .camvenv) ----

class Camera:
    """One drone's thermal topic. next() -> (unix time it arrived, HxW kelvin array) for a picture newer than the last
    one handed out, else None."""

    def __init__(self, node, topic):
        from gz.msgs10.image_pb2 import Image
        self.latest, self.at, self.sent = None, 0.0, 0.0
        self.lock = threading.Lock()
        if not node.subscribe(Image, topic, self.on_image):
            sys.exit(f"could not listen to Gazebo's {topic}")

    def on_image(self, msg):
        with self.lock:
            self.latest, self.at = msg, time.time()

    def next(self):
        with self.lock:
            msg, at = self.latest, self.at
        if msg is None or at <= self.sent:
            return None
        self.sent = at
        k = kelvin(msg.data, msg.width, msg.height, msg.pixel_format_type)
        return None if k is None else (at, k)


def look(watch, detections):
    """Forever: for each drone in turn, take its newest thermal picture, find warm spots, note where the drone was."""
    said = None
    while True:
        tick = time.monotonic()
        seen = 0
        for drone, camera, poses in watch:
            got = camera.next()
            if got is None:
                continue
            t, k = got
            pose, age = poses.nearest(t)
            detections.add(drone, t, k, hot_spots(k), pose, age)
            seen += 1
        note = "thermal: looking" if seen else "thermal: no pictures from Gazebo (is the x500_thermal drone flying?)"
        if note != said:
            print("  " + note, flush=True)
            said = note
        time.sleep(max(0.0, tick + 1.0 / RATE - time.monotonic()))


def main():
    os.environ.setdefault("GZ_IP", "127.0.0.1")
    from gz.transport13 import Node
    node = Node()
    detections, watch, fleet = Detections(), [], drones()
    for d in fleet:
        poses = Poses(d["cockpit_port"])
        threading.Thread(target=poses.poll, daemon=True, name=f"poses-{d['n']}").start()
        watch.append((d["n"], Camera(node, d["thermal_topic"]), poses))
    serve(detections)
    print(f"thermal: warm spots in {', '.join(d['thermal_topic'] for d in fleet)} -> http://127.0.0.1:{PORT}/detections",
          flush=True)
    look(watch, detections)


# ---- the models: drone n's thermal X500, and people with a body temperature ----

def model_files(n, template=HERE / "sim_models" / "x500_thermal"):
    """Drone n's thermal model, made from drone 0's: only its name and its two camera topics differ (fleet.py does the
    same for x500_feed). {file name: text}."""
    name = f"x500_thermal_{n}"
    swaps = {"model.sdf": ((" name='x500_thermal'>", f" name='{name}'>"),
                           ("<topic>drone_camera</topic>", f"<topic>drone_camera_{n}</topic>"),
                           ("<topic>drone_thermal</topic>", f"<topic>{topic_for(n).lstrip('/')}</topic>")),
             "model.config": (("<name>x500_thermal</name>", f"<name>{name}</name>"),)}
    out = {}
    for file, pairs in swaps.items():
        text = (Path(template) / file).read_text()
        for old, new in pairs:
            if text.count(old) != 1:              # the template changed shape: never two drones on one topic
                raise ValueError(f"{template}/{file}: expected one {old!r}")
            text = text.replace(old, new)
        out[file] = text
    return out


def write_model(n, folder=HERE / "sim_models"):
    if not 1 <= n <= 3:
        raise ValueError("drones 1 to 3 (drone 0's model is sim_models/x500_thermal itself)")
    target = Path(folder) / f"x500_thermal_{n}"
    target.mkdir(exist_ok=True)
    for file, text in model_files(n, Path(folder) / "x500_thermal").items():
        (target / file).write_text(text)
    return target


THERMAL_PLUGIN = ('<plugin filename="gz-sim-thermal-system" name="gz::sim::systems::Thermal">'
                  '<temperature>{k:g}</temperature></plugin>')


def warm_model(text, source, body_k=BODY_K):
    """A person's model.sdf with a body temperature: Gazebo's Thermal system goes inside each <visual> (it gives a
    temperature only to the entity it sits on), and the mesh paths point back at the original folder (its textures
    are found beside its meshes, so nothing is copied)."""
    if text.count("</visual>") < 1 or "<uri>meshes/" not in text:
        raise ValueError(f"{source}: expected a <visual> with a mesh in meshes/")
    text = text.replace("<uri>meshes/", f"<uri>{Path(source).resolve()}/meshes/")
    return text.replace("</visual>", THERMAL_PLUGIN.format(k=body_k) + "</visual>")


def warm_people(source=PEOPLE, target=WARM_PEOPLE, body_k=BODY_K):
    """Writes sim_models/people_warm/<kind>/model.sdf for every person model, the committed models left as they are.
    Returns the folder, for people_spawn.py's includes."""
    for model in sorted(Path(source).glob("*/model.sdf")):
        out = Path(target) / model.parent.name
        out.mkdir(parents=True, exist_ok=True)
        (out / "model.sdf").write_text(warm_model(model.read_text(), model.parent, body_k))
        config = model.parent / "model.config"
        if config.exists():
            (out / "model.config").write_text(config.read_text())
    return Path(target)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "model":
            print(write_model(int(sys.argv[2])))
        elif sys.argv[1:] == ["people"]:
            print(warm_people())
        elif sys.argv[1:]:
            sys.exit(__doc__)
        else:
            main()
    except KeyboardInterrupt:
        pass
