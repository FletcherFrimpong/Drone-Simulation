"""landing_view.js: the drone's drawn size and the chase camera for landing, run with node (skipped without it)."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = Path(__file__).resolve().parent.parent / "landing_view.js"
NODE = shutil.which("node")


def run(expr):
    code = f"const L = require({json.dumps(str(JS))}); process.stdout.write(JSON.stringify({expr}));"
    return json.loads(subprocess.run([NODE, "-e", code], capture_output=True, text=True, check=True, timeout=20).stdout)


@unittest.skipUnless(NODE, "node is not installed")
class Size(unittest.TestCase):
    def test_life_size_on_and_near_the_ground(self):
        self.assertEqual(run("L.scale(0, 7, 35, 400, true)"), 1)          # landed
        self.assertAlmostEqual(run("L.scale(1, 7.5, 35, 400, false)"), 1, places=6)   # hovering a metre up, camera close
        self.assertAlmostEqual(run("L.scale(1.5, 200, 35, 400, false)"), 1, places=6)  # low down even with the camera far

    def test_enlarged_far_away_up_to_eight_times(self):
        far = run("L.scale(100, 110, 35, 400, false)")
        self.assertGreater(far, 3)
        self.assertLessEqual(run("L.scale(300, 1000, 35, 400, false)"), 8)

    def test_grows_steadily_with_height(self):
        sizes = run("[0.5, 2, 5, 10, 20, 40, 80].map(h => L.scale(h, L.camera(h, h).range, 35, 400, false))")
        self.assertEqual(sizes, sorted(sizes))
        self.assertAlmostEqual(sizes[0], 1, places=6)

    def test_easing_never_jumps(self):
        self.assertAlmostEqual(run("L.ease(8, 1, 0)"), 8)
        half = run("L.ease(8, 1, 0.25)")
        self.assertTrue(1 < half < 8)
        self.assertAlmostEqual(run("L.ease(8, 1, 5)"), 1, places=3)


@unittest.skipUnless(NODE, "node is not installed")
class Camera(unittest.TestCase):
    def test_close_and_low_at_touchdown(self):
        c = run("L.camera(0, 0)")
        self.assertEqual((c["range"], c["tilt"], c["turn"]), (7, 78, 20))

    def test_unchanged_high_up(self):
        c = run("L.camera(60, 60)")
        self.assertAlmostEqual(c["range"], 30 + 0.8 * 60)
        self.assertAlmostEqual(c["tilt"], 68)
        self.assertEqual(c["turn"], 0)

    def test_the_camera_stays_above_the_ground(self):
        import math
        for h in (0, 0.5, 1, 2, 5, 10, 20, 40):
            c = run(f"L.camera({h}, {h})")
            self.assertGreater(h + c["range"] * math.cos(math.radians(c["tilt"])), 1.4, h)

    def test_contact_patch_darkens_to_touchdown(self):
        self.assertEqual(run("[0, 0.25, 0.5, 0.75, 2].map(L.contact)")[0], 0.8)
        dark = run("[0, 0.25, 0.5, 0.75, 2].map(L.contact)")
        self.assertEqual(dark, sorted(dark, reverse=True))
        self.assertEqual(dark[-1], 0)


if __name__ == "__main__":
    unittest.main()
