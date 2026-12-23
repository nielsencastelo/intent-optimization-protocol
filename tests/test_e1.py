import contextlib
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from benchmarks.e1 import Workload, conditions, main, parse_args
from benchmarks.replay import percentile


class E1Test(unittest.TestCase):
    def test_small_run(self):
        for storage in ("memory", "file"):
            with self.subTest(storage), tempfile.TemporaryDirectory() as folder:
                with contextlib.redirect_stdout(io.StringIO()):
                    code = main([
                        "--rows", "200", "--steps", "2", "--fractions", "0", "0.1", "1",
                        "--storage", storage, "--distribution", "skewed",
                        "--verify-oracle", "--batch-writes", "--output", folder,
                    ])
                self.assertEqual(code, 0)
                run = next(Path(folder).iterdir())
                lines = (run / "attempts.jsonl").read_text(encoding="utf-8").splitlines()
                # 3 fractions x 5 methods x (1 cold + 2 steps x 3 phases)
                self.assertEqual(len(lines), 105)
                self.assertTrue(all(json.loads(line)["correct"] for line in lines))
                with open(run / "summary.csv", encoding="utf-8", newline="") as file:
                    self.assertEqual(len(list(csv.DictReader(file))), 72)

    def test_same_seed_gives_same_events(self):
        first, second = (Workload(500, "uniform", 11) for _ in range(2))
        self.assertEqual(first.rows, second.rows)
        self.assertEqual(first.events(0.1), second.events(0.1))
        self.assertNotEqual(first.rows, Workload(500, "uniform", 11, replicate=1).rows)

    def test_conditions_cover_sequences_and_bursts(self):
        args = parse_args(["--rows", "200", "--steps", "3", "--sequences", "2",
                           "--fractions", "0.1", "--mixed"])
        found = [(c.name, c.replicate, [len(batch) for batch in c.batches])
                 for c in conditions(args)]
        self.assertEqual([item[:2] for item in found],
                         [(name, i) for i in (0, 1) for name in ("0.1", "bursts", "periods")])
        self.assertGreater(found[1][2][2], 5 * found[1][2][0])

    def test_nearest_rank_percentile(self):
        self.assertEqual(percentile(range(1, 101), 0.95), 95)
        self.assertEqual(percentile([7], 0.5), 7)


if __name__ == "__main__":
    unittest.main()
