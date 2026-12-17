#!/bin/sh
# Stops everything start_all.sh started.
cd "$(dirname "$0")" || exit 1
pkill -f steer.py; pkill -f camera_view.py; pkill -f "gz sim -g"
./stop_sim.sh
echo "stopped"
