#!/bin/sh
# Starts one more simulated drone, number N (1, 2 or 3), in the Gazebo world drone 0 is already flying in, and waits
# until its autopilot is ready. start_all.sh does this when DRONES=2; drone 0 is always start_all.sh's own.
#   ./start_drone.sh 1            then its cockpit:  DRONE=1 .venv/bin/python steer.py   (http://localhost:8101)
#   ./start_drone.sh 1 --print    only says what it would start
# Its numbers (ports, camera topic, start spot 5 m from drone 0) are fleet.py's; its log is gz_drone<N>.log.
# Stop it with ./stop_all.sh (or ./stop_sim.sh), which stops every drone.
cd "$(dirname "$0")" || exit 1
N="$1"
case "$N" in 1|2|3) ;; *) echo "usage: ./start_drone.sh N [--print]   N = 1, 2 or 3 (drone 0 is start_all.sh's)"; exit 1 ;; esac
PY=.venv/bin/python
PLACE="$(cat place.txt 2>/dev/null)"; [ -f "places/$PLACE.json" ] || PLACE=aberdeen    # the same place as start_all.sh
# drone 0's start spot (as run_gazebo_world.sh reads it), moved by fleet.py's offset for drone N
START="$(cat "${PLACE}_start_pose.txt" 2>/dev/null)"
export PX4_GZ_MODEL_POSE; PX4_GZ_MODEL_POSE="$($PY fleet.py pose "$N" "${START:-0,0,0.6,0,0,0}")" || exit 1
# the camera X500 when drone 0 has one (start_all.sh passes MODEL), else the plain one
case "${MODEL:-x500_feed}" in x500_feed|x500_thermal) MODEL="x500_feed_$N" ;; *) MODEL=x500 ;; esac   # drones 1+: colour camera only
LOG="gz_drone$N.log"
if [ "$2" = --print ]; then
  echo "drone $N at $PLACE, model $MODEL, log $LOG"
  [ "$MODEL" = x500 ] || echo "would write sim_models/$MODEL (camera topic /drone_camera_$N)"
  PRINT_ONLY=1 ./run_gazebo_world.sh "$PLACE" "$MODEL" "$N"
  exit $?
fi
pgrep -f "bin/px4 -d -i $N " >/dev/null && { echo "drone $N is already running: ./stop_all.sh first"; exit 1; }
[ "$MODEL" = x500 ] || $PY fleet.py model "$N" >/dev/null || exit 1     # made fresh each time, so it always matches drone 0's
rm -f "$LOG"                          # so the wait below cannot find the last run's "Ready for takeoff"
(nohup ./run_gazebo_world.sh "$PLACE" "$MODEL" "$N" > "$LOG" 2>&1 &)
i=0
until grep -q "Ready for takeoff" "$LOG" 2>/dev/null; do
  # its autopilot gone: no world to join (PX4 waits about 30 s for one), or a model it could not spawn
  [ $i -gt 2 ] && ! pgrep -f "bin/px4 -d -i $N " >/dev/null && { echo "drone $N stopped while starting: see $LOG"; exit 1; }
  i=$((i + 1)); [ $i -gt 60 ] && { echo "drone $N did not get ready: see $LOG"; exit 1; }; sleep 2
done
echo "drone $N ready"
