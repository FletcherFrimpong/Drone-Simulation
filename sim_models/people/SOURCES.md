# People models: where they come from

All four are from Gazebo Fuel, Open Robotics' official model library (https://app.gazebosim.org), downloaded on
27 Dec 2026 with Fuel's own download API (`https://fuel.ignitionrobotics.org/1.0/<owner>/models/<name>/<version>/<name>.zip`,
the older name of fuel.gazebosim.org, which was answering 502 that day). Both licences allow copying them here.

| Folder | Fuel model | Version | Licence | Author (model.config) |
|---|---|---|---|---|
| standing_person | [OpenRobotics/Standing person](https://app.gazebosim.org/OpenRobotics/fuel/models/Standing%20person) | 3 | CC0 1.0 (public domain) | Marina Kollmitz, made with MakeHuman |
| casual_female | [OpenRobotics/Casual female](https://app.gazebosim.org/OpenRobotics/fuel/models/Casual%20female) | 4 | CC0 1.0 (public domain) | Rohit Salem, made with MakeHuman |
| rescue_randy_sitting | [OpenRobotics/Rescue Randy Sitting](https://app.gazebosim.org/OpenRobotics/fuel/models/Rescue%20Randy%20Sitting) | 8 | CC0 1.0 (public domain) | Ian Chen, Cole Biesemeyer |
| male_visitor_on_phone | [OpenRobotics/MaleVisitorOnPhone](https://app.gazebosim.org/OpenRobotics/fuel/models/MaleVisitorOnPhone) | 2 | CC BY 4.0 | Wan Yi Seow, Open Robotics |

Licences: CC0 https://creativecommons.org/publicdomain/zero/1.0/ ; CC BY 4.0 https://creativecommons.org/licenses/by/4.0/

Changes made here (as CC BY 4.0 asks, they are listed):
- every picture larger than 1024 dots across was shrunk to 1024 (Pillow, Lanczos), and the thumbnails and unused
  pictures left out: 25 MB instead of 62 MB;
- model.sdf files: mesh addresses made relative to the model's own folder (they named model://person_standing and
  model://MaleVisitorOnPhone), each model made static; standing_person's collision is a box around the body instead of
  the mesh; rescue_randy_sitting no longer downloads a SubT "Artifact Proximity Detector" or loads a thermal-camera
  plugin, and its thermal picture is left out.
The meshes themselves are unchanged.
