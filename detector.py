"""Finds people, and things a lost person may carry, in the drone camera's pictures, and says where the drone was.

    .detvenv/bin/python detector.py              every drone in fleet.py (or just the one drone if there is no fleet.py)
    DRONE=1 .detvenv/bin/python detector.py      one drone only

Serves http://127.0.0.1:8094/detections (this Mac only) with the last 20 pictures it looked at:
    {"frames": [{"t": unix time, "drone": n, "pose": {lat, lon, height, amsl, heading, pitch, roll}, "pose_age_s": s,
                 "width": 640, "height": 360, "boxes": [{"x0", "y0", "x1", "y1", "score", "label", "colour"}],
                 "find": "finds/<unix_ms>.jpg" or null}, ...], "running": bool, "model": str}
"label" is "person" or a clue: "backpack", "handbag", "suitcase" or "umbrella" (COCO classes the model already knows).
"colour" is a plain word for a person's top or for the object (red, orange, yellow, green, blue, purple, pink, brown,
black, grey, white) or null for a box too small to tell. Keeps a JPEG, boxes drawn on, of every picture with a box in
it: finds/<unix_ms>.jpg (the newest 500).

Two programs, because Gazebo's Python messages need Homebrew's protobuf and onnxruntime brings its own: in one
program the two clash. So this file, run with .camvenv/bin/python and --grab, is only a picture fetcher: it listens to
the drone's camera topic and, each time it is asked, hands the newest picture down a pipe. The detector itself runs in
.detvenv and starts one fetcher per drone. A raw 640x360 picture is 690 kB; a pipe carries it in well under a millisecond.

The model is YOLO11n (Ultralytics, AGPL-3.0), the smallest of their detectors, run with onnxruntime on one CPU core
(about 17 ms a picture on an M-series Mac with the simulator running: Gazebo keeps the GPU). The weights come from
Ultralytics' official release, https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo11n.pt
(sha256 0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1), turned into models/yolo11n.onnx once with
    cd models && ../.detvenv/bin/yolo export model=yolo11n.pt format=onnx imgsz=384,640 simplify=True
(384 not 360: the model wants sides that are multiples of 32, so the picture gets a 12-pixel band above and below.)

Small people: from 30 m up with the camera 45 degrees down a person is 10-15 pixels tall, too small for YOLO11n in the
whole picture. Above 15 m each picture is also looked at in 3x3 overlapping tiles, each blown up to the model's size
(see OnnxPeople.find). Measured on this Mac (M6, simulator running): whole picture 20 ms of CPU, tiled 3x3 about
170 ms, so tiled pictures are looked at 2 a second per drone instead of 4. On the Ultralytics sample pictures shrunk
until people were 16-22 pixels tall, the whole picture found none of 36 and 3x3 tiles found 20 (2x2: 6); at 19-29
pixels 32 (2x2: 16). DETECT_TILES, DETECT_GRID, DETECT_TILED_RATE, DETECT_TILE_ABOVE and DETECT_CLUE_CONF change it.

Where the drone was: steer.py's /status is read ten times a second and each picture is given the reading nearest in
time to when the picture arrived; "pose_age_s" says how far apart the two were.
"""
import ast
import json
import os
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PORT = 8094
MODEL = HERE / "models" / "yolo11n.onnx"
FINDS = HERE / "finds"
KEEP_FINDS = 500           # finds/ holds the newest 500 pictures with people or clues
KEEP_FRAMES = 20           # /detections shows the last 20 pictures looked at
RATE = 4.0                 # pictures looked at each second, per drone (the camera makes 15)
CONF = 0.35                # how sure the model must be before a box counts as a person
# how sure for a clue (a backpack, handbag, suitcase or umbrella): a little stricter than for a person, as a bag
# on its own is a weaker lead and false ones would crowd the map
CLUE_CONF = float(os.environ.get("DETECT_CLUE_CONF", "0.4"))
# Tiling (see OnnxPeople.find): DETECT_TILES=1 always, 0 never, auto (the default) only while the drone is more than
# TILE_ABOVE metres up, where people shrink below what the model sees in the whole picture (live: seen at 20 m,
# missed at 30 m with the camera 45 degrees down). DETECT_GRID is the tiles across x down, DETECT_TILED_RATE the
# pictures a second per drone while tiling (each tiled picture costs 1 + cols x rows passes of the model).
TILES = os.environ.get("DETECT_TILES", "auto").strip().lower()
TILE_ABOVE = float(os.environ.get("DETECT_TILE_ABOVE", "15"))
GRID = tuple(int(n) for n in os.environ.get("DETECT_GRID", "3x3").lower().split("x"))
OVERLAP = 0.2              # neighbouring tiles share a fifth of a tile, so someone on a seam is whole in one of them
TILED_RATE = float(os.environ.get("DETECT_TILED_RATE", "2"))
POSE_KEYS = ("lat", "lon", "height", "amsl", "heading", "pitch", "roll")
HEADER = struct.Struct("<dII")     # fetcher -> detector: picture time (unix s), width, height; then width*height*3 RGB bytes


def drones():
    """The drones to watch: [{n, camera_topic, cockpit_port}]. From fleet.py when it is there; DRONE=n picks one."""
    try:
        import fleet
    except ImportError:             # no fleet.py: one drone, named the way fleet.py names them
        n = int(os.environ.get("DRONE", "0"))
        return [{"n": n, "camera_topic": "/drone_camera" if n == 0 else f"/drone_camera_{n}", "cockpit_port": 8091 if n == 0 else 8100 + n}]
    if "DRONE" in os.environ:
        return [fleet.drone()]
    return [d for d in fleet.DRONES if d["n"] < fleet.count()]


# ---- the picture fetcher (runs in .camvenv) ----

def grab(topic):
    """Hand the newest picture from `topic` to whoever started us: one per line read on stdin. Waits up to a second
    for a picture newer than the last one handed over, else answers with an empty picture (0x0) so the asker knows."""
    os.environ.setdefault("GZ_IP", "127.0.0.1")
    from gz.msgs10.image_pb2 import Image
    from gz.transport13 import Node
    latest = {"msg": None, "at": 0.0}
    fresh = threading.Condition()

    def on_image(msg):
        with fresh:
            latest["msg"], latest["at"] = msg, time.time()
            fresh.notify_all()

    node = Node()
    if not node.subscribe(Image, topic, on_image):
        sys.exit(f"could not listen to Gazebo's {topic}")
    out, sent = sys.stdout.buffer, 0.0
    for _ in sys.stdin.buffer:
        with fresh:
            fresh.wait_for(lambda: latest["at"] > sent, timeout=1.0)
            msg, at = latest["msg"], latest["at"]
        if msg is None or at <= sent or len(msg.data) != msg.width * msg.height * 3:     # nothing new (or not RGB)
            out.write(HEADER.pack(0.0, 0, 0))
        else:
            out.write(HEADER.pack(at, msg.width, msg.height) + bytes(msg.data))
            sent = at
        out.flush()


class Camera:
    """One drone's picture fetcher, as a child program. next() -> (unix time, HxWx3 uint8 array) or None."""

    def __init__(self, topic, python=None):
        self.topic = topic
        self.python = python or str(HERE / ".camvenv" / "bin" / "python")
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen([self.python, str(HERE / "detector.py"), "--grab", self.topic],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def next(self):
        if self.proc is None or self.proc.poll() is not None:
            self.start()
        try:
            self.proc.stdin.write(b"\n")
            self.proc.stdin.flush()
            t, w, h = HEADER.unpack(read_exactly(self.proc.stdout, HEADER.size))
            if not w:
                return None
            return t, np.frombuffer(read_exactly(self.proc.stdout, w * h * 3), np.uint8).reshape(h, w, 3)
        except (OSError, EOFError, struct.error):          # the fetcher died (Gazebo restarting?): start a new one next time
            self.stop()
            return None

    def stop(self):
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            self.proc = None


def read_exactly(stream, size):
    data = stream.read(size)
    if data is None or len(data) != size:
        raise EOFError("the picture fetcher stopped")
    return data


# ---- where the drone was ----

class Poses:
    """steer.py's telemetry, read ten times a second in the background, the last 5 s kept to match pictures against."""

    def __init__(self, port, keep=50):
        self.url = f"http://127.0.0.1:{port}/status"
        self.readings = deque(maxlen=keep)      # (unix time read, tel dict)
        self.lock = threading.Lock()

    def add(self, at, tel):
        if tel and all(isinstance(tel.get(k), (int, float)) for k in POSE_KEYS):
            with self.lock:
                self.readings.append((at, {k: tel[k] for k in POSE_KEYS}))

    def nearest(self, t):
        """(pose, how many seconds from t it was read) for the reading closest in time to t, or (None, None)."""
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
                pass                                    # the cockpit is not running: pictures go out with no pose
            time.sleep(max(0.0, tick + 0.1 - time.monotonic()))


# ---- the model ----

class OnnxPeople:
    """YOLO11n through onnxruntime. find(rgb HxWx3 uint8, tiled) -> [(x0, y0, x1, y1, score, label)] in picture pixels,
    label one of CLASSES' words. Tiled, the picture is also looked at in overlapping pieces, each blown up to the
    model's full input, and what every pass saw is merged: see find()."""

    def __init__(self, path=MODEL, size=(384, 640), grid=None):
        import onnxruntime
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1            # one core per pass; the rest is the simulator's
        self.session = onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.size = size
        self.classes = class_indexes(self.session.get_modelmeta().custom_metadata_map.get("names"))
        self.grid = grid or GRID
        self.name = f"yolo11n (onnxruntime, cpu, 640x384, tiles {self.grid[0]}x{self.grid[1]} when tiling)"

    def boxes(self, rgb):
        """One pass of the model over `rgb`: (n, 6) array of x0, y0, x1, y1, score, class index, in rgb's pixels."""
        x, scale, pad = letterbox(rgb, self.size)
        out = self.session.run(None, {self.input: x})[0][0]         # (84, n): cx, cy, w, h, then 80 class scores
        return raw_boxes(out, scale, pad, rgb.shape[1], rgb.shape[0], self.classes)

    def find(self, rgb, tiled=False):
        """The whole picture, and when `tiled` each tile of it too (SAHI's idea: a person 12 pixels tall in the whole
        picture is about 31 in a 3x3 tile blown up to the model's size, big enough for YOLO to see). Boxes are then
        merged across the passes (merge())."""
        height, width = rgb.shape[:2]
        whole = self.boxes(rgb)
        passes = [np.column_stack([whole, np.zeros(len(whole))])]
        if tiled:
            for x0, y0, x1, y1 in tiles(width, height, *self.grid):
                found = self.boxes(np.ascontiguousarray(rgb[y0:y1, x0:x1]))
                passes.append(np.column_stack([found, cut_by(found, (x0, y0, x1, y1), width, height)]))
                passes[-1][:, [0, 2]] += x0
                passes[-1][:, [1, 3]] += y0
        return [(*map(float, b[:5]), self.classes[int(b[5])][0]) for b in merge(passes)]


def cut_by(boxes, tile, width, height, margin=2):
    """1 for each box (in the tile's own pixels) that touches an edge of the tile inside the picture: the thing in it
    runs on past the tile and the box holds only part of it (a person without their feet). 0 for the rest."""
    x0, y0, x1, y1 = tile
    cut = np.zeros(len(boxes))
    if x0 > 0:
        cut += boxes[:, 0] <= margin
    if y0 > 0:
        cut += boxes[:, 1] <= margin
    if x1 < width:
        cut += boxes[:, 2] >= x1 - x0 - margin
    if y1 < height:
        cut += boxes[:, 3] >= y1 - y0 - margin
    return (cut > 0).astype(float)


# COCO's class numbers for what a searcher wants boxed: a person, and things a lost person may carry or drop. The
# numbers are checked against the model's own list (class_indexes) when it loads.
CLASSES = {0: ("person", CONF), 24: ("backpack", CLUE_CONF), 25: ("umbrella", CLUE_CONF),
           26: ("handbag", CLUE_CONF), 28: ("suitcase", CLUE_CONF)}


def class_indexes(names):
    """CLASSES checked against the model's metadata names ("{0: 'person', 1: 'bicycle', ...}"): {index: (label,
    threshold)}, with each label at the index this model gives it. No (or unreadable) metadata: CLASSES as they are."""
    try:
        index = {name: int(i) for i, name in ast.literal_eval(names).items()}
    except (ValueError, SyntaxError, TypeError, AttributeError):
        return dict(CLASSES)
    return {index[label]: (label, conf) for label, conf in CLASSES.values() if label in index}


def tiles(width, height, cols, rows, overlap=OVERLAP):
    """A cols x rows grid of tiles over a width x height picture, neighbours sharing `overlap` of a tile:
    [(x0, y0, x1, y1)] in whole pixels, left to right then top to bottom, the last ones flush with the far edges.
    Tiles of a 640x360 picture keep its 16:9 shape, so blowing one up to the model's 640x384 wastes nothing."""
    def spans(length, n):
        if n <= 1:
            return [(0, length)]
        size = min(length, int(np.ceil(length / (n - overlap * (n - 1)))))
        step = (length - size) / (n - 1)
        return [(round(i * step), round(i * step) + size) for i in range(n)]
    return [(x0, y0, x1, y1) for y0, y1 in spans(height, rows) for x0, x1 in spans(width, cols)]


def letterbox(rgb, size):
    """The picture scaled to fit `size` (h, w), centred on grey, as the model's 1x3xHxW float input; with the scale and
    (left, top) padding to undo it."""
    from PIL import Image
    h, w = rgb.shape[:2]
    scale = min(size[0] / h, size[1] / w)
    nh, nw = round(h * scale), round(w * scale)
    if (nh, nw) != (h, w):
        rgb = np.asarray(Image.fromarray(rgb).resize((nw, nh), Image.BILINEAR))
    top, left = (size[0] - nh) // 2, (size[1] - nw) // 2
    canvas = np.full((size[0], size[1], 3), 114, np.uint8)
    canvas[top:top + nh, left:left + nw] = rgb
    return (canvas.transpose(2, 0, 1)[None].astype(np.float32) / 255.0), scale, (left, top)


def raw_boxes(out, scale, pad, width, height, classes=CLASSES, overlap=0.5):
    """The model's raw output -> (n, 6) array of x0, y0, x1, y1, score, class: only the classes wanted, each above its
    own threshold, scaled back to the picture and clipped to it, overlapping boxes of one class thinned to the best."""
    found = []
    for c, (_, conf) in classes.items():
        score = out[4 + c]
        keep = score >= conf
        if not keep.any():
            continue
        cx, cy, w, h = out[0][keep], out[1][keep], out[2][keep], out[3][keep]
        boxes = np.stack([(cx - w / 2 - pad[0]) / scale, (cy - h / 2 - pad[1]) / scale,
                          (cx + w / 2 - pad[0]) / scale, (cy + h / 2 - pad[1]) / scale], 1)
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, width)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, height)
        kept = nms(boxes, score[keep], overlap)
        found.append(np.column_stack([boxes[kept], score[keep][kept], np.full(len(kept), c)]))
    return np.concatenate(found).astype(np.float64) if found else np.zeros((0, 6))


def nms(boxes, scores, overlap):
    """Indexes of the boxes to keep, best first: each drops the weaker boxes that cover it by more than `overlap` (IoU)."""
    order, kept = list(np.argsort(-scores)), []
    while order:
        i = order.pop(0)
        kept.append(i)
        if not order:
            break
        iou, _ = overlaps(boxes[i], boxes[np.array(order, int)])
        order = [j for j, o in zip(order, iou) if o <= overlap]
    return kept


def overlaps(box, others):
    """How much `box` and each of `others` overlap: (intersection over union, intersection over the smaller one)."""
    ix = np.minimum(box[2], others[:, 2]) - np.maximum(box[0], others[:, 0])
    iy = np.minimum(box[3], others[:, 3]) - np.maximum(box[1], others[:, 1])
    shared = ix.clip(0) * iy.clip(0)
    area = (box[2] - box[0]) * (box[3] - box[1])
    areas = (others[:, 2] - others[:, 0]) * (others[:, 3] - others[:, 1])
    return shared / (area + areas - shared + 1e-9), shared / (np.minimum(area, areas) + 1e-9)


def merge(passes, iou=0.5, ios=0.6):
    """Several passes' boxes ((n, 7): x0, y0, x1, y1, score, class, cut) as one (n, 6) array of the things seen.
    Class by class, a box takes in the boxes from other passes that are the same thing: overlapping by IoU > `iou`, or
    one mostly inside the other (intersection over the smaller > `ios`: half a person at a tile's edge inside the
    whole person). Whole boxes go first, so a box cut by a tile edge only stands when nothing whole saw that thing; the
    one kept carries the best score any pass gave it. Boxes from one pass were already thinned by nms(): two of them
    side by side are two people, and stay two."""
    tagged = [np.column_stack([p, np.full(len(p), k)]) for k, p in enumerate(passes) if len(p)]
    if not tagged:
        return np.zeros((0, 6))
    boxes = np.concatenate(tagged)
    boxes = boxes[np.lexsort((-boxes[:, 4], boxes[:, 6]))]        # whole before cut, then best score first
    kept, used = [], np.zeros(len(boxes), bool)
    for i in range(len(boxes)):
        if used[i]:
            continue
        used[i] = True
        best = boxes[i, :6].copy()
        rest = np.flatnonzero(~used & (boxes[:, 5] == best[5]) & (boxes[:, 7] != boxes[i, 7]))
        if len(rest):
            by_iou, by_ios = overlaps(best, boxes[rest])
            same = rest[(by_iou > iou) | (by_ios > ios)]
            used[same] = True
            best[4] = max(best[4], boxes[same, 4].max(initial=0))
        kept.append(best)
    kept.sort(key=lambda b: -b[4])
    return np.array(kept)


# ---- colour ----

# hue buckets in degrees (0-360) for colourful pixels; red wraps round 0
HUES = (("red", 0, 15), ("orange", 15, 40), ("yellow", 40, 70), ("green", 70, 165), ("blue", 165, 255),
        ("purple", 255, 290), ("pink", 290, 340), ("red", 340, 361))


def colour_name(rgb):
    """The plain colour word most of a crop's pixels are: one of red, orange, yellow, green, blue, purple, pink,
    brown, black, grey, white; None for a crop of under 4 pixels. Each pixel is put in HSV and named: very dark is
    black, washed-out is white/grey by brightness, dark orange-ish is brown, light washed red is pink, else its hue's
    bucket. Simulated and real cameras both make shadows and sky glare, so the thresholds are generous."""
    px = np.asarray(rgb, np.float64).reshape(-1, 3) / 255.0
    if len(px) < 4:
        return None
    v = px.max(1)
    chroma = v - px.min(1)
    s = np.where(v > 0, chroma / np.maximum(v, 1e-9), 0)
    r, g, b = px.T
    safe = np.maximum(chroma, 1e-9)
    hue = np.where(v == r, ((g - b) / safe) % 6, np.where(v == g, (b - r) / safe + 2, (r - g) / safe + 4)) * 60
    names = np.full(len(px), "grey", object)
    names[(s < 0.25) & (v >= 0.8)] = "white"
    colourful = s >= 0.25
    for name, lo, hi in HUES:
        names[colourful & (hue >= lo) & (hue < hi)] = name
    names[colourful & (hue >= 10) & (hue < 45) & (v < 0.6)] = "brown"
    names[colourful & ((hue < 15) | (hue >= 340)) & (s < 0.5) & (v >= 0.75)] = "pink"
    names[v < 0.2] = "black"
    words, counts = np.unique(names.astype(str), return_counts=True)
    return str(words[np.argmax(counts)])


def box_colour(rgb, box, label):
    """The colour word for one box in the picture: a person's top (25-55% of the way down the box, the middle 60% of
    its width, leaving the background beside the body out); an object's middle 60% each way."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    top, bottom = (0.25, 0.55) if label == "person" else (0.2, 0.8)
    crop = rgb[int(round(y0 + top * h)):int(round(y0 + bottom * h)), int(round(x0 + 0.2 * w)):int(round(x0 + 0.8 * w))]
    return colour_name(crop)


# ---- what was seen ----

class Detections:
    """The last 20 pictures looked at, and the finds/ folder of pictures with people or clues."""

    def __init__(self, model_name, finds=FINDS, keep_frames=KEEP_FRAMES, keep_finds=KEEP_FINDS):
        self.model_name = model_name
        self.frames = deque(maxlen=keep_frames)
        self.finds, self.keep_finds = Path(finds), keep_finds
        self.lock = threading.Lock()
        self.last_picture = 0.0

    def add(self, drone, t, rgb, boxes, pose, pose_age):
        """One picture looked at; boxes [(x0, y0, x1, y1, score, label)]. Each box gets the colour word of what is
        in it (box_colour)."""
        frame = {"t": round(t, 3), "drone": drone, "pose": pose, "pose_age_s": pose_age,
                 "width": int(rgb.shape[1]), "height": int(rgb.shape[0]),
                 "boxes": [{"x0": round(b[0], 1), "y0": round(b[1], 1), "x1": round(b[2], 1), "y1": round(b[3], 1),
                            "score": round(b[4], 3), "label": b[5], "colour": box_colour(rgb, b[:4], b[5])}
                           for b in boxes], "find": None}
        if boxes:
            frame["find"] = f"finds/{self.save(t, rgb, boxes).name}"
        with self.lock:
            self.frames.append(frame)
            self.last_picture = time.time()
        return frame

    def save(self, t, rgb, boxes):
        """finds/<unix_ms>.jpg with the boxes drawn on; the oldest beyond 500 are deleted."""
        from PIL import Image, ImageDraw
        self.finds.mkdir(exist_ok=True)
        picture = Image.fromarray(rgb)
        pen = ImageDraw.Draw(picture)
        for x0, y0, x1, y1, score, label in boxes:
            pen.rectangle((x0, y0, x1, y1), outline=(255, 176, 46), width=2)
            pen.text((x0 + 3, max(0, y0 - 12)), f"{label} {score:.2f}", fill=(255, 176, 46))
        path = self.finds / f"{int(t * 1000)}.jpg"
        picture.save(path, quality=85)
        for old in sorted(self.finds.glob("*.jpg"))[:-self.keep_finds]:    # names are all 13-digit times: sorted = oldest first
            old.unlink(missing_ok=True)
        return path

    def snapshot(self, now=None):
        with self.lock:
            running = (now or time.time()) - self.last_picture < 3.0
            return {"frames": list(self.frames), "running": running, "model": self.model_name}


def serve(detections, port=PORT):
    """GET http://127.0.0.1:8094/detections. This Mac only; the cockpit page may read it."""
    hosts = []          # filled in once the port is known (tests ask for any free one)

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


def tiling(pose, setting=TILES, above=TILE_ABOVE):
    """Whether to look at this picture in tiles: setting "1" always, "0" never, "auto" when the drone was more than
    `above` metres up (no pose: not known to be up, so no)."""
    if setting in ("0", "1"):
        return setting == "1"
    return bool(pose) and pose.get("height", 0) > above


def look(watch, model, detections):
    """Forever: for each drone in turn, fetch its newest picture, find people and clues, note where the drone was.
    A round with a tiled picture in it waits for 1/TILED_RATE, else 1/RATE: tiling costs 1 + cols x rows passes."""
    said = None
    while True:
        tick = time.monotonic()
        seen, tiled_any = 0, False
        for drone, camera, poses in watch:
            got = camera.next()
            if got is None:
                continue
            t, rgb = got
            pose, age = poses.nearest(t)
            tiled = tiling(pose)
            detections.add(drone, t, rgb, model.find(rgb, tiled), pose, age)
            seen += 1
            tiled_any |= tiled
        note = "detector: looking" if seen else "detector: no pictures from Gazebo (is the camera drone flying?)"
        if note != said:
            print("  " + note, flush=True)
            said = note
        time.sleep(max(0.0, tick + 1.0 / (TILED_RATE if tiled_any else RATE) - time.monotonic()))


def main():
    model = OnnxPeople()
    detections = Detections(model.name)
    watch, fleet = [], drones()
    for d in fleet:
        poses = Poses(d["cockpit_port"])
        threading.Thread(target=poses.poll, daemon=True, name=f"poses-{d['n']}").start()
        watch.append((d["n"], Camera(d["camera_topic"]), poses))
    serve(detections)
    print(f"detector: people and clues in {', '.join(d['camera_topic'] for d in fleet)} -> "
          f"http://127.0.0.1:{PORT}/detections ({model.name}; tiles {TILES}, above {TILE_ABOVE:g} m; "
          f"{RATE:g} a second per drone, {TILED_RATE:g} when tiling)", flush=True)
    try:
        look(watch, model, detections)
    finally:
        for _, camera, _ in watch:
            camera.stop()


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["--grab"]:
            grab(sys.argv[2])
        else:
            main()
    except KeyboardInterrupt:
        pass
