import random
import unittest
from statistics import fmean

from benchmarks.bootstrap import ratio_interval


class RatioIntervalTest(unittest.TestCase):
    def setUp(self):
        rng = random.Random(11)
        self.control = [[rng.lognormvariate(0, 0.5) for _ in range(20)] for _ in range(12)]

    def test_equal_pairs(self):
        pairs = [(values, values) for values in self.control]
        self.assertEqual(ratio_interval(pairs, 200), (1, 1, 1))

    def test_known_ratio(self):
        pairs = [([value * 0.75 for value in values], values) for values in self.control]
        for options in ({}, {"statistic": fmean}):
            for value in ratio_interval(pairs, 200, **options):
                self.assertAlmostEqual(value, 0.75)

    def test_noise_widens_the_interval(self):
        rng = random.Random(17)
        pairs = [([v * rng.uniform(0.5, 1.5) for v in values], values) for values in self.control]
        ratio, low, high = ratio_interval(pairs, 500)
        self.assertLess(low, high)
        self.assertTrue(low <= ratio <= high)

    def test_too_few_sequences_give_no_interval(self):
        self.assertEqual(ratio_interval([([1], [2])] * 3)[1:], (None, None))


if __name__ == "__main__":
    unittest.main()
