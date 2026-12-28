#!/bin/sh
# Stops everything start_all.sh started.
cd "$(dirname "$0")" || exit 1
# only the programs themselves, not an editor that has the file open; macOS names Homebrew's Python "Python"
STEER='[Pp]ython[0-9.]* ([^ ]*/)?steer\.py'
# the steering program first, and wait for it: on closing it puts back the autopilot settings it changed, which
# needs the autopilot still running
pkill -f "$STEER"
i=0; while pgrep -f "$STEER" >/dev/null && [ $i -lt 40 ]; do sleep 0.5; i=$((i + 1)); done
# still there after 20 s (seen once, mid change of place): stopped outright, or the new one could not start
pkill -9 -f "$STEER" && sleep 0.5
pkill -f "gz sim -g"
pkill -f "[Pp]ython[0-9.]* ([^ ]*/)?eye(_stream)?\.py"; pkill -f "[Pp]ython[0-9.]* ([^ ]*/)?video\.py"; pkill -f "mediamtx mediamtx\.yml"    # the drone's video
pkill -f "[Pp]ython[0-9.]* ([^ ]*/)?open_stream\.py"     # the open-map video (VIDEO=open), and its hidden Chromium with it
pkill -f "[Pp]ython[0-9.]* ([^ ]*/)?(detector|thermal)\.py"     # the people detector, and its picture fetchers (--grab)
./stop_sim.sh || exit 1     # every drone: drones 1+ (start_drone.sh) run as "bin/px4 -d -i N" too
# drones 1+ leave their lock file and command socket in /tmp (harmless: PX4 replaces them), cleared once no PX4 runs
pgrep -f "bin/px4" >/dev/null || rm -f /tmp/px4_lock-[1-9] /tmp/px4-sock-[1-9]
rm -f fleet_count.txt      # drones launched from the command view (launcher.py): a fresh start goes by DRONES again
echo "stopped"
