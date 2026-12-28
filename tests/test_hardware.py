"""hardware.py and steer.py's MAVLINK_URL mode. No network, no simulator, no drone: the link is a fake that records
what would have been sent, and subprocess.run is replaced so a stray call to the simulator's px4 tools is caught.

What these tests check: MAVLINK_URL parsing; which MAVLink commands stand in for the simulator's tools; that the real
mode never runs a px4 tool, never runs battery.py, never sends the simulator's map fence, and says REAL DRONE in /status;
and that the default (simulator) path still opens udpout:127.0.0.1:<gcs_port> and still uses the px4 tools.
What they cannot check: that a real PX4 accepts these commands over a real radio (there was no drone to try).
"""
import io
import json
import math
import types
import unittest
from unittest import mock

import hardware


class Url(unittest.TestCase):
    def test_unset_or_blank_means_the_simulator(self):
        self.assertIsNone(hardware.url({}))
        self.assertIsNone(hardware.url({"MAVLINK_URL": "  "}))

    def test_kinds(self):
        for value in ("udpin:0.0.0.0:14550", "udpout:192.168.4.1:14550", "tcp:10.0.0.2:5760", "serial:/dev/tty.usbserial-0001:57600"):
            self.assertEqual(hardware.url({"MAVLINK_URL": value}), value)
        for bad in ("http://drone", "/dev/ttyUSB0", "serial:/dev/ttyUSB0", "serial:/dev/ttyUSB0:fast", "COM3"):
            with self.assertRaises(ValueError, msg=bad):
                hardware.url({"MAVLINK_URL": bad})

    def test_parse_and_connect(self):
        self.assertEqual(hardware.parse("udpin:0.0.0.0:14550"), ("udpin:0.0.0.0:14550", {}))
        self.assertEqual(hardware.parse("serial:/dev/tty.usbserial-0001:57600"), ("/dev/tty.usbserial-0001", {"baud": 57600}))
        opener = mock.Mock(return_value="link")
        self.assertEqual(hardware.connect("udpin:0.0.0.0:14550", opener=opener), "link")
        opener.assert_called_once_with("udpin:0.0.0.0:14550", source_system=255)

    def test_sysid(self):
        self.assertEqual(hardware.sysid(2, {}), 2)
        self.assertEqual(hardware.sysid(2, {"MAVLINK_SYSID": "1"}), 1)


class Translate(unittest.TestCase):
    def test_flying_commands_become_mavlink(self):
        t = hardware.translate
        self.assertEqual([c for c, _ in t("commander", "takeoff")], [hardware.COMPONENT_ARM_DISARM, hardware.NAV_TAKEOFF])
        self.assertEqual(t("commander", "takeoff")[0][1][0], 1)                    # arm
        self.assertTrue(math.isnan(t("commander", "takeoff")[1][1][6]))            # PX4's own take-off height
        self.assertEqual([c for c, _ in t("commander", "land")], [hardware.NAV_LAND])
        self.assertEqual([c for c, _ in t("commander", "mode", "auto:rtl")], [hardware.NAV_RETURN_TO_LAUNCH])
        self.assertEqual(t("commander", "mode", "auto:loiter"), [(hardware.DO_SET_MODE, [1, 4, 3, 0, 0, 0, 0])])
        self.assertEqual(t("commander", "mode", "posctl"), [(hardware.DO_SET_MODE, [1, 3, 0, 0, 0, 0, 0])])

    def test_settings_and_motor_cut_are_refused(self):
        for args in (("param", "set", "NAV_DLL_ACT", 0), ("param", "show", "SIM_BAT_DRAIN"), ("param", "reset", "COM_RC_IN_MODE"),
                     ("commander", "disarm", "-f"), ("commander", "mode", "offboard"), ("gz", "anything")):
            with self.assertRaises(hardware.Refused, msg=args):
                hardware.translate(*args)

    def test_commands_queue_until_the_loop_sends_them(self):
        lines = []
        out = hardware.Commands(log=lambda *a, **k: lines.append(a[0]))
        self.assertIn("sent to the real drone", out.px4("commander", "land"))
        self.assertTrue(out.px4("param", "set", "NAV_DLL_ACT", 0).startswith("not on a real drone"))
        out.px4("param", "show", "NAV_DLL_ACT")
        self.assertEqual(len(lines), 1)                                            # each refusal printed once
        link = types.SimpleNamespace(mav=mock.Mock())
        out.send_all(link, 1)
        link.mav.command_long_send.assert_called_once()
        self.assertEqual(link.mav.command_long_send.call_args[0][:4], (1, 1, hardware.NAV_LAND, 0))
        out.send_all(link, 1)
        self.assertEqual(link.mav.command_long_send.call_count, 1)                 # sent once only
        self.assertEqual(out.ack(types.SimpleNamespace(command=hardware.NAV_LAND, result=0)), "land: accepted by the autopilot")
        self.assertIsNone(out.ack(types.SimpleNamespace(command=hardware.NAV_LAND, result=0)))   # not ours (any more)


class Stop(Exception):
    pass


class FakeLink:
    """Records every MAVLink message the pilot loop sends; receives nothing."""

    def __init__(self):
        self.mav = mock.Mock()
        self.mav.srcSystem = self.mav.srcComponent = 0

    def recv_match(self, blocking=False):
        return None


class SteerModes(unittest.TestCase):
    """steer.py's pilot loop, one turn, with the simulator (default) and with MAVLINK_URL."""

    def setUp(self):
        import steer
        self.steer = steer
        saved = dict(steer.state)
        self.addCleanup(lambda: (steer.state.clear(), steer.state.update(saved)))
        steer.state.update(link=True, ours=None, tel=None)       # as if the autopilot had just been heard

    def turn(self, real):
        """Runs ground_station() for one turn of its loop; returns (link, mavlink_connection mock, subprocess.run mock)."""
        s, link = self.steer, FakeLink()
        run = mock.Mock(return_value=types.SimpleNamespace(stdout="SIM_BAT_DRAIN [0,0] : 0\n", stderr=""))
        patches = [mock.patch.object(s.mavutil, "mavlink_connection", return_value=link),
                   mock.patch.object(s.hardware, "connect", return_value=link),
                   mock.patch.object(s.subprocess, "run", run),
                   mock.patch.object(s.time, "sleep", side_effect=Stop),
                   mock.patch.object(s, "REAL", real),
                   mock.patch.object(s, "REAL_OUT", hardware.Commands(log=lambda *a, **k: None) if real else None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with self.assertRaises(Stop):
            s.ground_station()
        return link, s.mavutil.mavlink_connection, s.hardware.connect, run

    def test_default_is_the_simulator_as_before(self):
        self.assertIsNone(self.steer.REAL)                       # the tests run without MAVLINK_URL
        link, opener, connect, run = self.turn(None)
        opener.assert_called_once_with(f"udpout:127.0.0.1:{self.steer.ME['gcs_port']}", source_system=255)
        connect.assert_not_called()
        self.assertTrue(any("px4-param" in str(c.args[0][0]) for c in run.call_args_list))   # asks the simulator about its battery
        self.assertTrue(self.steer.state["ours"])               # SIM_BAT_DRAIN 0: battery.py is the battery
        link.mav.mission_count_send.assert_called_once()        # the map fence is offered

    def test_real_drone_never_touches_the_simulator(self):
        url = "udpin:0.0.0.0:14550"
        link, opener, connect, run = self.turn(url)
        connect.assert_called_once_with(url, source_system=255)
        opener.assert_not_called()
        run.assert_not_called()                                  # no px4-<tool> programs
        self.assertIs(self.steer.state["ours"], False)          # the drone's own battery, never battery.py
        link.mav.mission_count_send.assert_not_called()         # no simulator-sized fence sent to a real drone
        link.mav.heartbeat_send.assert_called()                  # still a ground station

    def test_real_drone_commands_go_over_mavlink(self):
        s = self.steer
        out = hardware.Commands(log=lambda *a, **k: None)
        with mock.patch.object(s, "REAL", "udpin:0.0.0.0:14550"), mock.patch.object(s, "REAL_OUT", out), \
                mock.patch.object(s.subprocess, "run") as run:
            saved = (s.turn["n"], s.state.get("last"))
            s.command("land")
            s.command("takeoff")
            run.assert_not_called()
            self.assertIn("sent to the real drone", s.state["last"])
            self.assertEqual(s.borrowed.get("NAV_DLL_ACT", "absent"), None)     # asked, refused, nothing to put back
            s.borrowed.pop("NAV_DLL_ACT", None)
            s.turn["n"], s.state["last"] = saved
        self.assertEqual([c for c, _ in list(out.waiting.queue)],
                         [hardware.NAV_LAND, hardware.COMPONENT_ARM_DISARM, hardware.NAV_TAKEOFF])

    def test_real_drone_battery_and_edges(self):
        s = self.steer
        with mock.patch.object(s, "REAL", "udpin:0.0.0.0:14550"):
            s.state["ours"] = False
            self.assertIsNone(s.alarm(True, s.EDGE_WARN + 50, 0))       # the simulator's map edge does not apply
        s.state["ours"] = None
        self.assertEqual(s.alarm(True, s.EDGE_WARN + 50, 0), "EDGE OF THE MAP · TURN BACK")   # but still does by default

    def call(self, method, path, body=None):
        s = self.steer
        h = s.Handler.__new__(s.Handler)
        data = json.dumps(body).encode() if body is not None else b""
        h.headers = {"Host": s.HOSTS[1], "Content-Length": str(len(data))}
        h.path, h.rfile, h.wfile, h.code = path, io.BytesIO(data), io.BytesIO(), 200
        h.send_error = lambda code, message=None: setattr(h, "code", code)
        h.send_response = lambda code: setattr(h, "code", code)
        h.send_header = h.end_headers = lambda *a: None
        getattr(h, f"do_{method}")()
        return h.code, json.loads(h.wfile.getvalue() or b"null")

    def test_status_says_real_drone(self):
        s = self.steer
        s.state.update(loop_at=s.time.time(), text="HOLD · motors off")
        _, plain = self.call("GET", "/status")
        self.assertEqual(plain["text"], "HOLD · motors off")
        self.assertNotIn("real", plain)
        with mock.patch.object(s, "REAL", "udpin:0.0.0.0:14550"):
            _, real = self.call("GET", "/status")
        self.assertEqual(real["text"], "REAL DRONE · HOLD · motors off")
        self.assertEqual((real["real"], real["hardware"], real["mavlink_url"]), (True, "REAL DRONE", "udpin:0.0.0.0:14550"))

    def test_place_switch_refused_with_a_real_drone(self):
        s = self.steer
        with mock.patch.object(s, "REAL", "udpin:0.0.0.0:14550"), mock.patch.object(s.places, "start_switch") as switch:
            code, said = self.call("POST", "/place", {"name": "Tokyo"})
        switch.assert_not_called()
        self.assertEqual(code, 200)
        self.assertIn("real drone", said["error"])


if __name__ == "__main__":
    unittest.main()
