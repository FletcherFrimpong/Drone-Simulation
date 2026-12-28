"""The drone's eye from open map data, recorded into the iTAK video.

Opens the open-map page (eye.py's /open: eye_open.html, OpenStreetMap buildings in 3D on open terrain, drawn by
MapLibre) in a hidden Chromium, takes its frames and publishes them as rtsp://<this Mac>:8554/drone, the stream iTAK's
"X500 camera" plays, in place of the simulator camera (video.py).

Unlike Google's 3D (eye.html), these maps may be recorded and sent on, as long as the credits stay in the picture:
OpenStreetMap data is ODbL (https://www.openstreetmap.org/copyright); OpenFreeMap's terms
(https://openfreemap.org/tos/) ask for "OpenFreeMap © OpenMapTiles Data from OpenStreetMap" in video too; the terrain
is AWS Terrain Tiles (https://registry.opendata.aws/terrain-tiles/). The page draws those credits itself.

    .venv/bin/python open_stream.py                          # to mediamtx (start_all.sh does this)
    .venv/bin/python open_stream.py --out try.mp4 --seconds 5   # a short file instead, to look at
"""
import argparse
import base64
import subprocess
import threading
import time

WIDTH, HEIGHT, RATE = 640, 360, 15
PAGE = "http://localhost:8093/open"
STREAM = "rtsp://127.0.0.1:8554/drone"
latest = {"jpeg": None}


def encoder_args(out, seconds=None):
    """ffmpeg's words for turning a pipe of JPEG frames into H.264 at `out`: the RTSP server, or a file to look at."""
    args = ["ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(RATE), "-i", "-",
            "-vf", f"scale={WIDTH}:{HEIGHT}", "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-pix_fmt", "yuv420p", "-g", str(RATE * 2), "-b:v", "1500k", "-maxrate", "1800k", "-bufsize", "1800k"]
    if seconds:
        args += ["-t", str(seconds)]
    if out.startswith("rtsp://"):
        args += ["-f", "rtsp", "-rtsp_transport", "tcp"]
    return args + [out]


def feed(out, seconds, done):
    """Hands the newest frame to ffmpeg at a steady rate. A stream restarts with ffmpeg; a file is written once."""
    while latest["jpeg"] is None:
        time.sleep(0.1)
    while True:
        ff = subprocess.Popen(encoder_args(out, seconds), stdin=subprocess.PIPE)
        tick = time.monotonic()
        try:
            while ff.poll() is None:
                ff.stdin.write(latest["jpeg"])
                tick += 1 / RATE
                time.sleep(max(0, tick - time.monotonic()))
        except (BrokenPipeError, OSError):
            pass
        if seconds:
            ff.wait()
            done.set()
            return
        print("  open 3D video: the encoder stopped (is mediamtx running?); trying again in 3 s", flush=True)
        time.sleep(3)


def main():
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("--page", default=PAGE)
    ask.add_argument("--out", default=STREAM, help="where the video goes: the RTSP stream, or a file such as try.mp4")
    ask.add_argument("--seconds", type=float, help="stop after this long (for a file)")
    a = ask.parse_args()

    from playwright.sync_api import sync_playwright    # here, so the helpers above can be tested without it
    done = threading.Event()
    threading.Thread(target=feed, args=(a.out, a.seconds, done), daemon=True).start()
    with sync_playwright() as p:
        # WebGL in a hidden window: Metal through ANGLE on a Mac, else Chromium's software drawing
        browser = p.chromium.launch(headless=True, args=["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist",
                                                         "--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.goto(a.page)
        cdp = page.context.new_cdp_session(page)

        def frame(ev):
            latest["jpeg"] = base64.b64decode(ev["data"])
            cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]})

        cdp.on("Page.screencastFrame", frame)
        cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 80, "maxWidth": WIDTH, "maxHeight": HEIGHT})
        print(f"open 3D video: {a.page} -> {a.out} ({WIDTH}x{HEIGHT}, {RATE} a second)", flush=True)
        # the screencast only sends a frame when the page changes: wait in the page's own loop so events keep coming
        while not done.is_set():
            page.wait_for_timeout(500)
        browser.close()


if __name__ == "__main__":
    main()
