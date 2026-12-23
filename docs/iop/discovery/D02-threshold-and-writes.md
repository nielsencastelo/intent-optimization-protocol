# D02: repair threshold and write costs (2026-12-23)

**Exploratory results**, with the same limitations as [D01](D01-executor-pilot.md). All 2,345 attempts in the five runs were correct.

> The planner and `calibrate.py` changed later the same day. The `adaptive` figures and the calibration command below apply to commit `1107371`. See [D03](D03-large-changes.md).

## Threshold

**Method.** Choose the threshold on synthetic data by comparing the time to repair with the time to rebuild all groups. Then test it on real data that played no part in the choice.

- Calibration (100,000 flights, seeds 11, 17 and 23, 84 steps) suggests **0.30**. Leaving each seed out gives the same value, within 7% of the ideal choice.
- The tested shares were 2%, 5%, 10%, 20%, 30%, 50% and 100%, so the crossing point lies somewhere between 30% and 50%.

Validation on 15 weekly steps of Online Retail II (median of 10.50% of groups changed), in two separate runs:

| Threshold | Steps repaired by `adaptive` | `adaptive` P50 | Ratio to `full`, query | Ratio, query + writes |
|---|---|---|---|---|
| 0.10 | 4 of 15 | 23.46 ms | 1.38 | 1.43 |
| 0.30 | 15 of 15 | 6.28 ms | 0.37 | 1.21 |

The higher threshold fixes the query time. It does not change the other conclusion: in the weekly case, keeping the log costs more than it saves.

## Writes on disk

Daily steps of Online Retail II with a database file. The two runs cover different numbers of days, so compare them only roughly.

| Writes | Steps | Write time per step, `full` | Write time per step, `repair` | `repair` ratio, query + writes |
|---|---|---|---|---|
| One transaction per write | 4 | 614.9 ms | 648.6 ms | 1.02 |
| One transaction per step | 30 | 13.8 ms | 16.4 ms | 0.55 |

With one transaction per write, commits dominate and hide any gain. Batching makes writes about 40 times cheaper here, with or without the log.

## Open problem

Above the threshold, `adaptive` rebuilds every group, which took a median of 2.0 to 3.8 times `full`. On the synthetic data, plain `full` was the fastest choice from 20% of groups changed, below the suggested threshold. Repair still avoids a rebuild there, but the best policy depends on what the next query will be.

## Reproduce

```bash
python -m benchmarks.e1 --rows 100000 --steps 4 --seeds 11 17 23 --threshold 0 --batch-writes --fractions 0.02 0.05 0.1 0.2 0.3 0.5 1
python -m benchmarks.calibrate runs/<run_id>
python -m benchmarks.retail --batches week --max-steps 15 --batch-writes --threshold 0.1
python -m benchmarks.retail --batches week --max-steps 15 --batch-writes --threshold 0.3
python -m benchmarks.retail --batches day --max-steps 30 --batch-writes --storage file --threshold 0.3
python -m benchmarks.retail --batches day --max-steps 4 --storage file --threshold 0.3
```
