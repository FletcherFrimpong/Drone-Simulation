"""The live half of ./verify.sh: opens the cockpit and the command view in a real browser against the running simulator.

Fails when the simulator has no link to the drone, a page of ours throws an error, a request of ours fails, or one
address is asked for again and again after failing (a retry loop). Google's own failures (its daily 3D limit) are
reported as not proven, never as passed. Saves a screenshot of each page to proof/<time>/ as the evidence.
    .venv/bin/python verify_live.py            (./start_all.sh must be running)
"""
import json
import sys
import time
import urllib.request
from collections import Counter
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://localhost:8091"
PAGES = [("cockpit", "/"), ("command", "/command")]
WATCH = 20          # seconds each page is watched: long enough for a retry loop to show itself
LOOP = 4            # the same failing address this many times in WATCH seconds is a loop
# Google's map tiles and scripts fail when the key's daily limit is spent: reported, but not this project's bug
OUTSIDE = ("googleapis.com", "google.com", "gstatic.com", "ggpht.com")


def link():
    """The cockpit's own status: (linked to the drone?, its words)."""
    try:
        with urllib.request.urlopen(BASE + "/status", timeout=3) as r:
            s = json.load(r)
        return bool(s.get("link")), s.get("text", "")
    except OSError as e:
        return False, f"the cockpit does not answer on {BASE}: {e}"


def problems(seen):
    """What a page's watch found, as lines: page errors, failed requests of ours, and retry loops."""
    mine = [e for e in seen["errors"] if not any(o in e for o in OUTSIDE)]      # an error inside Google's own script is theirs
    out = [f"page error: {e.splitlines()[0]} ({n} times)" for e, n in Counter(mine).items()]
    ours = [u for u in seen["failed"] if not any(o in u for o in OUTSIDE)]
    for url, n in Counter(ours).items():
        out.append(f"retry loop: {url} failed {n} times in {WATCH} s" if n >= LOOP else f"failed request: {url}")
    return out


def watch(browser, path, shot):
    seen = {"errors": [], "failed": [], "limit": False}
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    page.on("pageerror", lambda e: seen["errors"].append(e.stack or str(e)))
    page.on("console", lambda m: seen.update(limit=True) if "limit reached" in m.text else None)
    page.on("requestfailed", lambda r: seen["failed"].append(r.url))
    page.on("response", lambda r: seen["failed"].append(r.url) if r.status >= 400 else None)
    page.goto(BASE + path, wait_until="domcontentloaded", timeout=20000)
    page.wait_for_timeout(WATCH * 1000)
    page.screenshot(path=str(shot))
    page.close()
    return seen


def main():
    ok, words = link()
    if not ok:
        print(f"  no link to the drone ({words}): start it with ./start_all.sh")
        return 1
    proof = Path("proof") / time.strftime("%Y%m%d-%H%M%S")
    proof.mkdir(parents=True)
    bad = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name, path in PAGES:
            seen = watch(browser, path, proof / f"{name}.png")
            found = problems(seen)
            outside = sum(1 for u in seen["failed"] + seen["errors"] if any(o in u for o in OUTSIDE))
            print(f"  {name}: {'ok' if not found else 'PROBLEMS'}  -> {proof / (name + '.png')}")
            for line in found:
                print(f"    {line}")
            if seen["limit"]:
                print("    NOT PROVEN: Google's 3D view is over its daily limit, so the camera view could not be checked today")
            elif outside:
                print(f"    note: {outside} failure(s) inside Google's map: not counted")
            bad += len(found)
        browser.close()
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
