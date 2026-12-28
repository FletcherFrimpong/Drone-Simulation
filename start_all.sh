#!/bin/sh
# Starts the whole drone simulator fresh: PX4 + Gazebo (Aberdeen beach, physics only: no window) and the cockpit.
# Then open http://localhost:8091 in a browser and fly over Google's 3D Aberdeen.   ./start_all.sh
# Stop everything with ./stop_all.sh
cd "$(dirname "$0")" || exit 1
BREW="$(command -v brew || ls /opt/homebrew/bin/brew /usr/local/bin/brew 2>/dev/null | head -1)"
[ -n "$BREW" ] && eval "$("$BREW" shellenv)"    # ffmpeg and mediamtx, for the drone's video
PLACE="$(cat place.txt 2>/dev/null)"; [ -f "places/$PLACE.json" ] || PLACE=aberdeen    # switch_place.py changes it
./stop_all.sh >/dev/null 2>&1 || { echo "the old simulator would not stop: see ./stop_sim.sh"; exit 1; }
echo "starting PX4 + Gazebo (about a minute)..."
rm -f gz_world.log                   # so the wait below cannot find the last run's "Ready for takeoff"
AWAKE=""; command -v caffeinate >/dev/null && AWAKE="caffeinate -i"     # keeps a Mac from sleeping mid-flight
# the camera X500 (sim_models/x500_feed) when the video tools are here, else the plain one
# MODEL=x500_thermal ./start_all.sh: the same camera X500 plus a thermal camera (woodland searches, thermal.py)
WANT="${MODEL:-}"
MODEL=x500; command -v ffmpeg >/dev/null && command -v mediamtx >/dev/null && [ -x .camvenv/bin/python ] && MODEL=x500_feed
[ "$WANT" = x500_thermal ] && [ "$MODEL" = x500_feed ] && MODEL=x500_thermal
[ "$MODEL" = x500_feed ] && ln -sfn "$PWD/sim_models/x500_feed" PX4-Autopilot/Tools/simulation/gz/models/x500_feed
[ "$MODEL" = x500_thermal ] && ln -sfn "$PWD/sim_models/x500_thermal" PX4-Autopilot/Tools/simulation/gz/models/x500_thermal
(nohup $AWAKE ./run_gazebo_world.sh "$PLACE" "$MODEL" > gz_world.log 2>&1 &)
i=0
until grep -q "Ready for takeoff" gz_world.log 2>/dev/null; do
  i=$((i + 1)); [ $i -gt 120 ] && { echo "PX4 did not get ready: see gz_world.log"; exit 1; }; sleep 2
done
# more drones (DRONES=2 ./start_all.sh): each joins drone 0's world once drone 0 is ready, and gets its own cockpit
# below (fleet.py has their numbers; one drone unless DRONES says more)
COUNT="$(.venv/bin/python fleet.py count)" || exit 1
n=1; while [ $n -lt "$COUNT" ]; do MODEL="$MODEL" ./start_drone.sh $n || exit 1; n=$((n + 1)); done
# people for the drone's camera to find (people.py chooses where, the same each time; a failure only leaves them out)
WARM=""; [ "$MODEL" = x500_thermal ] && WARM=--warm     # people at body temperature for the thermal camera
.venv/bin/python people_spawn.py "$PLACE" $WARM > people.log 2>&1 || echo "no people in the world this time: see people.log"
# an old cockpit still holding its port would answer for the new one, so the wait below would be fooled
curl -s -m 2 -o /dev/null localhost:8091/status && { echo "an old cockpit is still running on port 8091: ./stop_all.sh"; exit 1; }
(DRONE=0 nohup .venv/bin/python steer.py > steer.log 2>&1 &)    # DRONE=0: a place change started from drone 1's cockpit must not pass its DRONE on
n=1; while [ $n -lt "$COUNT" ]; do (DRONE=$n nohup .venv/bin/python steer.py > steer$n.log 2>&1 &); n=$((n + 1)); done
(nohup .venv/bin/python eye.py > eye.log 2>&1 &)     # the drone's eye: Google 3D on a phone, http://<this Mac>:8093 (look only)
if [ "$MODEL" = x500_feed ] || [ "$MODEL" = x500_thermal ]; then    # the drone's live video: rtsp://<this Mac>:8554/drone (video.py)
  (nohup mediamtx mediamtx.yml > mediamtx.log 2>&1 &)
  # which picture iTAK gets: VIDEO=google (eye_stream.py, kept on this Mac only, never in the repo), open (open_stream.py:
  # OpenStreetMap 3D, may be shared) or camera (video.py, the simulator's camera). Unset: google if here, else open.
  VIDEO="${VIDEO:-$([ -f eye_stream.py ] && echo google || echo open)}"
  [ "$VIDEO" = google ] && [ ! -f eye_stream.py ] && VIDEO=open
  [ "$VIDEO" = open ] && [ ! -f open_stream.py ] && VIDEO=camera
  case "$VIDEO" in
    google) (nohup .venv/bin/python eye_stream.py > eye_stream.log 2>&1 &) ;;
    open) (nohup .venv/bin/python open_stream.py > open_stream.log 2>&1 &) ;;
    *) (nohup .camvenv/bin/python video.py > video.log 2>&1 &) ;;
  esac
  # people in the camera's pictures: http://127.0.0.1:8094/detections (only if its own Python and the model are here)
  [ -x .detvenv/bin/python ] && [ -f models/yolo11n.onnx ] && (nohup .detvenv/bin/python detector.py > detector.log 2>&1 &)
  # warm spots in the thermal camera: http://127.0.0.1:8095/detections (thermal.py)
  [ "$MODEL" = x500_thermal ] && (nohup .camvenv/bin/python thermal.py > thermal.log 2>&1 &)
fi
i=0
until curl -s -m 2 localhost:8091/status | grep -q "\"battery\": [0-9]"; do
  i=$((i + 1)); [ $i -gt 90 ] && { echo "the cockpit did not start: see steer.log"; exit 1; }; sleep 1
done
n=1; while [ $n -lt "$COUNT" ]; do     # each further drone's cockpit, on its own port
  PORT="$(.venv/bin/python fleet.py get $n cockpit_port)"; i=0
  until curl -s -m 2 localhost:$PORT/status | grep -q "\"battery\": [0-9]"; do
    i=$((i + 1)); [ $i -gt 90 ] && { echo "drone $n's cockpit did not start: see steer$n.log"; exit 1; }; sleep 1
  done
  echo "drone $n: open http://localhost:$PORT"; n=$((n + 1))
done
echo "ready at $PLACE: open http://localhost:8091  (battery 100%, drone parked at the take-off spot)"
