#!/bin/sh
# Starts the whole drone simulator fresh: PX4 + Gazebo (Aberdeen beach), the camera server and the cockpit.
# Then open http://localhost:8091 in a browser and fly.   ./start_all.sh          (add  --window  for Gazebo's own 3D window)
# Stop everything with ./stop_all.sh
cd "$(dirname "$0")" || exit 1
./stop_all.sh >/dev/null 2>&1 || { echo "the old simulator would not stop: see ./stop_sim.sh"; exit 1; }
echo "starting PX4 + Gazebo (about a minute)..."
rm -f gz_world.log                   # so the wait below cannot find the last run's "Ready for takeoff"
AWAKE=""; command -v caffeinate >/dev/null && AWAKE="caffeinate -i"     # keeps a Mac from sleeping mid-flight
(nohup $AWAKE ./run_gazebo_world.sh aberdeen > gz_world.log 2>&1 &)
i=0
until grep -q "Ready for takeoff" gz_world.log 2>/dev/null; do
  i=$((i + 1)); [ $i -gt 120 ] && { echo "PX4 did not get ready: see gz_world.log"; exit 1; }; sleep 2
done
(nohup .camvenv/bin/python camera_view.py > camera_view.log 2>&1 &)
(nohup .venv/bin/python steer.py > steer.log 2>&1 &)
[ "$1" = "--window" ] && (./open_gazebo_window.sh > gz_gui.log 2>&1 &)
i=0
until curl -s -m 2 localhost:8091/status | grep -q "\"battery\": [0-9]"; do
  i=$((i + 1)); [ $i -gt 90 ] && { echo "the cockpit did not start: see steer.log"; exit 1; }; sleep 1
done
echo "ready: open http://localhost:8091  (battery 100%, drone parked by the Beach Ballroom)"
