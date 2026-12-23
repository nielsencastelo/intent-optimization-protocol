import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from benchmarks.calibrate import best_threshold, load_pairs
from benchmarks.e1 import main


class CalibrateTest(unittest.TestCase):
    def test_picks_the_crossing_point(self):
        pairs = [(0.1, 1, 10), (0.3, 5, 10), (0.6, 12, 10), (0.9, 20, 10)]
        self.assertEqual(best_threshold(pairs), 0.3)
        self.assertEqual(best_threshold([(0.1, 20, 10)]), 0.0)
        self.assertEqual(best_threshold([(0.5, 1, 10), (1.0, 2, 10)]), 1.0)

    def test_reads_only_repaired_steps(self):
        with tempfile.TemporaryDirectory() as folder:
            with contextlib.redirect_stdout(io.StringIO()):
                main(["--rows", "500", "--steps", "2", "--sequences", "2",
                      "--fractions", "0", "0.2", "--output", folder])
            pairs = load_pairs(next(Path(folder).iterdir()))
            self.assertEqual({seed: len(group) for seed, group in pairs.items()}, {11: 4})


if __name__ == "__main__":
    unittest.main()
