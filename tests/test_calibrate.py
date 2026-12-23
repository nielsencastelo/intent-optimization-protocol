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

    def test_reads_a_run_and_rejects_other_thresholds(self):
        for threshold in ("0", "0.1"):
            with tempfile.TemporaryDirectory() as folder:
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["--rows", "500", "--steps", "2", "--fractions", "0", "0.2",
                          "--threshold", threshold, "--output", folder])
                run = next(Path(folder).iterdir())
                if threshold == "0":
                    self.assertEqual({s: len(p) for s, p in load_pairs(run).items()}, {11: 2})
                else:
                    with self.assertRaises(SystemExit):
                        load_pairs(run)


if __name__ == "__main__":
    unittest.main()
