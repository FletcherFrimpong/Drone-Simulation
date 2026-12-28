"""A real PX4 drone instead of the simulator, for steer.py: opt-in with the MAVLINK_URL environment variable.

    MAVLINK_URL=udpin:0.0.0.0:14550 .venv/bin/python steer.py                    a telemetry radio's UDP bridge, or WiFi
    MAVLINK_URL=serial:/dev/tty.usbserial-0001:57600 .venv/bin/python steer.py   a SiK radio on USB (needs pyserial)

Without MAVLINK_URL nothing here is used and steer.py flies the simulator exactly as before.

With it, steer.py talks to the autopilot only over MAVLink. The simulator's own tools (PX4-Autopilot/build/.../px4-<tool>,
which reach into the simulated autopilot's shell) cannot work on a real drone, so Commands.px4() stands in for them:
take off, land, fly home, hold and "take control" become the standard MAVLink commands a ground station sends, and
everything else (changing or resetting the autopilot's settings, forcing the motors off) is refused with a plain
message. This program never changes a real drone's settings: the pilot sets them once in QGroundControl
(HARDWARE.md lists which, and why). See HARDWARE.md for everything in steer.py that only makes sense in the simulator.

Nothing here has flown: there was no drone to test on. The MAVLink commands are the ones PX4 documents for ground
stations (https://docs.px4.io/main/en/flight_modes/ and https://mavlink.io/en/messages/common.html).
"""
import os
import queue
import threading

ENV = "MAVLINK_URL"
LABEL = "REAL DRONE"
# the link kinds a real drone is reached by: pymavlink's own prefixes, plus serial:<device>:<baud> for a USB radio
KINDS = ("udpin:", "udpout:", "udp:", "tcp:", "tcpin:", "serial:")

# MAVLink command numbers (common.xml), written out so this file does not need pymavlink to be imported for its tests
NAV_RETURN_TO_LAUNCH, NAV_LAND, NAV_TAKEOFF = 20, 21, 22
DO_SET_MODE, COMPONENT_ARM_DISARM = 176, 400
CUSTOM_MODE = 1                       # MAV_MODE_FLAG_CUSTOM_MODE_ENABLED: the mode numbers below are PX4's own
PX4_POSCTL, PX4_AUTO, PX4_AUTO_LOITER = 3, 4, 3     # PX4's main mode Position, main mode Auto and its sub-mode Hold
NAMES = {NAV_RETURN_TO_LAUNCH: "fly home", NAV_LAND: "land", NAV_TAKEOFF: "take off", DO_SET_MODE: "mode change",
         COMPONENT_ARM_DISARM: "arm"}
ACCEPTED = 0                          # MAV_RESULT_ACCEPTED
NAN = float("nan")


def url(environ=None):
    """The link to a real drone from MAVLINK_URL, or None for the simulator (unset or blank). Raises ValueError for a
    link this program does not know, so a typo stops steer.py at start-up instead of quietly flying the simulator."""
    value = (os.environ if environ is None else environ).get(ENV, "").strip()
    if not value:
        return None
    if not value.startswith(KINDS):
        raise ValueError(f"{ENV}={value!r}: use one of {', '.join(k + '...' for k in KINDS)} (see HARDWARE.md)")
    parse(value)
    return value


def parse(value):
    """MAVLINK_URL as pymavlink's (device, options): serial:/dev/x:57600 becomes ('/dev/x', {'baud': 57600})."""
    if not value.startswith("serial:"):
        return value, {}
    device, _, baud = value.removeprefix("serial:").rpartition(":")
    if not device or not baud.isdigit():
        raise ValueError(f"{ENV}={value!r}: a serial link is serial:<device>:<baud>, e.g. serial:/dev/tty.usbserial-0001:57600")
    return device, {"baud": int(baud)}


def connect(value, source_system=255, opener=None):
    """Opens the link to the real drone. opener is pymavlink's mavutil.mavlink_connection (passed in by the tests)."""
    device, options = parse(value)
    if opener is None:
        from pymavlink import mavutil
        opener = mavutil.mavlink_connection
    if value.startswith("serial:"):
        try:
            import serial  # noqa: F401  (pymavlink needs pyserial for a serial link; .venv does not have it)
        except ImportError:
            raise SystemExit("a serial MAVLINK_URL needs pyserial: install it into your own venv (HARDWARE.md, step a3)") from None
    return opener(device, source_system=source_system, **options)


def sysid(default, environ=None):
    """The drone's MAVLink system id: MAVLINK_SYSID if set (a real PX4's MAV_SYS_ID, usually 1), else the simulator's."""
    value = (os.environ if environ is None else environ).get("MAVLINK_SYSID", "").strip()
    return int(value) if value else default


def mark(text):
    """The cockpit's status line with the warning that this is a real aircraft in front of it."""
    return f"{LABEL} · {text}"


def status(value):
    """The extra /status fields when a real drone is connected."""
    return {"real": True, "hardware": LABEL, "mavlink_url": value}


class Refused(Exception):
    pass


def translate(tool, *args):
    """The MAVLink commands [(command, [param1..param7]), ...] that do what steer.py asks of px4-<tool> in the simulator,
    or Refused (with the reason) for what this program must not do to a real drone."""
    args = tuple(map(str, args))
    if tool == "commander":
        if args == ("takeoff",):
            # arm, then take off to PX4's own take-off height (MIS_TAKEOFF_ALT; NaN means "yours"), as MAVSDK does
            return [(COMPONENT_ARM_DISARM, [1, 0, 0, 0, 0, 0, 0]), (NAV_TAKEOFF, [0, 0, 0, NAN, NAN, NAN, NAN])]
        if args == ("land",):
            return [(NAV_LAND, [0, 0, 0, NAN, NAN, NAN, NAN])]           # land where it is
        if args == ("mode", "auto:rtl"):
            return [(NAV_RETURN_TO_LAUNCH, [0] * 7)]
        if args == ("mode", "auto:loiter"):
            return [(DO_SET_MODE, [CUSTOM_MODE, PX4_AUTO, PX4_AUTO_LOITER, 0, 0, 0, 0])]
        if args == ("mode", "posctl"):
            return [(DO_SET_MODE, [CUSTOM_MODE, PX4_POSCTL, 0, 0, 0, 0, 0])]
        if args[:1] == ("disarm",):
            raise Refused("stopping the motors is never done from here on a real drone: land, or use the handset's kill switch")
    if tool == "param":
        name = args[1] if len(args) > 1 else ""
        raise Refused(f"the drone's settings are not changed from here on a real drone: set {name or 'it'} in QGroundControl (HARDWARE.md)")
    raise Refused(f"px4-{tool} {' '.join(args)} only works in the simulator")


class Commands:
    """What steer.py's px4() does when a real drone is connected. px4() is called from the web handlers and the guard
    threads, but only the pilot loop may use the link (pymavlink is not thread-safe), so commands wait in a queue
    that the loop empties with send_all() on its next turn (every 50 ms)."""

    def __init__(self, log=print):
        self.waiting = queue.Queue()
        self.sent = {}                # command number -> what it was for, until the autopilot answers
        self.told = set()             # refusals already printed once
        self.lock = threading.Lock()
        self.log = log

    def px4(self, tool, *args):
        """Stands in for steer.px4(): queues the MAVLink commands, or explains why not. Never runs a program."""
        try:
            commands = translate(tool, *args)
        except Refused as e:
            said = str(e)
            with self.lock:
                if said not in self.told:
                    self.told.add(said)
                    self.log(f"  {LABEL}: {said}", flush=True)
            return f"not on a real drone: {said}"
        for c in commands:
            self.waiting.put(c)
        return f"sent to the real drone over MAVLink ({', '.join(NAMES[c] for c, _ in commands)})"

    def send_all(self, link, target):
        """Sends every waiting command to the autopilot (system target, component 1). Called by the pilot loop only."""
        while True:
            try:
                command, p = self.waiting.get_nowait()
            except queue.Empty:
                return
            link.mav.command_long_send(target, 1, command, 0, *p)
            with self.lock:
                self.sent[command] = NAMES[command]

    def ack(self, m):
        """The autopilot's answer (a COMMAND_ACK) to one of our commands as a line for the cockpit, or None for others."""
        with self.lock:
            what = self.sent.pop(m.command, None)
        if what is None:
            return None
        return f"{what}: " + ("accepted by the autopilot" if m.result == ACCEPTED else f"refused by the autopilot (result {m.result})")
