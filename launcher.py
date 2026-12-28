"""Launch another simulated drone while the session runs, from the command view's "+ Drone" button.

It does what start_all.sh does for drones 1+, one drone at a time: start_drone.sh N adds the drone to the running
Gazebo world (about a minute), then its cockpit (steer.py with DRONE=N) is started, the session's drone count is raised
(fleet_count.txt, which fleet.count() reads, so picture.py, the tasking and the command view pick it up), and the
person detector is restarted so it watches the new drone's camera too.

Simulator only: a real drone joins over its own radio link (MAVLINK_URL, HARDWARE.md). stop_all.sh stops launched
drones like any other and removes fleet_count.txt.
"""
import os
import subprocess
import threading
import time
from pathlib import Path

import fleet

HERE = Path(__file__).parent
IDLE, STARTING, READY, FAILED = "idle", "starting", "ready", "failed"


def current_model():
    """The model drone 0 flies (start_all.sh's MODEL), read from its running simulator: x500_feed, x500_thermal or x500."""
    try:
        ps = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return "x500_feed"
    for model in ("x500_thermal", "x500_feed", "x500"):
        if "run_gazebo_world.sh" in ps and f" {model}" in ps:
            return model
    return "x500_feed"


class Launcher:
    """One launch at a time; status() for the command view."""

    def __init__(self, run=subprocess.run, popen=subprocess.Popen, count=fleet.count, set_count=fleet.set_count, clock=time.time):
        self.run, self.popen, self.count, self.set_count, self.clock = run, popen, count, set_count, clock
        self.lock = threading.Lock()
        self.state = {"state": IDLE, "n": None, "said": "", "since": None}

    def status(self):
        with self.lock:
            return dict(self.state)

    def refusal(self):
        """Why a drone cannot be launched now, or None."""
        if self.state["state"] == STARTING:
            return f"drone {self.state['n']} is still starting"
        if os.environ.get("MAVLINK_URL"):
            return "a real drone is connected: launching works in the simulator only"
        if self.count() >= fleet.MAX:
            return f"already {fleet.MAX} drones, as many as this Mac can fly"
        if not (HERE / "start_drone.sh").exists():
            return "start_drone.sh is missing"
        return None

    def launch(self, by="command view", wait=False):
        """Starts the next drone in the background. Returns (ok, said)."""
        with self.lock:
            why = self.refusal()
            if why:
                return False, why
            n = self.count()
            self.state = {"state": STARTING, "n": n, "said": f"starting drone {n + 1} (about a minute)", "since": self.clock(), "by": by}
        t = threading.Thread(target=self._go, args=(n,), daemon=True)
        t.start()
        if wait:
            t.join()
        return True, f"starting drone {n + 1}: about a minute"

    def _done(self, state, said):
        with self.lock:
            self.state.update(state=state, said=said)

    def _go(self, n):
        env = {**os.environ, "MODEL": current_model()}
        try:
            r = self.run(["./start_drone.sh", str(n)], cwd=HERE, env=env, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as e:
            return self._done(FAILED, f"drone {n + 1} did not start: {e}")
        if r.returncode != 0:
            return self._done(FAILED, f"drone {n + 1} did not start: {(r.stdout or r.stderr).strip()[-160:]}")
        self.set_count(n + 1)
        cockpit_env = {**os.environ, "DRONE": str(n), "DRONES": str(n + 1)}
        with open(HERE / f"steer{n}.log", "w") as log:     # its cockpit, as start_all.sh starts drones 1+
            self.popen([str(HERE / ".venv/bin/python"), "steer.py"], cwd=HERE, env=cockpit_env, stdout=log,
                       stderr=subprocess.STDOUT, start_new_session=True)
        self._restart_detector()
        self._done(READY, f"drone {n + 1} is ready at the take-off spot: cockpit on port {fleet.drone(n)['cockpit_port']}")

    def _restart_detector(self):
        """The person detector watches the cameras it found when it started: restarted, it watches the new one too."""
        det = HERE / ".detvenv/bin/python"
        if not det.exists() or not (HERE / "models/yolo11n.onnx").exists():
            return
        try:
            self.run(["pkill", "-f", r"[Pp]ython[0-9.]* ([^ ]*/)?detector\.py"], timeout=5)
            time.sleep(1)
            with open(HERE / "detector.log", "a") as log:
                self.popen([str(det), "detector.py"], cwd=HERE, env={k: v for k, v in os.environ.items() if k != "DRONE"},
                           stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        except (OSError, subprocess.SubprocessError):
            pass
