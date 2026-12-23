import unittest

from benchmarks.transport import measure


class TransportTest(unittest.TestCase):
    def test_both_sides_are_measured(self):
        latencies, per_call = measure(rows=200, calls=3, seed=11)
        self.assertEqual({name: len(values) for name, values in latencies.items()}, {
            (plan, side): 3 for plan in ("hit", "full") for side in ("in process", "mcp")
        })
        self.assertGreater(per_call["received"], per_call["sent"])


if __name__ == "__main__":
    unittest.main()
