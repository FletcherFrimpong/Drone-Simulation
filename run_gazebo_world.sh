#!/bin/sh
# PX4 flying a quadcopter in one of Gazebo's worlds (the physics; the cockpit draws everything with Google's 3D map).
#   ./run_gazebo_world.sh [world] [model]     e.g.  ./run_gazebo_world.sh baylands x500_mono_cam
# The default X500 has no camera: nothing watches Gazebo's pictures any more, and filming every frame took most of a
# CPU core and the graphics chip away from the browser, which made the Google view stutter.
# Worlds: baylands forest ridge walls windy lawn default (and aberdeen, once built)
# Then open the 3D window with:  ./open_gazebo_window.sh
# Stop with: ./stop_sim.sh
BREW="$(command -v brew || ls /opt/homebrew/bin/brew /usr/local/bin/brew 2>/dev/null | head -1)"
[ -n "$BREW" ] && eval "$("$BREW" shellenv)"    # Gazebo from Homebrew on a Mac; elsewhere it must already be on the PATH
# a world can have a saved flat starting spot, e.g. aberdeen_start_pose.txt
START="$(cat "$(dirname "$0")/${1:-baylands}_start_pose.txt" 2>/dev/null)"
[ -n "$START" ] && export PX4_GZ_MODEL_POSE="${PX4_GZ_MODEL_POSE:-$START}"
# Each session starts with the autopilot's standard lost-pilot behaviour: steer.py relaxes it while you steer.
export PX4_PARAM_COM_RCL_EXCEPT=0 PX4_PARAM_NAV_DLL_ACT=0
# steer.py is the drone's battery (battery.py, a realistic 4S 5000 mAh pack), so PX4's 60-second stand-in is switched off;
# on low battery the autopilot warns at 15 %, flies home at 7 % and lands at 5 %, as a real one set up this way does.
export PX4_PARAM_SIM_BAT_DRAIN=0 PX4_PARAM_COM_LOW_BAT_ACT=3
# the autopilot's own battery failsafe owns the stages (steer.py's battery sends it the charge): warn at 15%,
# fly home at 7% (COM_LOW_BAT_ACT=3), land at 5%. steer.py adds only what PX4 has no setting for: the fast
# descent at 2% and the motors stopping at 0%
export PX4_PARAM_BAT_LOW_THR=0.15 PX4_PARAM_BAT_CRIT_THR=0.07 PX4_PARAM_BAT_EMERGEN_THR=0.05
export PX4_PARAM_GF_ACTION=2     # leaving the fence steer.py uploads (9.9 km around the centre): hold
cd "$(dirname "$0")/PX4-Autopilot" || { echo "PX4-Autopilot is missing: see Setting up in README.md"; exit 1; }
[ -f .venv/bin/activate ] && . .venv/bin/activate    # PX4's own Python environment, if it was made with one
cd build/px4_sitl_default/rootfs || { echo "PX4 is not built: run  make px4_sitl  in PX4-Autopilot"; exit 1; }
GZ_IP=127.0.0.1 HEADLESS=1 PX4_GZ_MODEL_POSE="${PX4_GZ_MODEL_POSE:-0,0,0.6,0,0,0}" PX4_GZ_WORLD="${1:-baylands}" PX4_SYS_AUTOSTART=4001 PX4_SIM_MODEL="gz_${2:-x500}" exec ../bin/px4 -d ../etc
