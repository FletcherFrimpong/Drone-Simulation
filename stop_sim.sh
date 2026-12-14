#!/bin/sh
# Stops the simulator (the autopilot and Gazebo, with its 3D window) and says whether it really stopped.
# Only this project's own simulator is matched: not a preview render, nor another PX4 or Gazebo on this Mac.
AUTOPILOT="bin/px4 -d"
WORLD="gz sim (-g|.*simulation/gz/worlds/)"
running() { pgrep -f "$AUTOPILOT" >/dev/null || pgrep -f "$WORLD" >/dev/null; }
pkill -f "$AUTOPILOT"; pkill -f "$WORLD"
for i in 1 2 3 4 5 6 7 8 9 10; do running || break; sleep 0.5; done
if running; then pkill -9 -f "$AUTOPILOT"; pkill -9 -f "$WORLD"; sleep 1; fi
if running; then echo "simulator is STILL RUNNING: stop it by hand before starting again"; exit 1; fi
echo "simulator stopped"
