#!/bin/sh
# Stops everything start_all.sh started.
cd "$(dirname "$0")" || exit 1
# only the programs themselves, not an editor that has the file open; macOS names Homebrew's Python "Python"
STEER='[Pp]ython[0-9.]* ([^ ]*/)?steer\.py'
CAMERA='[Pp]ython[0-9.]* ([^ ]*/)?camera_view\.py'
# the steering program first, and wait for it: on closing it puts back the autopilot settings it changed, which
# needs the autopilot still running
pkill -f "$STEER"
i=0; while pgrep -f "$STEER" >/dev/null && [ $i -lt 20 ]; do sleep 0.5; i=$((i + 1)); done
pkill -f "$CAMERA"; pkill -f "gz sim -g"
i=0; while pgrep -f "$CAMERA" >/dev/null && [ $i -lt 10 ]; do sleep 0.5; i=$((i + 1)); done
./stop_sim.sh || exit 1
echo "stopped"
