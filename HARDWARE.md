# From the simulator to a real drone

Two ways off the simulator, both software only. **Neither has been tried on a real aircraft**: there was no drone
to test on. Everything below is a plan plus code that passes unit tests, not a proven system. Fly it first over an
empty field, with a safety pilot holding a handset that can take over at any moment.

- **(a) A PX4 drone** (the same autopilot the simulator runs): `steer.py` talks to it over a telemetry radio or WiFi
  when you set `MAVLINK_URL`. Search areas, gotos, Land, Home and Hold work as in the simulator.
- **(b) A DJI drone** (most search and rescue fleets today): no live link. The cockpit exports the search as a DJI
  route file (WPML KMZ). You import it into DJI Pilot 2 and fly it from the DJI handset.

---

## (a) A PX4 drone: `MAVLINK_URL`

### What you need

| Part | Example | Why |
|---|---|---|
| A PX4 quadcopter | Holybro X500 V2 with a Pixhawk 6C, GPS, PX4 v1.15 or newer | the same airframe the simulator flies |
| A handset (RC) | any PX4-supported receiver | the safety pilot's override; required by law in practice |
| A telemetry radio pair | SiK / Holybro radio, 433 MHz (UK/EU) or 915 MHz (US) | the link from the drone to this Mac |
| A companion computer (optional, for finding people) | Raspberry Pi 5 or Jetson Orin Nano with a camera | runs the camera and the person detector on the drone |
| This Mac | with this repository | runs `steer.py` (the cockpit) and `picture.py` (TAK) |

PX4's own guides: [telemetry radios](https://docs.px4.io/main/en/telemetry/),
[companion computers](https://docs.px4.io/main/en/companion_computer/),
[safety settings and failsafes](https://docs.px4.io/main/en/config/safety.html),
[parameter reference](https://docs.px4.io/main/en/advanced_config/parameter_reference.html).

### Steps

1. **Build and set up the drone with QGroundControl**, the normal way: airframe, sensor calibration, radio, flight
   modes, and the failsafes below. Do a first hover in Position mode by hand.
2. **Set these yourself in QGroundControl.** In the simulator `steer.py` changes them on its own (and puts them back
   when it closes). On a real drone it **never changes a setting**. It prints what it would have changed and says so in
   the cockpit.
   - `COM_RC_IN_MODE`: this sets whether the cockpit's sticks (MAVLink `MANUAL_CONTROL`) are accepted at all. The
     simulator uses 1 (joystick only). On a real drone choose a mode that accepts both and keeps the handset in charge.
     Check the values in the parameter reference for your PX4 version. Without this, gotos, searches, Land, Home and
     Hold still work, but the keyboard sticks do not.
   - `NAV_DLL_ACT` (what to do if the data link is lost): the simulator turns it **off** (0). On a real drone, leave
     it on, usually Return.
   - `COM_RCL_EXCEPT` (which modes ignore loss of the handset): the simulator sets 7. On a real drone, keep PX4's default.
   - The battery failsafes (`BAT_LOW_THR`, `BAT_CRIT_THR`, `BAT_EMERGEN_THR`, `COM_LOW_BAT_ACT`) and a geofence of
     your own (`GF_ACTION`, a fence drawn in QGroundControl's Plan view).
   - `MAV_SYS_ID`: usually 1. If it is not 1, start `steer.py` with `MAVLINK_SYSID=<it>`.
3. **Connect the radio to this Mac**, then choose one of these:
   - a3. Serial straight into `steer.py`: `MAVLINK_URL=serial:/dev/tty.usbserial-XXXX:57600`. This needs `pyserial`
     in the Python that runs `steer.py`, which `.venv` does not have. Only one program can open a serial port, so
     QGroundControl cannot use the radio at the same time.
   - a3'. **Better:** let [mavlink-router](https://github.com/mavlink-router/mavlink-router) or MAVProxy own the
     radio and pass it to UDP 14550 for QGroundControl and 14551 for the cockpit. Then use
     `MAVLINK_URL=udpin:0.0.0.0:14551`. QGroundControl stays open beside the cockpit, which is what you want.
   - Over WiFi from a companion computer running mavlink-router: `MAVLINK_URL=udpin:0.0.0.0:14551`, or `udpout:<pi>:14551`.
4. **Start the cockpit** (the simulator stays off):
   ```sh
   MAVLINK_URL=udpin:0.0.0.0:14551 .venv/bin/python steer.py
   ```
   `GET http://127.0.0.1:8091/status` now has `"real": true, "hardware": "REAL DRONE"`, and its `text` starts with
   `REAL DRONE ·`. A misspelt `MAVLINK_URL` stops `steer.py` at start-up. It never quietly falls back to the simulator.
5. **Set `place.txt` to where you are flying.** The ground-clearance checks for gotos and searches (`goto_refusal`,
   `path_refusal`) use that place's ground heights. A goto more than 9.5 km from the place's centre is refused.
   These checks know only the ground, not trees, masts or buildings. They are not obstacle avoidance.
6. **The camera and detector (not built).** In the simulator, `detector.py` reads frames from Gazebo
   (`gz.transport`, the `camera_topic` in `fleet.py`) and the drone's pose from the cockpit. On a real drone the
   frame grabber would read a real camera instead. That means OpenCV or GStreamer on the companion computer, with the
   pose from the same MAVLink stream (`GLOBAL_POSITION_INT`, `ATTITUDE`, and the gimbal's angle). The detector part
   (`/detections`, YOLO) and everything downstream (`finds.py`, TAK markers) would not change. This is the next piece
   of work. Nothing in this round does it.

### Every `steer.py` feature that relies on the simulator, and what happens with `MAVLINK_URL`

| Feature (where) | In the simulator | With a real drone |
|---|---|---|
| The link (`ground_station`) | `udpout:127.0.0.1:<gcs_port>` | `MAVLINK_URL` (`hardware.connect`) |
| System id (`SYS`) | PX4 instance + 1 | `MAVLINK_SYSID` if set, else the same |
| Take off, Land, Home, Hold (`command`) | `px4-commander` programs | MAVLink: arm + `NAV_TAKEOFF`, `NAV_LAND`, `NAV_RETURN_TO_LAUNCH`, `DO_SET_MODE` Hold. The autopilot's answer shows as the cockpit's last line |
| Take control with the sticks (`take_control`) | `px4-param` then `px4-commander mode posctl` | `DO_SET_MODE` Position. Settings not changed (see step 2) |
| Page closed, so hold (`ground_station`) | `px4-commander mode auto:loiter` | `DO_SET_MODE` Hold |
| Borrowed settings and putting them back (`borrow`, `give_back`, `put_back`) | `px4-param set/show` | refused and printed once. Nothing to put back |
| Settings reset at start (`COM_RC_IN_MODE`, `MPC_LAND_RC_HELP`, `MPC_LAND_SPEED`) | `px4-param reset` | never run |
| Which battery (`SIM_BAT_DRAIN` check) | `px4-param show` | never asked. Always the drone's own battery |
| Simulated battery (`battery.py`, `pack.send`) | drains and reports a 5000 mAh pack | **never runs**. `battery` comes from the autopilot's `SYS_STATUS`. `battery_min/v/a` are null |
| Battery guard (forced landing, sinking, motors cut by `px4-commander disarm -f`) | `battery_guard` | off (`ours` is False). The autopilot's own battery failsafe acts. A force-disarm is refused outright |
| Fit a fresh battery (`/cmd battery`) | swaps `battery.py`'s pack | refused (409) |
| Map fence (`FENCE_CORNERS`, a square 9.9 km each way from the world's centre) | sent with the mission protocol | **not sent**. Use your own geofence (step 2) |
| Map edge (`keep_inside`, "EDGE OF THE MAP" alarm) | sticks stop at the edge of the Gazebo ground | off |
| Goto and search ground checks (`goto_refusal`, `path_refusal`, `clearance`) | the built world's ground | the same place's ground heights (step 5) |
| Change place (`POST /place`) | restarts the simulator elsewhere | refused with a message |
| Camera picture and detector (`detector.py`, `eye.py`, `video.py`) | Gazebo camera topic | not connected (step 6) |
| People in the world (`people.py`, `people_spawn.py`) | simulated people | not applicable |
| Google 3D cockpit view | works anywhere with a key | works, drawn at the real drone's position |
| TAK (`picture.py`), searches (`search_run.py`), finds | read `/status` and send gotos | unchanged (they only use the cockpit) |

Untested: whether a real PX4 accepts each command over a real radio. This includes the order arm then take off, and
the take-off height PX4 picks for `NaN`, which is `MIS_TAKEOFF_ALT`. The unit tests only prove which messages
`steer.py` would send, and that it never touches the simulator's tools.

---

## (b) A DJI drone: a WPML route file

DJI's live SDKs are not used. Instead, the cockpit writes the search as a **WPML** route (a `.kmz`): DJI's open
route format, read by DJI Pilot 2 and FlightHub 2. It follows the
[WPML overview](https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/overview.html),
[template.kml](https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/template-kml.html),
[waylines.wpml](https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/waylines-wpml.html),
[common elements](https://developer.dji.com/doc/cloud-api-tutorial/en/api-reference/dji-wpml/common-element.html), and the
[drone and camera numbers](https://developer.dji.com/doc/cloud-api-tutorial/en/overview/product-support.html)
(Cloud API v1.23, read 27 Dec 2026).

1. Plan a search as usual (an iTAK shape named `SEARCH [h]`) so that it shows in the cockpit. It does not need to be
   approved or flown in the simulator.
2. Download it:
   ```sh
   curl -o search.kmz http://127.0.0.1:8091/search/export.kmz      # the route, for DJI Pilot 2
   curl -o area.kml   http://127.0.0.1:8091/search/area.kml        # the area alone, as a KML polygon
   ```
   (or `wpml.kmz(plan["waypoints"], height_m)` and `wpml.area_kml(polygon)` from Python). You get 404 if there is
   no search yet. You get 409, with the reason, if the route cannot be written (for example, fewer than two waypoints).
3. Copy `search.kmz` to the DJI handset (USB cable or microSD). In DJI Pilot 2, open the route library and use its
   import button. The file name becomes the route name. Menu names vary between Pilot 2 versions. This step was
   **not tried**: there was no DJI handset here.
4. On Pilot 2's map, check the route, the height, the return-home height and the camera before flying. Change anything
   there: Pilot 2 then saves its own copy.

What the route contains (`wpml.py`; each is a default you can change in Pilot 2):

- Drone: **Mavic 3 Thermal** (`droneEnumValue` 77, sub-type 1, camera 67). It records both the colour and the
  heat camera. The other choices are `m3e`, `m30` and `m30t`
  (`wpml.kmz(..., drone="m30t")`).
- A waypoint route through the plan's waypoints in order. Heights are **relative to the take-off point**, as the
  cockpit's height is. Waypoints closer than 2 m are dropped, because DJI skips them anyway.
- **6 m/s**, nose along the route, stopping at each corner.
- Camera **45° down** (the angle the plan's line spacing is worked out for). **Video** from the first waypoint to
  the last, or `capture="photo", photo_every_m=20` for a photo every 20 m.
- Climb to 20 m before heading to the first waypoint. Fly home at the end. Fly home if the handset's signal is lost.
  The return-home height is the search height, or 50 m if that is higher. Check it clears everything in the area.

`area.kml` is a plain KML polygon (counter-clockwise, longitude first). Map programs read it, and Pilot 2 can import
a KML area for its own mapping missions. That import is also unverified here.

Checked by tests: the XML parses, the namespaces are right, the required elements are present, coordinates are in
longitude-then-latitude order, waypoint numbers run from 0 without gaps, and the KMZ has the layout above.
**Untested**: that Pilot 2 accepts the file, and how a real aircraft flies it.

---

## (c) The law: short notes, **not legal advice**

Rules change, and they depend on the drone, the place and who is flying. Read the official pages and ask the
regulator or a qualified adviser before any real flight. A simulator says nothing about whether a flight is legal.

**United Kingdom (CAA)**
- Every operator and remote pilot registers ([CAA drone registration](https://register-drones.caa.co.uk/)).
  Hobby and simple flights fall in the Open category: within sight, no higher than 120 m, away from people.
- Search flights usually need more than that. Examples are flying beyond sight, at night over people, or near
  crowds. These are the **Specific category**, which needs an **operational authorisation from the CAA** before
  flying, through PDRA01 or a UK SORA risk assessment
  ([Specific category overview](https://www.caa.co.uk/drones/specific-category/specific-category-overview/),
  [PDRA01](https://www.caa.co.uk/drones/specific-category/pdra01-operational-authorisation/pdra01-overview/)).
- Volunteer search and rescue teams fly under the same civil rules. Their drone flights must be authorised like
  any other operator's. Police and other state operators work under different arrangements: check with the CAA.
- If an emergency response is under way where you are flying, a drone must stop at once, unless the emergency
  services in charge have explicitly approved it
  ([CAA guidance, GM1 UAS.SPEC.060(3)(e)](https://regulatorylibrary.caa.co.uk/2019-947/Content/AMC-GM/GM1%20UAS%20OPEN%20060%203%20and%20GM1.htm)).

**United States (FAA)**
- Non-hobby flights fall under **14 CFR Part 107** ([eCFR text](https://www.ecfr.gov/current/title-14/chapter-I/subchapter-F/part-107),
  [FAA Part 107 page](https://www.faa.gov/uas/commercial_operators)). It requires a Remote Pilot Certificate, a
  registered drone with Remote ID, visual line of sight, and no flying above 400 ft. Flights beyond sight or over
  people need a waiver.
- Public-safety agencies can fly under Part 107, or as public aircraft with a Certificate of Waiver or Authorization
  (COA). An emergency (a Special Governmental Interest approval) can get fast-tracked airspace access
  ([FAA public safety and government](https://www.faa.gov/uas/public_safety_gov),
  [FAA emergency situations](https://www.faa.gov/uas/advanced_operations/emergency_situations)).
  The FAA pages refused an automated download on 27 Dec 2026, so open them in a browser to confirm their current
  wording.
