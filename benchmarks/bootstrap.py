"""Paired bootstrap for the ratio between a method and its control."""
import random

from benchmarks.replay import percentile

MIN_SEQUENCES = 10  # with fewer, percentile intervals are too unreliable to report


def p95(values):
    return percentile(values, 0.95)


def ratio_interval(pairs, resamples=10_000, statistic=p95):
    """Return (ratio, 2.5th percentile, 97.5th percentile).

    `pairs` has one (method values, control values) item per independent sequence. Whole
    sequences are drawn with replacement, because steps in a sequence are dependent. The
    limits are None with fewer than MIN_SEQUENCES sequences.
    """

    def ratio(sample):
        method = [value for values, _ in sample for value in values]
        control = [value for _, values in sample for value in values]
        return statistic(method) / statistic(control)

    observed = ratio(pairs)
    if len(pairs) < MIN_SEQUENCES:
        return observed, None, None
    rng = random.Random(0)  # fixed, so that the same log gives the same interval
    ratios = sorted(ratio(rng.choices(pairs, k=len(pairs))) for _ in range(resamples))
    return observed, percentile(ratios, 0.025), percentile(ratios, 0.975)
