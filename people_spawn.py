"""Puts the place's people (people.py) into the running simulator, for the drone's camera to find. start_all.sh runs it
once PX4 says "Ready for takeoff":

    .venv/bin/python people_spawn.py [place]          default: the place being flown now
    .venv/bin/python people_spawn.py tokyo --write    only writes people_tokyo.sdf (to check it: gz sdf -k people_tokyo.sdf)
    .venv/bin/python people_spawn.py tokyo --scenario tokyo_lost_walker   a training exercise's hidden people instead
                                                      (scenarios/, exercise.py); run it again after any simulator restart
    THERMAL=1 (or --warm)                             people at body temperature for the thermal camera (thermal.py)

They go in as one static model, "people", holding one model per person (person_1, ...), added through Gazebo's
/world/<place>/create service, so every place gets them without rebuilding its world. Run again, it replaces them.
"""
import argparse
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import exercise
import geo
import people

HERE = Path(__file__).parent
MODELS = HERE / "sim_models" / "people"
LYING_LIFT = 0.12      # standing_person laid on its back: its body is 0.11 m deep behind the feet' origin
LYING_HALF = 0.95      # and 1.9 m long, so it is moved back half that to lie centred on its spot


def pose_of(person):
    """The include pose "x y z roll pitch yaw" of one person. A lying one is the standing model turned onto its back
    (roll -90 degrees, which lays it along its own +y), lifted clear of the ground and centred on its spot."""
    yaw = math.radians(person["yaw"])
    x, y, z, roll = person["east"], person["north"], person["z"], 0.0
    if person["pose"] == "lying":
        roll = -math.pi / 2
        x, y, z = x + LYING_HALF * math.sin(yaw), y - LYING_HALF * math.cos(yaw), z + LYING_LIFT
    return f"{x:.3f} {y:.3f} {z:.3f} {roll:.6f} 0 {yaw:.6f}"


def sdf_for(crowd, models=MODELS):
    """The SDF of one static model holding everyone. models: the folder of person models (thermal.warm_people's copies
    for the thermal camera)."""
    parts = "".join(f"""
    <include>
      <uri>{(Path(models) / p["kind"]).resolve()}</uri>
      <name>{p["id"]}</name>
      <pose>{pose_of(p)}</pose>
    </include>""" for p in crowd)
    return f"""<?xml version="1.0" ?>
<!-- people for the drone's camera to find: written by people_spawn.py from people.py's choice; do not edit -->
<sdf version="1.9">
  <model name="people">
    <static>true</static>{parts}
  </model>
</sdf>
"""


def write(place, scenario=None, warm=False):
    path = HERE / f"people_{place}.sdf"
    models = MODELS
    if warm:                   # copies with a body temperature (thermal.py), made afresh so they match the committed ones
        import thermal
        models = thermal.warm_people()
    # a training exercise's people (exercise.py) replace the everyday ones; its truth is the same people, seeded
    crowd = exercise.hidden(scenario, place)["people"] if scenario else people.make(place)["people"]
    path.write_text(sdf_for(crowd, models))     # chosen afresh: a rebuilt place may have new map data
    return path


def gz():
    """The gz tool: on the PATH, else Homebrew's (a trainer's shell may not have loaded brew shellenv)."""
    for path in (shutil.which("gz"), "/opt/homebrew/bin/gz", "/usr/local/bin/gz"):
        if path and os.access(path, os.X_OK):
            return path
    return "gz"


def gz_service(world, service, reqtype, req):
    return subprocess.run([gz(), "service", "-s", f"/world/{world}/{service}", "--reqtype", reqtype,
                           "--reptype", "gz.msgs.Boolean", "--timeout", "5000", "--req", req],
                          capture_output=True, text=True, timeout=30,
                          env={**os.environ, "GZ_IP": os.environ.get("GZ_IP", "127.0.0.1"),     # where Gazebo listens
                               # gz is a Ruby script: its Ruby and libraries come from Homebrew's folder
                               "PATH": f"{os.path.dirname(gz())}:{os.environ.get('PATH', '')}"})


def spawn(place, scenario=None, warm=False):
    """Writes the people's SDF and adds it to the running world (the world is named after the place). True if added."""
    path = write(place, scenario, warm)
    old = gz_service(place, "remove", "gz.msgs.Entity", 'name: "people" type: MODEL')    # from an earlier run, if any
    if "data: true" in old.stdout:
        time.sleep(1.0)          # removed at Gazebo's next step: a new "people" made before then would be refused
    run = gz_service(place, "create", "gz.msgs.EntityFactory", f'sdf_filename: "{path}" name: "people"')
    ok = run.returncode == 0 and "data: true" in run.stdout
    print(("added the people from " if ok else "could not add the people from ") + path.name
          + ("" if ok else f": {(run.stderr or run.stdout).strip()[:200]}"), flush=True)
    return ok


def main():
    p = argparse.ArgumentParser(description="Put the place's people into the running simulator.")
    p.add_argument("place", nargs="?", help="default: the place being flown now")
    p.add_argument("--write", action="store_true", help="only write people_<place>.sdf; leave the simulator alone")
    p.add_argument("--scenario", help="a training scenario's hidden people (scenarios/<name>.json) instead")
    p.add_argument("--warm", action="store_true", help="people at body temperature, for the thermal camera (also THERMAL=1)")
    a = p.parse_args()
    place = a.place or geo.current_place()
    warm = a.warm or os.environ.get("THERMAL") == "1"
    if a.write:
        print(write(place, a.scenario, warm))
        return 0
    return 0 if spawn(place, a.scenario, warm) else 1


if __name__ == "__main__":
    sys.exit(main())
