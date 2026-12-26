# Drone exercises in the Aberdeen 3D world

Seven short drills that teach how an autopilot behaves, by watching it and breaking it.
Each one says what to type, what to watch for, and what happened when it was tested on
this Mac on 14 Dec 2026. Type every command from the `robotics101` folder.

The numbers the drone reports are in metres from the centre of the world: "east 100,
north 0" is over the beach, and the take-off spot is about "east -180, north -20" on the
grass behind the esplanade. Height is measured from the take-off spot.

## Start and stop

    ./start_all.sh                         start the simulator, the cameras and steer.py (about a minute)
    ./open_gazebo_window.sh &              open the 3D window (it may open behind other windows)
    ./stop_all.sh                          stop everything

steer.py is the drone's battery (see the top of `steer.py`). Started on its own with
`./run_gazebo_world.sh aberdeen &`, the simulator flies too, but the battery stays at 100 %.

    ./look.sh                              bring the window forward and follow the drone closely
    ./look.sh far                          the same, from 25 m back, to see the surroundings

The drone is only 50 cm wide, so run `./look.sh` first or you will not see it.
In the 3D window: drag to look around, scroll to zoom.

For short, type `d` instead of the long command by running this once per terminal:

    alias d=".venv/bin/python drone.py"

## 1. Read the drone

    d status

You get one line: the mode, whether the motors run, where it is, GPS satellites, battery, tilt.
Tested: `mode LOITER, motors off; east -179.5, north -19.9, height 0.0 m; GPS 10 satellites; battery 100 %`.

Learn: **mode** is the autopilot's current job. LOITER means "hold this spot". Everything
later in this guide is the autopilot changing mode, by your order or by its own decision.

## 2. Take off, hover, land

    d takeoff
    d watch 20
    d land

Watch the height settle at 2.5 m and the tilt stay near 0. Tested: hovered at 2.4 to 2.5 m.

Question: the battery falls about 5 % a minute while it hovers, and faster while it climbs.
How long could it hover from full? (`battery.py` works it out from the current the motors
draw; exercise 7 runs it down.)

## 3. Fly to a point

    d goto 100 0 30         east, north, height

Tested: from the take-off spot to east 150, height 40 took 68 s, about 5 m/s, and it stopped
within 2 m of the target.

Learn: you did not steer. You gave a position and the autopilot worked out the tilt and
thrust. Run `d watch 30` in a second terminal during the flight and see the tilt rise while
it moves and return to 0 when it stops.

Try: `d goto 100 0 5`. The promenade and sea wall are solid. What height clears them?

## 4. Fly a square

    d square 40 20          40 m sides, 20 m up

Tested: each side took 10 s; corners were reached within 2 m.

Question: the tool counts a corner as reached within 2 m. Open `drone.py`, find `near=2.0` in
the first line of the `goto` function, change it to `near=0.3`, and fly the square again. What changes, and why
would a real survey flight care?

## 5. Come home

    d goto 0 50 30
    d home
    d watch 60

The mode changes to RTL (return to launch). It flies back, descends, lands and stops its
motors. Tested from 20 m directly above home: landed and motors off in about 30 s.

Learn: RTL is the autopilot's standard answer to trouble. The next two drills trigger it, or
something like it, without you asking.

Setting to explore: `d get RTL_RETURN_ALT` shows the height it climbs to before returning.
Why would you want that higher than the tallest building on the way? (Changing it is not
yet tested here.)

## 6. Lose GPS

    d takeoff
    d goto -100 0 30
    d break gps
    d watch 25
    d fix gps

Tested: within 2 s the mode changed from LOITER to LAND and the drone started descending
at about 0.7 m/s. Without GPS it cannot hold its spot, so it drifted about 4 m in 20 s.
After `d fix gps` it went back to LOITER and held position.

Learn: this is a **failsafe**: the autopilot decided, alone, that it could no longer do its
job and chose the least bad option. Notice the status line still shows 10 satellites. The
receiver is fine; the autopilot has been told not to trust it.

Security angle: a drone that loses or is fed false GPS is a real attack (jamming and
spoofing). What would you want logged when this happens, and who should be told?

Note: PX4's documented command for this (`failure gps off`) had no effect on this install,
so `drone.py` uses a different method (the setting `EKF2_GPS_CTRL`). The reason is not yet
found.

## 7. Run the battery down

steer.py's battery starts part-empty when told to. With the drone on the ground:

    pkill -f '[Pp]ython[0-9.]* ([^ ]*/)?steer\.py'      stop the running steer.py
    BATTERY_START=0.18 .venv/bin/python steer.py &      start it again with 18 % left
    d takeoff
    d goto 100 0 30
    d watch 120

At 15 % the page warns; at 7 % the autopilot flies home by itself; at 5 % it lands where it
is. Add `BATTERY_FAST=5` before `.venv/bin/python` to drain five times faster. `d battery`
prints these steps. Afterwards fit a full pack: FIT A FULL BATTERY on the page with the
drone on the ground, or start steer.py again without `BATTERY_START`.

Tested on 14 Dec 2026 with the simulator's old battery: at 7 % the mode changed to RTL by
itself, and the drone flew home and landed. Not yet tested with steer.py's battery.

Learn: four settings decide this. Read them with `d get BAT_LOW_THR`, `d get BAT_CRIT_THR`,
`d get BAT_EMERGEN_THR` and `d get COM_LOW_BAT_ACT`. `run_gazebo_world.sh` sets them to 0.15, 0.07,
0.05 and 3 (3 means: return home at the critical level, land at once at the emergency level).
steer.py adds what PX4 has no setting for: a fast descent at 2 % and the motors stopping at 0 %.

Question: the drone was 280 m from home at 7 %. Would it always get back? What would you
change for a patrol over the sea?

## What is not here yet

- Wind: this simulator setup has no wind wired in.
- Motor and compass failures: the commands are accepted but did nothing on this install.

## Where the official explanations are

- Failsafes in simulation: https://docs.px4.io/v1.18/en/simulation/failsafes
- Flight modes and settings: https://docs.px4.io/v1.18/en/
