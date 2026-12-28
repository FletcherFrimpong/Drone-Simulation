#!/bin/sh
# PX4 flying a quadcopter in one of Gazebo's worlds (the physics; the cockpit draws everything with Google's 3D map).
#   ./run_gazebo_world.sh [world] [model]     e.g.  ./run_gazebo_world.sh baylands x500_mono_cam
#   ./run_gazebo_world.sh world model N       one more drone (PX4 instance N) in the running world: use ./start_drone.sh N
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
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$(dirname "$0")/PX4-Autopilot" || { echo "PX4-Autopilot is missing: see Setting up in README.md"; exit 1; }
[ -f .venv/bin/activate ] && . .venv/bin/activate    # PX4's own Python environment, if it was made with one
cd build/px4_sitl_default/rootfs || { echo "PX4 is not built: run  make px4_sitl  in PX4-Autopilot"; exit 1; }
# A third argument N (1, 2, 3: start_drone.sh gives it) starts one more drone, PX4 instance N, in the world drone 0's
# Gazebo already runs, with the same settings as above. PX4 moves its ports and system id up by N itself.
N="${3:-0}"
if [ "$N" != 0 ]; then
  . ./gz_env.sh      # where PX4's models are: PX4 reads this itself only when it starts Gazebo, which drone N must not
  # drone N's camera model is made in sim_models (fleet.py), so nothing is added inside PX4-Autopilot; the plain x500
  # stays PX4's own
  case "$2" in x500_feed_*) PX4_GZ_MODELS="$HERE/sim_models" ;; esac
  # STANDALONE: join the running world, never start a second Gazebo; NO_FOLLOW: the 3D window keeps following drone 0
  export GZ_IP=127.0.0.1 HEADLESS=1 PX4_GZ_STANDALONE=1 PX4_GZ_NO_FOLLOW=1 PX4_GZ_MODELS PX4_GZ_WORLD="${1:-baylands}" PX4_SYS_AUTOSTART=4001 PX4_SIM_MODEL="gz_$2"
  # its own folder for its settings, logs and lock file state (drone 0's are in this rootfs); "bin/px4 -d" stays in
  # the command line, so stop_sim.sh stops every drone
  DIR="$HERE/px4_drone$N"; ROOTFS="$PWD"
  set -- "$ROOTFS/../bin/px4" -d -i "$N" "$ROOTFS/../etc"
  if [ -n "$PRINT_ONLY" ]; then       # start_drone.sh --print: say what would run, start nothing
    env | grep -E '^(GZ_IP|HEADLESS|PX4_)' | sort; echo "cd $DIR && exec $*"; exit 0
  fi
  mkdir -p "$DIR" && cd "$DIR" || exit 1
  exec "$@"
fi
GZ_IP=127.0.0.1 HEADLESS=1 PX4_GZ_MODEL_POSE="${PX4_GZ_MODEL_POSE:-0,0,0.6,0,0,0}" PX4_GZ_WORLD="${1:-baylands}" PX4_SYS_AUTOSTART=4001 PX4_SIM_MODEL="gz_${2:-x500}" exec ../bin/px4 -d ../etc
