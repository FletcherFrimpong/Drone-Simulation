# Training: find the hidden person

For volunteer search-and-rescue teams and student UAS-challenge teams. A trainer hides one or more people in the
simulated city, gives the team a short brief (who is missing, where they were last seen, roughly where to look) and a
time limit. The team flies the drones, searches, and reports what it finds. Afterwards one command scores the
exercise and prints a debrief, and another replays what happened, minute by minute.

Type every command from the `robotics101` folder.

## Run an exercise, start to finish

| Step | Who | Command |
| --- | --- | --- |
| 1. Start the simulator, cockpit and TAK hub | trainer | `./start_all.sh`, then open http://localhost:8091 |
| 2. See the scenarios | trainer | `.venv/bin/python exercise.py list` |
| 3. Hide the people, start the clock, print the brief | trainer | `.venv/bin/python exercise.py start tokyo_missing_pair` |
| 4. Put the hidden people into the simulator | trainer | `.venv/bin/python people_spawn.py tokyo --scenario tokyo_missing_pair` |
| 5. Search | team | draw a shape named `SEARCH 30` in iTAK; the cockpit approves it; watch the finds appear |
| 6. Report finds | team | in iTAK chat: `confirm 3` (it's a person) or `false 3` (it isn't) |
| 7. Score and debrief | trainer | `.venv/bin/python exercise.py score` |
| 8. Replay the timeline | everyone | `.venv/bin/python exercise.py replay exercise_<time>.json` |
| 9. Bring back the everyday people | trainer | `.venv/bin/python people_spawn.py tokyo` |

Notes on the steps:

- **Step 3** prints the brief to read out (or copy into chat), and the step 4 command. It never starts, stops or
  commands the simulator or a drone. It records the exercise in `exercise_<time>.json`: the scenario, the start time
  and where the people are hidden. **Don't show that file to the team.** It is never committed.
- A scenario is set in one place. If the simulator is flying somewhere else, step 3 says so: switch places first,
  using the cockpit's place picker. Tokyo is built now. Aberdeen needs its world built first.
- **Step 4** replaces the place's everyday people with the scenario's people. `start_all.sh` puts the everyday people
  back every time the simulator starts, so run step 4 again after any restart.
- **Step 7** can be run as often as you like, during the exercise or after it. Every score is added to the exercise's
  file. It reads the finds from the TAK hub (`GET 127.0.0.1:8092/finds`), the searches from `searches.log`, and
  `audit.log` if there is one. Options:
  - `--since 14:05`: count from another time (also accepts an ISO time or seconds since 1970).
  - `--exercise exercise_<time>.json`: score an earlier exercise.
  - `--finds saved.json`: use a saved copy of the finds, for example when the hub is no longer running.
- **Step 8** works from the copies that `score` kept, so a replay still works after the logs have moved on. Add
  `--logs` to read the logs as they are now.

## How it is scored

- **Found:** a person counts as found when a find **confirmed** by the team is within **10 m** of where they are
  hidden, and the drone first saw it before the time limit. The clock for each person runs from the start to the
  moment the drone first saw that find.
- **Points:** each person found earns `found` points (default 100), less `per_minute` (default 1) for every minute it
  took, and never less than nothing.
- **False alarm:** a confirmed find with nobody hidden within 10 m loses `false_alarm` points (default 25).
- **Dismissed:** a real person whom the team called a false alarm, and who was never confirmed later, loses
  `dismissed` points (default 50). Telling a real casualty "it's nothing" is the worst mistake in the debrief.
- **Coverage:** the chance that the searches would have shown a person in the given area (POD), from 0 to 1, earns up
  to `coverage` points (default 50).
  - Each search's POD comes from its height, its line spacing and how much of it was flown (`pod.py`). Without
    `pod.py`, it uses the textbook sweep-width estimate.
  - Searches are combined by how much of the given area each one overlapped.
- **Also listed:** finds that were spotted but never confirmed or rejected, clues (bags and umbrellas), and duplicate
  confirmations of the same person. None of these change the score.
- **Older finds:** finds first seen before the start are left out. The hub remembers confirmed finds for an hour, so
  finds from an earlier exercise could otherwise score.

Each scenario can change the weights in its `scoring` section.

## Scenarios

Each scenario is one file in `scenarios/<name>.json`:

```json
{"place": "tokyo", "title": "Lost walker", "time_limit_min": 20,
 "brief": {"last_seen": {"lat": 35.68006, "lon": 139.759},
           "description": "Man, about 75, light grey T-shirt and blue jeans; may be lying down",
           "area": [[35.68015, 139.75723], [35.68015, 139.76033], [35.68195, 139.76033], [35.68195, 139.75723]]},
 "people": {"seed": "walker-1", "count": 1, "inside_area": true},
 "scoring": {"found": 100, "per_minute": 2, "false_alarm": 25, "dismissed": 50, "coverage": 30}}
```

- **people:** choose one of two forms.
  - `seed` and `count`: `people.py` chooses the spots the same way it chooses the everyday people. They are on
    open, level ground 60–250 m from take-off, clear of buildings, water and trees. The same seed always gives the
    same spots. `inside_area: true` keeps them inside the brief's area.
  - `spots`: you place each person yourself, as `{"lat", "lon", "kind", "pose", "yaw"}`. `kind`, `pose` and `yaw`
    are optional. `kind` is a folder in `sim_models/people`. `pose` is `standing`, `sitting` or `lying`.
- **Order of the people:** the first chosen person always lies down (the casualty), the second stands, and so on
  (see `people.KINDS`). Write the description to match the people in the scenario.
- **Clothing:** the models' clothes are fixed. `standing_person` wears a light T-shirt and blue jeans,
  `casual_female` a light grey top and blue trousers, `rescue_randy_sitting` dull grey.
- **Checking:** `exercise.py list` and `exercise.py start` check a scenario and list everything wrong with it at once.
  `start` refuses if fewer people fit than asked for.

Shipped: `tokyo_lost_walker` (1 person, 20 min), `tokyo_missing_pair` (2, 30 min), `tokyo_school_group` (4, 45 min,
no direction known), `aberdeen_links_casualty` (2 placed by hand, 20 min).

## What the simulator does NOT model (sim-to-real limits)

A good score here does not mean a team will find people in the real world. Say so in every debrief.

- **The camera:** the pictures are clean renders from Gazebo. There is no motion blur, sensor noise, video
  compression, rain on the lens, glare, haze or rolling shutter. The camera is 640 × 360, 68.8° across, fixed 45° below
  the nose, with no gimbal and no zoom.
- **The people:** they are four static 3D models. They never move, wave, hide, shelter or wear the colours you
  describe, and nobody else (walkers, cyclists, animals) is around to confuse the team.
  - They only stand on open, level ground, never under trees, in bushes, in buildings or in water, where real missing
    people are often found.
  - The detector was trained on real photographs, so it behaves differently on rendered models.
- **The weather and light:** there is no wind, gusts, rain, snow, fog or night, and the lighting is fixed. The drones
  fly in still air.
- **Thermal:** there is no thermal camera. The rescue model's thermal plugin was removed, so it gives off no heat.
- **The radio:** the drone, cockpit and TAK links all run on one computer. There is no radio range, interference,
  dropped video, latency or lost link from terrain or buildings, apart from what the autopilot itself simulates.
- **GPS, battery and the drone:** GPS is the autopilot's simulated GPS, which is good everywhere: no multipath near
  buildings, no jamming. The battery is a simple model in `steer.py`. Motors never fail.
- **The ground:** heights come from a 50 m grid and the built mesh. Small dips, walls, fences and kerbs are missing,
  and outside the built 1.4 km square the ground is flat.
- **What it does teach:** planning and splitting a search area, radio and chat discipline, confirming before
  reporting, managing the time limit and battery, and handing over between crew members.

## Licences

- **This repository:** it has no licence file yet. Until its owner adds one, all rights are reserved: ask the owner
  before copying or sharing it.
- **The people models** (`sim_models/people/SOURCES.md`):
  - `standing_person`, `casual_female` and `rescue_randy_sitting` are CC0 1.0 (public domain).
  - `male_visitor_on_phone` is CC BY 4.0: credit "MaleVisitorOnPhone by Wan Yi Seow, Open Robotics (Gazebo Fuel),
    CC BY 4.0" in anything you publish that shows it.
  - All four are from Open Robotics' Gazebo Fuel.
- **Maps and imagery:** see "Data and what may be shared" in README.md.
  - OpenStreetMap and Overture outlines are ODbL: share them with credit.
  - The Esri aerial photo and Google's 3D view are for private use only. **Don't publish screenshots or recordings
    of an exercise that show them.** Recordings of the Gazebo camera alone are fine.

## A 1-hour session for a team of 3–5

| Time | What |
| --- | --- |
| 0:00–0:10 | **Roles and brief.** Pick a pilot in command, a camera observer, a search coordinator (draws areas, decides) and a scribe (logs finds and times). Read out the brief printed by `exercise.py start`. The team agrees a plan: which area first, at what height, who confirms finds. |
| 0:10–0:40 | **Search** (`tokyo_missing_pair`, 30 min). The trainer only watches and answers radio calls in role (the reporting person, the police). At the half-way point, inject a change: "the woman was seen heading west" or "drone 2's battery is low". |
| 0:40–0:45 | **Score:** `exercise.py score`. Read the debrief aloud. |
| 0:45–0:55 | **Replay:** `exercise.py replay exercise_<time>.json` on a shared screen. For each find, ask what the team knew at that moment, and why a find was confirmed or dismissed. Look at the POD: which parts of the area were never searched well? |
| 0:55–1:00 | **Sim-to-real.** Pick two items from the list above and say how the real search would differ. Agree one thing to change next session. Then bring back the everyday people (step 9). |

- **First session:** start with `tokyo_lost_walker` (one person, 20 min).
- **Experienced teams:** use `tokyo_school_group` (four people, no direction known, two drones), which forces
  splitting the area with `SEARCH ALL`.

## Docker?

There is no Docker image, on purpose. The simulator is PX4 SITL plus Gazebo Harmonic, and Gazebo's camera needs a GPU
renderer. On a Mac, Docker runs Linux in a virtual machine with no access to Apple's GPU (Metal). Inside a container,
Gazebo would fall back to slow software rendering, or fail to render the camera at all, and the person detector would
see nothing. We could not test an image on the Mac this runs on, and an untested image would mislead a team on
exercise day. On a Linux PC with an NVIDIA GPU, a container could work, with the NVIDIA container toolkit and the
display passed through. That is a separate project. Until then, install natively as README.md describes.
