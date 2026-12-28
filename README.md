# Drone Simulation: fly anywhere, search with several drones

A PX4 autopilot flying quadcopters over Google's photo-real 3D cities. You fly one from a web page with the keyboard
or a game controller, or run several at once from a command view: draw a search area, the drones share it between
them, their cameras look for people, and your team follows it all live on their phones in iTAK or ATAK.

It began as one drone over Aberdeen beach, and Aberdeen is still the place it starts in. The cockpit's place picker
moves the whole simulator to any other city.

![The command view during a three-drone search of a park in Tokyo](docs/media/command-view.jpg)

Above: the command view (`http://localhost:8091/command`) with three simulated drones searching a park, each flying
its own strip, and the selected drone's camera view on the right. Satellite map and 3D city © Google.

![One drone's cockpit during the same search](docs/media/cockpit-search.jpg)

One drone's cockpit during the same search: the strip it is flying, how much is covered, and the finds waiting to be
checked. 3D city and small map © Google.

## The cockpit

Everything you see in the cockpit comes from Google: the 3D city in both views (**Drone**, following from just behind,
and **Camera**, what the drone's own camera sees) and the satellite map in the corner. Gazebo runs unseen underneath,
for the physics: a 1.4 km square copy of the place with solid buildings, built from open map data, and the real
ground heights out to 10 km, so you can fly anywhere in that range.

![The cockpit flying over Aberdeen's Beach Ballroom](docs/media/tour-preview.gif)

**Watch the tour:** [the beach tour at 4× speed (2 min 21 s)](https://github.com/FletcherFrimpong/Drone-Simulation/releases/download/v1.0/aberdeen-drone-tour-4x.mp4)
or [the whole flight in real time (9 min 26 s)](https://github.com/FletcherFrimpong/Drone-Simulation/releases/download/v1.0/aberdeen-drone-tour-full.mp4).
The page's tour pilot flies it, moving the on-screen sticks the way a person would: type `startTour()` in the
browser's console on the steering page, and any key or drag hands control back to you.

| Beach Ballroom | Codona's | Broad Hill |
| --- | --- | --- |
| ![Hovering over the Beach Ballroom](docs/media/beach-ballroom.jpg) | ![Passing Codona's big wheel](docs/media/codonas.jpg) | ![Over Broad Hill](docs/media/broad-hill.jpg) |

### How it works

![PX4 autopilot, Gazebo physics, the steer.py ground station, the browser cockpit and Google's 3D city](docs/media/how-it-works.jpg)

3D city © Google. These pictures were taken before the small map in the corner became Google's satellite map: it is
blanked out in them, because the photo it showed then (Esri World Imagery) may only be used privately.

## Fly it

```sh
./start_all.sh                          # the autopilot, Gazebo and the cockpit (about a minute), then open:
                                        #   http://localhost:8091
./stop_all.sh                           # stops everything
```

Or one at a time:

```sh
./run_gazebo_world.sh aberdeen          # the world and the autopilot (about 20 s to "Ready for takeoff")
.venv/bin/python steer.py               # the cockpit: http://localhost:8091
./open_gazebo_window.sh                 # optional, for checking the built world itself: Gazebo's own window
./stop_sim.sh                           # stops the simulator; exits 1 and says so if something is still running
```

The cockpit needs a Google Maps key (see [Safety settings](#safety-settings)); without one it says so and shows no
picture. V switches between the Drone and Camera views; click the small map to zoom it.

The cockpit's own pictures never come from Gazebo. When the video tools are installed (see setting up), the simulated
X500 also carries a camera that Gazebo renders for the person detector and for the team's video; without them it flies
the plain X500 and everything else still works. The propellers are drawn as see-through motion-blur discs while the
motors run, as a camera sees blades turning 100 times a second.

**Another place.** Open the place picker in the cockpit, choose a city from the list or search for anywhere else, and
the simulator builds that place (a minute or two the first time) and restarts there (`switch_place.py`).

The page has sound (rotors, wind, surf near the shore), made in the browser from the drone's readings. It starts at
your first click or key press; the SOUND button or the M key switches it off and on.

From a terminal instead of the page: `.venv/bin/python drone.py takeoff`, `drone.py goto EAST NORTH HEIGHT`,
`drone.py turn DEGREES`, `drone.py land`. Cross the area at 45 m or more and then come down: buildings are solid.

## Search with several drones

```sh
DRONES=3 ./start_all.sh                 # three drones; or press "+ Drone" in the command view to add one while running
                                        #   the command view: http://localhost:8091/command
```

- **Draw a search.** Press Draw search, click the corners of the area, choose the drones. The area is split into
  strips, one per drone, each flown as a lawnmower pattern sized so the camera sees all of it (`search_plan.py`).
- **Finds.** A person detector (`detector.py`, a small YOLO model run with ONNX Runtime) looks at every drone's camera
  picture. A possible person becomes a numbered find with its picture. Confirm it, call it a false alarm, or send the
  drone back to circle it, from the Finds list or by typing `confirm 2`, `false 2` or `look 2` in the team chat. The
  same words work from a phone. `MODEL=x500_thermal ./start_all.sh` adds a thermal camera for woodland (`thermal.py`).
- **Staying safe.** Drones about to come too close are held apart (`separation.py`). No-fly zones drawn on the map are
  refused by every drone (`nofly.py`). The weather panel gives a Go or Hold call from live weather at the search area
  (`weather.py`). When a drone leaves its strip early on a low battery, an idle one takes over (`relief.py`).
- **Records.** Every request to a drone, who made it and what came of it goes in an audit log (`audit.py`), and each
  flight gets a record (`flightlog.py`). The search can be exported for other mapping tools (`export.py`).
- **Training.** `TRAINING.md` is a find-the-hidden-person session for search teams, with scoring; `EXERCISES.md` is
  seven short drills on how an autopilot behaves; `scenarios/` has ready-made searches.

The person detector has its own Python environment and model file, neither kept here: see the top of `detector.py`
and `requirements-detector.txt`. Without it everything else still runs; the Finds list says the detector is off.

`HARDWARE.md` describes two ways to point the same cockpit at a real PX4 drone. Neither has been tried on a real
aircraft.

## Share the flight with your team (iTAK, ATAK)

`picture.py` shares the drone, live, with TAK apps: iTAK on iPhone, ATAK on Android and WinTAK on Windows, the free
apps search-and-rescue and other teams use for a shared map. Once a second it sends the drone to every connected app as
a Cursor-on-Target (CoT) event: position, height, heading, speed, flight mode and battery, under one fixed ID, and it
goes grey on the phones 10 s after it stops reporting. It is also a small hub: each phone's own position and the
markers its user drops are passed on to the rest of the team, so everyone sees each other and the drone on one map.

```sh
.venv/bin/python tak_certs.py Kwaw      # once per person: makes certs/packages/Kwaw_iTAK.zip
.venv/bin/python picture.py --lan       # phones on this Wi-Fi join, encrypted, on port 8089
```

Send each person their zip (AirDrop it to an iPhone), and open it in iTAK, which sets up the server from it: nobody
types a username or password. iTAK's own "add server" screen always signs up for a certificate over an encrypted link,
so a plain unencrypted server does not work with it.

- **Certificates:** `tak_certs.py` makes the team's own certificate authority, this computer's server certificate and
  one certificate per person, all in `certs/` (never committed: `certs/ca.key` is the key to the whole team). Only a
  phone with a certificate from that authority can connect. To cut off a lost phone, add its name to
  `certs/revoked.txt`.
- **The connection file** follows the layout OpenTAKServer uses for iTAK: `config.pref`, `<name>.p12` and
  `truststore-root.p12`, in the older 3DES/SHA-1 `.p12` encryption iOS imports reliably. It holds that person's
  private key: send it only to them.
- **Heights:** the autopilot reports height above sea level; TAK wants height above the WGS84 ellipsoid, so the geoid
  height in `places/aberdeen.json` (50.3 m at Aberdeen beach) is added.
- **Who sees what:** without `--lan`, only this computer can connect (plain TCP on `127.0.0.1:8088`). Everyone on the
  map is listed at `http://127.0.0.1:8092/entities`, also only on this computer. A phone cannot send reports pretending
  to be the drone.
- **Limits:** phones must be on the same network as this computer. For a team on mobile data, port 8089 has to be
  reachable from the internet, or run a TAK server (for example OpenTAKServer) on a small cloud machine. Live positions
  of people are personal data: tell the team what is shared and keep it only as long as needed.

Beyond positions, the hub shares the whole search with the phones:

- **Easier sign-up.** One QR scan signs a phone up with its own certificate (`tak_enroll.py`, port 8446: see
  `ENROLL.md`), and a "scan to watch" link lets a newcomer join as a viewer (`tak_join.py`, port 8097).
- **Tasking from a phone.** With `picture.py --lan --tasking`, people named in `certs/taskers.txt` can drop a marker
  named `GOTO`, or send the drone a chat line (`goto me`, `hold`, `land`, `rtl`), and draw a search area. Every task is
  checked against the safety rules and answered in chat (`tak_tasking.py`). `certs/roles.txt` says who may ask and who
  may approve a search (`roles.py`).
- **Searches and finds.** The planned lines and the area covered so far show on every phone (`tak_search.py`). Each
  find arrives as a marker with its picture (`tak_packages.py`, port 8443).
- **Chat and alerts.** The command view's chat reaches the team or one person directly, and Alert all sends an
  emergency to every phone.
- **Video.** The drone's marker carries a live video stream on port 8554: the simulator's camera (`video.py`) or the
  same view drawn from open map data (`open_stream.py`). Google's 3D city is never recorded or sent on; `eye.py` lets
  a phone draw it for itself in its own browser on port 8093.

## Rebuild the world

```sh
.venv/bin/python build_real_world.py aberdeen_preview     # a trial copy; the live world is not touched
.venv/bin/python build_real_world.py aberdeen             # the real one; restart the simulator to see it
```

On the same machine with the same fonts, the same inputs always give the same files, byte for byte. Signs use
macOS's Helvetica; elsewhere the build warns and uses Pillow's font, so signs differ. Downloads are kept in `cache/`.
Extra outlines come from `cache/overture_buildings.geojson`; if it is missing the build says how to download it with
`overturemaps`, or add `--no-traced`.
Another place: add `places/<name>.json` with at least a `centre`, or give a latitude and longitude on the command line.

## What is where

| File | What it does |
| --- | --- |
| `places/aberdeen.json` | Everything particular to Aberdeen: centre, street styles, shop fronts, sign colours, known heights |
| `geo.py` | Latitude and longitude to metres from the centre and back (WGS84). Every program uses this one |
| `build_real_world.py` | Downloads ground, aerial photo and outlines; writes the Gazebo model and world |
| `buildings.py` | Turns outlines and their map tags into walls, roofs and signs |
| `steer.py`, `steer_page.html`, `steer_page.js` | The cockpit page and the small web server behind it |
| `make_drone_model.py` | Builds the X500 drawn in Google's 3D map from PX4's own meshes, parked and with blurred propellers |
| `picture.py` | Shares the drone and the team's positions with TAK apps (iTAK, ATAK, WinTAK) |
| `tak_certs.py` | The team's certificates and each person's iTAK connection file |
| `drone.py` | Flying from the command line |
| `command.py`, `command.html`, `command.js`, `*_layer.js` | The command view: every drone, the team, searches, finds and the event log on one screen |
| `search_plan.py`, `search_run.py` | Planning a search area into strips and flying them |
| `detector.py`, `finds.py`, `tak_finds.py`, `thermal.py` | Spotting people in the camera pictures and sharing the finds |
| `separation.py`, `nofly.py`, `weather.py`, `relief.py` | Keeping drones apart, no-fly zones, the weather call, handing over a strip |
| `tak_enroll.py`, `tak_join.py` | Signing a phone up with one QR scan (`ENROLL.md`), and watch-only links |
| `audit.py`, `flightlog.py`, `export.py` | The audit log, flight records and exports |
| `switch_place.py`, `places/cities.json` | Moving the simulator to another city from the cockpit's place picker |
| `people.py`, `sim_models/people/` | The people placed in the world for the cameras to find |
| `verify.sh`, `verify_live.py` | One command that runs the tests and lint and, with `--live`, opens both pages in a browser and saves screenshots |
| `tests/` | Quick checks: `.venv/bin/python -m unittest discover tests`; lint with `uvx ruff check .` |

## Setting up on a new Mac

Made and tested on an Apple Silicon Mac (macOS, Homebrew in `/opt/homebrew`). Linux should work for the world builder
and the cockpit; the start scripts have not been tried there.

1. PX4 v1.18.0: clone it into this folder (`git clone --branch v1.18.0 --recursive https://github.com/PX4/PX4-Autopilot.git`)
   and build `make px4_sitl` once (it is not kept in this repository). With OpenCV 5, PX4's optical-flow Gazebo plugin
   does not build: comment out `add_subdirectory(optical_flow)` in `src/modules/simulation/gz_plugins/CMakeLists.txt`.
2. Gazebo Harmonic from Homebrew: `gz-sim8`.
3. `.venv` (world builder, cockpit, team sharing): `uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt`,
   then `.venv/bin/python -m playwright install chromium`.
4. Optional, for the drone's camera, video and person detector: `brew install ffmpeg mediamtx`, the camera
   environment `.camvenv`, a Python that can see Gazebo's message tools (see the top of `video.py`), and the detector's `.detvenv` and model
   (`requirements-detector.txt` and the top of `detector.py`).

## Safety settings

The steering page needs three autopilot settings changed while it runs (`COM_RC_IN_MODE`, `NAV_DLL_ACT`,
`COM_RCL_EXCEPT`), which switch off "lost the pilot's controls" protection. `steer.py` remembers the old values and puts
them back when it closes, unless the drone is in the air. The autopilot keeps its settings between starts, so the start
script sets `NAV_DLL_ACT` and `COM_RCL_EXCEPT` afresh every time, and `steer.py` puts `COM_RC_IN_MODE` (and the two
landing settings its empty-battery landing uses) back to PX4's defaults when it connects to a drone on the ground.
`stop_all.sh` waits for `steer.py` to finish putting things back before it stops the autopilot. Do not copy these
settings to a real aircraft.

The cockpit only answers requests from this computer (`localhost:8091`); other websites cannot send it commands, read its readings or load the Google Maps key, and a browser that does not say where
a request comes from is refused the key. The key itself is in `.google_maps_key` (never committed). It has to reach the
browser, so in Google Cloud restrict it to the `http://localhost:8091/*` referrer and to the Maps JavaScript and Map
Tiles APIs, and set a budget alert.

| Port | What | Who can reach it |
| --- | --- | --- |
| 8091 | The cockpit | This computer |
| 8092 | `picture.py`'s list of everyone on the map | This computer |
| 8088 | `picture.py`, plain TCP | This computer |
| 8089 | `picture.py`, encrypted, for phones (`--lan`) | Phones with a team certificate, on the same network |
| 8101 and up | The cockpits of drones 2, 3 and so on | This computer |
| 8093 | `eye.py`, the drone's view for a phone's browser | The same network; it shows, it cannot fly |
| 8094 | `detector.py`'s latest detections | This computer |
| 8443 | Find pictures for the phones | Phones with a team certificate |
| 8446 | One-scan sign-up (`tak_enroll.py`) | The same network, with a one-time invitation |
| 8097 | Scan-to-watch links (`tak_join.py`) | The same network, with a one-time link |
| 8554 | The drone's video (mediamtx) | The same network |

## Data and what may be shared

| Data | From | Terms |
| --- | --- | --- |
| Building outlines, street names | © OpenStreetMap contributors | ODbL: share with credit |
| Extra outlines | Overture Maps buildings (including Microsoft ML Buildings) | ODbL: share with credit |
| Ground heights | Mapzen terrain tiles on AWS | Open, with credit to their sources: see [Tilezen's attribution list](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) |
| Aerial photo (Gazebo's ground, unseen in the cockpit) | Esri World Imagery | **Private use only. Do not publish the built world or pictures of it** |
| The cockpit's 3D city and small map | Google Maps Platform (Photorealistic 3D Maps, satellite map) | Your own API key, under Google's terms |

`.gitignore` keeps the aerial photo, the built world, downloads and any API key out of the repository. Nothing in this
repository comes from Google's or Esri's imagery. A few style notes in `places/aberdeen.json` (shop-front colours, which
buildings stand below street level) were written from looking at the area, including on Street View.

## Known limits

- The flat map in `geo.py` is exact to about 6 cm at the edge of this world; it drifts beyond a few kilometres
  (6 m at 7 km), so a whole-city world needs tiles, each with its own centre.
- Wall colours, storeys and windows come from the map's tags and the place file, so they are sensible guesses, not
  surveyed fact.
- The sea is flat painted ground. The simulated air is still: the weather panel reports the real weather at the
  place but does not blow the drones about.
- The multi-drone search, finds and team sharing have been run in the simulator only, with up to four drones on one
  Mac.
- Google's free tier has a daily allowance for the 3D view. When it runs out the command view says so on each camera
  panel and shows the open map view for the first drone instead; the cockpit's 3D view stays empty until it resets.
- Outside the 1.4 km square nothing on the ground is solid: the drone flies through Google's buildings there.
- The cockpit needs the internet and a Google Maps key to show anything; Google bills per map load (one person flying
  normally stays within the free monthly allowance).
- Google's map can't animate parts of a model, so the propeller blur is a still picture. Swapping between turned
  versions to show it spinning made the drone vanish in about half the frames, so it was left out.
- The edge guard warns at 9.5 km from the centre and stops at 9.8 km; the autopilot's fence holds the drone at 9.9 km.

## Licence

The code is under the MIT licence (`LICENSE`). The map data it downloads keeps its own terms: see `NOTICE`.
