"""Checks for ground.py: the ground's height anywhere in the world. No simulator or internet needed.

    .venv/bin/python -m unittest discover tests
"""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent.parent))
import ground  # noqa: E402


def slope():
    """A 3 x 3 grid, 50 m apart, out to 50 m: rising 1 m for each metre east, 0.5 m for each metre north."""
    line = np.array([-50.0, 0.0, 50.0])
    east, north = np.meshgrid(line, line)                  # rows run north, columns east, as build_real_world.py saves them
    return ground.Ground(100 + east + 0.5 * north, step=50, outer=50)


class Heights(unittest.TestCase):
    def test_grid_points_and_between(self):
        g = slope()
        self.assertAlmostEqual(g.height(0, 0), 100)
        self.assertAlmostEqual(g.height(50, 0), 150)
        self.assertAlmostEqual(g.height(0, 50), 125)
        self.assertAlmostEqual(g.height(-20, 30), 100 - 20 + 15)   # a plane is exact between the points

    def test_the_far_edges_are_inside(self):
        self.assertAlmostEqual(slope().height(50, 50), 175)
        self.assertAlmostEqual(slope().height(-50, -50), 25)

    def test_past_the_edge_is_unknown(self):
        self.assertIsNone(slope().height(51, 0))
        self.assertIsNone(slope().height(0, -60))

    def test_no_saved_heights_means_none(self):
        self.assertIsNone(ground.Ground.load("no_such_world"))


if __name__ == "__main__":
    unittest.main()
