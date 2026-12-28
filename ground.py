"""How high the ground is anywhere in the world, from the heights build_real_world.py saves (maps/<name>_ground.npz):
a point every 50 m, out to 10 km from the centre, in metres above sea level (the sea counts as 0).

    g = ground.Ground.load("aberdeen")      # None if the world was built before the heights were saved
    g.height(east, north)                   # metres above sea level, east and north in metres from the centre
"""
from pathlib import Path

import numpy as np

MAPS = Path(__file__).parent / "maps"


class Ground:
    def __init__(self, heights, step, outer):
        self.heights, self.step, self.outer = np.asarray(heights, dtype=float), float(step), float(outer)

    @classmethod
    def load(cls, name):
        path = MAPS / f"{name}_ground.npz"
        if not path.exists():
            return None
        d = np.load(path)
        return cls(d["heights"], d["step"], d["outer"])

    def height(self, east, north):
        """The ground's height above sea level under (east, north), between the grid's points by straight lines.
        None past the edge of the grid."""
        x, y = (east + self.outer) / self.step, (north + self.outer) / self.step
        last = self.heights.shape[0] - 1
        if not (0 <= x <= last and 0 <= y <= last):
            return None
        ix, iy = min(int(x), last - 1), min(int(y), last - 1)
        tx, ty = x - ix, y - iy
        h = self.heights
        return float(h[iy, ix] * (1 - tx) * (1 - ty) + h[iy, ix + 1] * tx * (1 - ty)
                     + h[iy + 1, ix] * (1 - tx) * ty + h[iy + 1, ix + 1] * tx * ty)
