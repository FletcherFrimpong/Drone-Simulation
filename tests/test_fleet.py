"""The simulated drones (fleet.py): drone 0 keeps every number it had before, the others follow PX4's instance rules."""
import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet

HERE = Path(__file__).parent.parent


class DroneZeroUnchanged(unittest.TestCase):
    def test_the_numbers_it_always_had(self):
        d = fleet.drone(0)
        self.assertEqual(d["uid"], "aberdeen-sim-x500")
        self.assertEqual((d["name"], d["callsign"]), ("X500", "X500 (sim)"))
        self.assertEqual((d["gcs_port"], d["offboard_port"], d["cockpit_port"]), (18570, 14540, 8091))
        self.assertEqual((d["px4_instance"], d["sysid"]), (0, 1))
        self.assertEqual(d["camera_topic"], "/drone_camera")
        self.assertEqual((d["model"], d["log"]), ("x500_feed", "gz_world.log"))
        self.assertEqual(d["spawn_offset_m"], (0, 0))

    def test_the_uid_matches_the_tak_programs(self):
        for name in ("picture.py", "tak_shapes.py", "tak_tasking.py"):
            self.assertIn(f'DRONE_UID = "{fleet.drone(0)["uid"]}"', (HERE / name).read_text(), name)

    def test_the_camera_topic_matches_video_py_and_the_model(self):
        self.assertIn(f'TOPIC = "{fleet.drone(0)["camera_topic"]}"', (HERE / "video.py").read_text())
        self.assertIn("<topic>drone_camera</topic>", (HERE / "sim_models/x500_feed/model.sdf").read_text())


class DroneOne(unittest.TestCase):
    def test_follows_px4_instance_one(self):
        d = fleet.drone(1)
        self.assertEqual((d["n"], d["px4_instance"], d["sysid"]), (1, 1, 2))
        self.assertEqual((d["gcs_port"], d["offboard_port"], d["cockpit_port"]), (18571, 14541, 8101))
        self.assertEqual((d["name"], d["callsign"], d["uid"]), ("X500-2", "X500-2 (sim)", "aberdeen-sim-x500-2"))
        self.assertEqual((d["camera_topic"], d["model"], d["log"]), ("/drone_camera_1", "x500_feed_1", "gz_drone1.log"))
        self.assertEqual(d["spawn_offset_m"], (5, 0))

    def test_every_drone_differs_in_everything_that_must(self):
        drones = [fleet.drone(n) for n in range(fleet.MAX)]
        for key in ("uid", "callsign", "name", "sysid", "gcs_port", "offboard_port", "cockpit_port", "camera_topic", "model", "log", "spawn_offset_m"):
            self.assertEqual(len({str(d[key]) for d in drones}), fleet.MAX, key)

    def test_cockpit_ports_clear_of_the_other_servers(self):
        used = {8088, 8089, 8091, 8092, 8093, 8094, 8554}
        for n in range(1, fleet.MAX):
            self.assertNotIn(fleet.drone(n)["cockpit_port"], used)

    def test_no_such_drone(self):
        for n in (-1, fleet.MAX):
            with self.assertRaises(ValueError):
                fleet.drone(n)


class Settings(unittest.TestCase):
    def test_own_drone_from_the_environment(self):
        with mock.patch.dict(os.environ, {"DRONE": "1"}):
            self.assertEqual(fleet.drone()["n"], 1)
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(fleet.drone()["uid"], "aberdeen-sim-x500")

    def test_count_kept_to_one_to_four(self):
        for setting, want in ((None, 1), ("2", 2), ("4", 4), ("9", 4), ("0", 1), ("-3", 1), ("two", 1), ("", 1)):
            env = {} if setting is None else {"DRONES": setting}
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(fleet.count(), want, setting)

    def test_drones_list_follows_the_setting(self):
        try:
            with mock.patch.dict(os.environ, {"DRONES": "2"}):
                self.assertEqual([d["n"] for d in importlib.reload(fleet).DRONES], [0, 1])
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual([d["uid"] for d in importlib.reload(fleet).DRONES], ["aberdeen-sim-x500"])
        finally:
            importlib.reload(fleet)


class SpawnPose(unittest.TestCase):
    def test_drone_zero_unchanged(self):
        self.assertEqual(fleet.spawn_pose("-180.0,-20.0,4.58,0,0,0", 0), "-180,-20,4.58,0,0,0")

    def test_drone_one_east_and_a_little_higher(self):
        self.assertEqual(fleet.spawn_pose("-180.0,-20.0,4.58,0,0,0", 1), "-175,-20,5.18,0,0,0")
        self.assertEqual(fleet.spawn_pose("0,0,0.6,0,0,1.5", 3), "0,5,1.2,0,0,1.5")

    def test_short_pose_filled_with_zeros(self):
        self.assertEqual(fleet.spawn_pose("10,20", 2), "5,20,0.6,0,0,0")

    def test_command_line(self):
        run = lambda *args, **env: subprocess.run([sys.executable, str(HERE / "fleet.py"), *args], capture_output=True, text=True,
                                                  env={**os.environ, "FLEET_COUNT_FILE": "off", **env}).stdout.strip()
        self.assertEqual(run("pose", "1", "-180.0,-20.0,4.58,0,0,0"), "-175,-20,5.18,0,0,0")
        self.assertEqual(run("get", "1", "cockpit_port"), "8101")
        self.assertEqual(run("count", DRONES="2"), "2")
        self.assertEqual(run("count", DRONES=""), "1")


class Models(unittest.TestCase):
    def test_own_name_and_topic_rest_identical(self):
        files = fleet.model_files(1)
        sdf = (HERE / "sim_models/x500_feed/model.sdf").read_text()
        self.assertIn("<model name='x500_feed_1'>", files["model.sdf"])
        self.assertIn("<topic>drone_camera_1</topic>", files["model.sdf"])
        self.assertNotIn("<topic>drone_camera</topic>", files["model.sdf"])
        self.assertEqual(files["model.sdf"].replace("x500_feed_1", "x500_feed").replace("drone_camera_1", "drone_camera"), sdf)
        self.assertIn("<name>x500_feed_1</name>", files["model.config"])

    def test_written_into_a_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "x500_feed").mkdir()
            for name in ("model.sdf", "model.config"):
                (Path(tmp) / "x500_feed" / name).write_text((HERE / "sim_models/x500_feed" / name).read_text())
            target = fleet.write_model(2, tmp)
            self.assertEqual(target.name, "x500_feed_2")
            self.assertIn("<topic>drone_camera_2</topic>", (target / "model.sdf").read_text())
            fleet.write_model(2, tmp)             # again: same result, no error

    def test_a_changed_template_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("model.sdf", "model.config"):
                (Path(tmp) / name).write_text("<sdf>no camera here</sdf>")
            with self.assertRaises(ValueError):
                fleet.model_files(1, tmp)


if __name__ == "__main__":
    unittest.main()
