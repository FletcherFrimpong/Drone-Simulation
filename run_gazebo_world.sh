#!/bin/sh
# PX4 flying a quadcopter with a camera in one of Gazebo's 3D worlds.
#   ./run_gazebo_world.sh [world] [model]     e.g.  ./run_gazebo_world.sh baylands x500_mono_cam
# Worlds: baylands forest ridge walls windy lawn default (and aberdeen, once built)
# Then open the 3D window with:  ./open_gazebo_window.sh
# Stop with: ./stop_sim.sh
eval "$(/opt/homebrew/bin/brew shellenv)"
# a world can have a saved flat starting spot, e.g. aberdeen_start_pose.txt
START="$(cat "$(dirname "$0")/${1:-baylands}_start_pose.txt" 2>/dev/null)"
[ -n "$START" ] && export PX4_GZ_MODEL_POSE="${PX4_GZ_MODEL_POSE:-$START}"
# Each session starts with the autopilot's standard lost-pilot behaviour: steer.py relaxes it while you steer.
export PX4_PARAM_COM_RCL_EXCEPT=0 PX4_PARAM_NAV_DLL_ACT=0
# steer.py is the drone's battery (battery.py, a realistic 4S 5000 mAh pack), so PX4's 60-second stand-in is switched off;
# on low battery the autopilot warns at 15 %, flies home at 7 % and lands at 5 %, as a real one set up this way does.
export PX4_PARAM_SIM_BAT_DRAIN=0 PX4_PARAM_COM_LOW_BAT_ACT=3
cd "$(dirname "$0")/PX4-Autopilot" && . .venv/bin/activate && cd build/px4_sitl_default/rootfs && \
GZ_IP=127.0.0.1 HEADLESS=1 PX4_GZ_MODEL_POSE="${PX4_GZ_MODEL_POSE:-0,0,0.6,0,0,0}" PX4_GZ_WORLD="${1:-baylands}" PX4_SYS_AUTOSTART=4001 PX4_SIM_MODEL="gz_${2:-x500_mono_cam}" exec ../bin/px4 -d ../etc
