"""Records the page's film mode (full-screen real city, chase camera) to an MP4, in a browser of its own.

    .venv/bin/python record_film.py OUT.mp4 [--still OUT.png] [--max SECONDS] [--until-landed]

The browser draws the page at 1920x1080; every frame it paints comes over Chrome's screencast and is written at a
steady 30 frames a second to ffmpeg (H.264, a format social sites accept). With --until-landed it stops a few seconds after
the drone has flown and landed. It never sends the drone anything: the page's commands are blocked.
"""
import asyncio
import base64
import json
import subprocess
import sys
import time
import urllib.request

import imageio_ffmpeg
from playwright.async_api import async_playwright

W, H, FPS = 1920, 1080, 30
PAGE = "http://localhost:8091/?film=1"


def status():
    try:
        return json.load(urllib.request.urlopen("http://localhost:8091/status", timeout=2)).get("tel") or {}
    except OSError:
        return {}


async def main():
    args = sys.argv[1:]
    out = args[0]
    still = args[args.index("--still") + 1] if "--still" in args else None
    longest = float(args[args.index("--max") + 1]) if "--max" in args else 900
    until_landed = "--until-landed" in args
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chromium", args=["--use-angle=metal", "--enable-gpu", "--ignore-gpu-blocklist"])
        ctx = await browser.new_context(viewport={"width": W, "height": H})
        await ctx.route("**/*", lambda r: r.abort() if r.request.method == "POST" and r.request.url.startswith("http://localhost:8091")
                        else r.continue_())
        page = await ctx.new_page()
        page.on("pageerror", lambda e: print("page error:", str(e)[:160], flush=True))
        await page.goto(PAGE)
        await page.wait_for_timeout(15000)                    # the city loads around the drone
        if still:
            await page.screenshot(path=still)
            if out == "-":
                await browser.close()
                return
        ff = subprocess.Popen([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(FPS),
                               "-c:v", "mjpeg", "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p",
                               "-movflags", "+faststart", out], stdin=subprocess.PIPE)
        cdp = await ctx.new_cdp_session(page)
        latest, got = {"jpg": None}, {"n": 0}

        def frame(params):
            latest["jpg"] = base64.b64decode(params["data"])
            got["n"] += 1
            asyncio.ensure_future(cdp.send("Page.screencastFrameAck", {"sessionId": params["sessionId"]}))
        cdp.on("Page.screencastFrame", frame)
        await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 92, "maxWidth": W, "maxHeight": H, "everyNthFrame": 1})
        t0, n, flew, landed_at = time.perf_counter(), 0, False, None
        print("recording", flush=True)
        while True:
            wait = t0 + n / FPS - time.perf_counter()
            if wait > 0:
                await asyncio.sleep(wait)
            if latest["jpg"]:
                ff.stdin.write(latest["jpg"])
                n += 1
            else:
                await asyncio.sleep(0.01)
                continue
            if n % FPS == 0:                                  # once a second: has the flight ended?
                t = status()
                flew = flew or (t.get("height", 0) > 10)
                if until_landed and flew and not t.get("armed") and landed_at is None:
                    landed_at = time.perf_counter()
                if (landed_at and time.perf_counter() - landed_at > 4) or time.perf_counter() - t0 > longest:
                    break
        await cdp.send("Page.stopScreencast")
        ff.stdin.close()
        ff.wait()
        secs = time.perf_counter() - t0
        print(f"recorded {secs:.0f} s: {n} frames written, {got['n']} painted ({got['n'] / secs:.0f} a second)", flush=True)
        await browser.close()


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("--"):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    asyncio.run(main())
