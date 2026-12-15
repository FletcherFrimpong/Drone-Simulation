"""A realistic flight battery for the simulated X500, reported to the autopilot as its battery.

PX4's own simulator battery just counts down for 60 seconds and stops at 50 %. This one is a
4-cell (4S) 5000 mAh lithium-polymer pack:

  - the current drawn follows how hard the motors work: about 15 A to hover, more to climb or
    fly fast (power grows with thrust to the power 1.5), about 0.6 A for the electronics alone;
  - the charge left is counted from that current, so the battery empties with flight time:
    about 20 minutes of hovering from full to empty, less when flying hard;
  - the voltage follows a lithium-polymer discharge curve and sags under load;
  - it does not refill when the motors stop: swap it for a full one on the ground (steer.py's "battery" command).

The autopilot then does what a real one does: warns at 15 %, flies home at 7 % and lands at 5 %
(run_gazebo_world.sh sets COM_LOW_BAT_ACT=3 and switches PX4's own battery off with SIM_BAT_DRAIN=0).
These are typical figures for this size of drone, not measurements of one.
"""
import itertools
import time

CELLS = 4
CAPACITY_MAH = 5000.0
HOVER_AMPS = 15.0            # whole drone, hovering
IDLE_AMPS = 0.6              # flight controller, radio, camera
PACK_OHMS = 0.025            # internal resistance of the pack: the voltage drop under load
# resting voltage of one cell against the charge left (0 to 1): a typical lithium-polymer curve
CURVE = [(0.0, 3.30), (0.05, 3.45), (0.10, 3.58), (0.20, 3.68), (0.30, 3.73), (0.40, 3.77),
         (0.50, 3.80), (0.60, 3.84), (0.70, 3.90), (0.80, 3.98), (0.90, 4.08), (1.0, 4.20)]


def cell_volts(charge):
    charge = max(0.0, min(1.0, charge))
    for (c0, v0), (c1, v1) in itertools.pairwise(CURVE):
        if charge <= c1:
            return v0 + (v1 - v0) * (charge - c0) / (c1 - c0)
    return CURVE[-1][1]


class Battery:
    def __init__(self, now=None):
        self.swap(now)
        self.hover_throttle = 0.74   # learned while the drone holds still; 74 % is what the simulated X500 shows
        self.speed = 1.0             # time runs this many times faster (only for testing the empty-battery behaviour)

    def swap(self, now=None):
        """A freshly charged pack."""
        self.used_mah, self.amps, self.average_amps = 0.0, IDLE_AMPS, HOVER_AMPS
        self.at = time.time() if now is None else now

    def update(self, armed, throttle, steady=False, now=None):
        """throttle: 0 to 1, how hard the motors work. steady: the drone is holding still (to learn the hover throttle)."""
        now = time.time() if now is None else now
        dt, self.at = max(0.0, min(now - self.at, 1.0)) * self.speed, now
        if armed and throttle is not None and throttle > 0.05:
            if steady:
                self.hover_throttle += (throttle - self.hover_throttle) * min(1.0, dt / 20)
            self.amps = IDLE_AMPS + HOVER_AMPS * (throttle / self.hover_throttle) ** 1.5
        else:
            self.amps = IDLE_AMPS + (1.0 if armed else 0.0)        # armed on the ground: motors idling
        self.used_mah += self.amps * dt / 3.6                       # amp-seconds to milliamp-hours
        if armed:                                                   # the time left is judged on the last half-minute's flying
            self.average_amps += (self.amps - self.average_amps) * min(1.0, dt / 30)
        return self

    @property
    def charge(self):
        return max(0.0, 1.0 - self.used_mah / CAPACITY_MAH)

    @property
    def volts(self):
        return max(0.0, CELLS * cell_volts(self.charge) - self.amps * PACK_OHMS)

    @property
    def minutes_left(self):
        return (self.charge * CAPACITY_MAH / 1000) / max(self.average_amps, 1.0) * 60

    def send(self, link):
        """Reports the pack to the autopilot as a BATTERY_STATUS message (link must speak as system 1, a non-autopilot component)."""
        cell_mv = int(self.volts / CELLS * 1000)
        link.mav.battery_status_send(
            0, 0, 3,                                        # battery 0, generic, lithium-polymer
            32767,                                          # temperature unknown
            [cell_mv] * CELLS + [65535] * 6,                # cell voltages in millivolts, unused cells marked
            int(self.amps * 100),                           # current in centi-amps
            int(self.used_mah), -1,                         # used mAh; energy unknown
            round(self.charge * 100))                       # percent left (the time left is shown on the page)
