"""The drone's live camera as a video stream for TAK apps (iTAK, ATAK) and anything that plays RTSP.

    .camvenv/bin/python video.py          (start_all.sh starts it, with the stream server mediamtx)

Gazebo renders what the drone's camera sees (the x500_feed model: 640x360, 15 pictures a second, looking ahead and
25 degrees down) on the topic /drone_camera. This program hands the pictures to ffmpeg, which makes H.264 video and
publishes it to mediamtx as rtsp://127.0.0.1:8554/drone; phones on the Wi-Fi play rtsp://<this Mac>:8554/drone.
picture.py puts that address on the drone's TAK marker.

ffmpeg is sent a steady 15 pictures a second whatever Gazebo does: the last picture again when one is late, and a
"no picture" card when the camera says nothing (the simulator restarting, say), so players never lose the stream.
Uses .camvenv, the Python environment that can see Gazebo's message tools.
"""
import os
import subprocess
import sys
import threading
import time

os.environ.setdefault("GZ_IP", "127.0.0.1")
import numpy as np  # noqa: E402
from gz.msgs10.image_pb2 import Image  # noqa: E402
from gz.transport13 import Node  # noqa: E402

TOPIC = "/drone_camera"
WIDTH, HEIGHT, RATE = 640, 360, 15
STREAM = "rtsp://127.0.0.1:8554/drone"
QUIET = 2.0                 # seconds without a picture before the "no picture" card shows

latest = {"frame": None, "at": 0.0}


def on_image(msg):
    if msg.width != WIDTH or msg.height != HEIGHT or len(msg.data) != WIDTH * HEIGHT * 3:
        return                                          # not the feed camera's size: not ours
    latest["frame"], latest["at"] = bytes(msg.data), time.time()


def card():
    """A dark picture with a thin amber bar across the middle, for when there is no camera picture. (No OpenCV here:
    its library needs a different protobuf from Gazebo's, and both in one program clash.)"""
    img = np.full((HEIGHT, WIDTH, 3), 24, np.uint8)
    img[HEIGHT // 2 - 2:HEIGHT // 2 + 2, WIDTH // 4:3 * WIDTH // 4] = (255, 176, 46)
    return img.tobytes()


def encoder():
    return subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}", "-r", str(RATE),
         "-i", "-", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
         "-g", str(RATE * 2), "-b:v", "1200k", "-maxrate", "1500k", "-bufsize", "1500k",
         "-f", "rtsp", "-rtsp_transport", "tcp", STREAM], stdin=subprocess.PIPE)


def main():
    node = Node()
    if not node.subscribe(Image, TOPIC, on_image):
        sys.exit(f"could not listen to Gazebo's {TOPIC}")
    waiting = card()
    print(f"drone video: {TOPIC} -> {STREAM} ({WIDTH}x{HEIGHT}, {RATE} a second)", flush=True)
    said = None
    while True:
        ffmpeg = encoder()
        tick = time.monotonic()
        try:
            while ffmpeg.poll() is None:
                live = latest["frame"] is not None and time.time() - latest["at"] < QUIET
                note = "drone video: live" if live else "drone video: no picture from Gazebo (is the camera drone flying?)"
                if note != said:
                    print("  " + note, flush=True)
                    said = note
                ffmpeg.stdin.write(latest["frame"] if live else waiting)
                ffmpeg.stdin.flush()
                tick += 1.0 / RATE
                time.sleep(max(0.0, tick - time.monotonic()))
        except (BrokenPipeError, OSError):
            pass
        ffmpeg.kill()
        print("  drone video: the encoder stopped (is mediamtx running?); trying again in 3 s", flush=True)
        said = None
        time.sleep(3)


if __name__ == "__main__":
    threading.current_thread().name = "video"
    try:
        main()
    except KeyboardInterrupt:
        pass
