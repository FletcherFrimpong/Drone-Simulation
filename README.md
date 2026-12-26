# Drone simulator: Aberdeen beach

A PX4 autopilot flying a quadcopter in Gazebo, in a 1.4 km square 3D copy of Aberdeen beach built from open map
data. You fly it from a web page with the keyboard or a game controller.
Around that square, plain flat ground at sea level reaches 10 km from the centre, so in the page's "Real city" view
you can fly anywhere over Google's 3D Aberdeen in that range.

![The cockpit flying over Aberdeen's Beach Ballroom in the Real city view](docs/media/tour-preview.gif)

**Watch the tour:** [the beach tour at 4× speed (2 min 21 s)](https://github.com/FletcherFrimpong/aberdeen-drone-sim/releases/download/v1.0/aberdeen-drone-tour-4x.mp4)
or [the whole flight in real time (9 min 26 s)](https://github.com/FletcherFrimpong/aberdeen-drone-sim/releases/download/v1.0/aberdeen-drone-tour-full.mp4).
The page's tour pilot flies it, moving the on-screen sticks the way a person would: type `startTour()` in the
browser's console on the steering page, and any key or drag hands control back to you.

| Beach Ballroom | Codona's | Broad Hill |
| --- | --- | --- |
| ![Hovering over the Beach Ballroom](docs/media/beach-ballroom.jpg) | ![Passing Codona's big wheel](docs/media/codonas.jpg) | ![Over Broad Hill](docs/media/broad-hill.jpg) |

### How it works

![PX4 autopilot, Gazebo physics, the steer.py ground station, the browser cockpit and Google's 3D city](docs/media/how-it-works.jpg)

The pictures show the "Real city" view (3D city © Google). The cockpit's small aerial map is blanked out in them,
because that photo (Esri World Imagery) may only be used privately.

## Fly it

```sh
./run_gazebo_world.sh aberdeen          # the world and the autopilot (about 20 s to "Ready for takeoff")
./open_gazebo_window.sh                 # optional: Gazebo's own 3D window
.camvenv/bin/python camera_view.py      # the drone's camera and the chase view, on port 8090
.venv/bin/python steer.py               # the steering page: http://localhost:8091
./stop_sim.sh                           # stops everything; exits 1 and says so if something is still running
```

`camera_view.py` needs Homebrew's Gazebo libraries on its path first:
`eval "$(brew shellenv)"; export GZ_IP=127.0.0.1 DYLD_FALLBACK_LIBRARY_PATH=$HOMEBREW_PREFIX/lib`

The page has sound (rotors, wind, surf near the shore), made in the browser from the drone's readings. It starts at
your first click or key press; the SOUND button or the M key switches it off and on.

From a terminal instead of the page: `.venv/bin/python drone.py takeoff`, `drone.py goto EAST NORTH HEIGHT`,
`drone.py turn DEGREES`, `drone.py land`. Cross the area at 45 m or more and then come down: buildings are solid.

## Rebuild the world

```sh
.venv/bin/python build_real_world.py aberdeen_preview     # a trial copy; the live world is not touched
.camvenv/bin/python preview_world.py aberdeen_preview out_folder '[[x,y,z, look_x,look_y,look_z]]'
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
| `steer.py`, `steer_page.html`, `steer_page.js` | The steering page and the small web server behind it |
| `camera_view.py` | Serves the drone camera and a smooth chase camera as pictures |
| `drone.py` | Flying from the command line |
| `preview_world.py` | Renders pictures of a built world without starting the autopilot |
| `tests/` | Quick checks: `.venv/bin/python -m unittest discover tests`; lint with `uvx ruff check .` |

## Setting up on a new Mac

Made and tested on an Apple Silicon Mac (macOS, Homebrew in `/opt/homebrew`). Linux should work for the world builder
and steering page; the start scripts and the camera viewer have not been tried there.

1. PX4 v1.18.0: clone it into this folder (`git clone --branch v1.18.0 --recursive https://github.com/PX4/PX4-Autopilot.git`)
   and build `make px4_sitl` once (it is not kept in this repository). With OpenCV 5, PX4's optical-flow Gazebo plugin
   does not build: comment out `add_subdirectory(optical_flow)` in `src/modules/simulation/gz_plugins/CMakeLists.txt`.
2. Gazebo Harmonic and OpenCV from Homebrew: `gz-sim8`, `gz-transport13`, `gz-msgs10`, `opencv`.
3. `.venv` (world builder, steering): `uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt`,
   then `.venv/bin/python -m playwright install chromium`.
4. `.camvenv` (cameras): a virtual environment made with `--system-site-packages` from Homebrew's Python, so it can see
   Homebrew's `gz` and `cv2` modules. Nothing is installed into it with pip.

## Safety settings

The steering page needs three autopilot settings changed while it runs (`COM_RC_IN_MODE`, `NAV_DLL_ACT`,
`COM_RCL_EXCEPT`), which switch off "lost the pilot's controls" protection. `steer.py` remembers the old values and puts
them back when it closes, unless the drone is in the air. The autopilot keeps its settings between starts, so the start
script sets `NAV_DLL_ACT` and `COM_RCL_EXCEPT` afresh every time, and `steer.py` puts `COM_RC_IN_MODE` (and the two
landing settings its empty-battery landing uses) back to PX4's defaults when it connects to a drone on the ground.
`stop_all.sh` waits for `steer.py` to finish putting things back before it stops the autopilot. Do not copy these
settings to a real aircraft.

The page only answers requests from this computer (`localhost:8091`, and the camera on `localhost:8090`); other
websites cannot send it commands, read its readings or load the Google Maps key, and a browser that does not say where
a request comes from is refused the key. The key itself is in `.google_maps_key` (never committed). It has to reach the
browser, so in Google Cloud restrict it to the `http://localhost:8091/*` referrer and to the Maps JavaScript and Map
Tiles APIs, and set a budget alert.

## Data and what may be shared

| Data | From | Terms |
| --- | --- | --- |
| Building outlines, street names | © OpenStreetMap contributors | ODbL: share with credit |
| Extra outlines | Overture Maps buildings (including Microsoft ML Buildings) | ODbL: share with credit |
| Ground heights | Mapzen terrain tiles on AWS | Open, with credit to their sources: see [Tilezen's attribution list](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) |
| Aerial photo | Esri World Imagery | **Private use only. Do not publish the built world or pictures of it** |
| "Real city" view | Google Maps Platform (Photorealistic 3D Maps) | Your own API key, under Google's terms |

`.gitignore` keeps the aerial photo, the built world, downloads and any API key out of the repository. Nothing in this
repository comes from Google's or Esri's imagery. A few style notes in `places/aberdeen.json` (shop-front colours, which
buildings stand below street level) were written from looking at the area, including on Street View.

## Known limits

- The flat map in `geo.py` is exact to about 6 cm at the edge of this world; it drifts beyond a few kilometres
  (6 m at 7 km), so a whole-city world needs tiles, each with its own centre.
- Wall colours, storeys and windows come from the map's tags and the place file, so they are sensible guesses, not
  surveyed fact.
- The sea is flat painted ground. There is no wind or weather.
- Outside the 1.4 km square the ground is flat, at sea level, and nothing on it is solid: in the "Real city" view the
  drone flies through Google's buildings and hills there, and Gazebo's own camera shows plain green.
- The edge guard warns at 9.5 km from the centre and stops at 9.8 km; the autopilot's fence holds the drone at 9.9 km.

## Licence

The code is under the MIT licence (`LICENSE`). The map data it downloads keeps its own terms: see `NOTICE`.
