# D01: executor pilot (2026-12-23)

**Exploratory results.** One machine, in-memory SQLite, no confidence intervals. The computer was also running other workloads, and the code was not committed yet. These numbers do not cover agents, models or transport.

**Question.** When does group-level repair beat full recomputation, with and without the extra cost of writing the change log?

## Real data

[Online Retail II](https://doi.org/10.24432/C5CG6D) (Chen, 2012, CC BY 4.0) contains sales and cancellations of a UK online retailer. The initial state has the 531,090 sale lines before 2011-07-01. Later events are replayed in their original order, grouped by hour, day or week, with one query after each group.

Ratios are medians of paired steps against `full`. Below 1 is faster than `full`.

| Period | Steps | Groups changed | `full` P50 | `repair` P50 | Ratio, query | Ratio, query + writes |
|---|---|---|---|---|---|---|
| Hour | 80 | 0.18% | 14.31 ms | 0.29 ms | 0.02 | 0.13 |
| Day | 80 | 1.78% | 17.42 ms | 1.47 ms | 0.09 | 0.68 |
| Week | 20 | 10.69% | 19.33 ms | 7.98 ms | 0.41 | **1.16** |

All 2,715 attempts matched full recomputation at the same snapshot. A separate run of three daily steps (50 attempts) also matched the independent oracle.

## Synthetic data

100,000 flights, uniform distribution, seeds 11, 17 and 23, 30 steps per row. All 1,395 attempts were correct.

| Groups changed | `full` P50 | `repair` P50 | Ratio, query | Ratio, query + writes |
|---|---|---|---|---|
| 0.1% | 11.51 ms | 0.53 ms | 0.05 | 0.07 |
| 1% | 11.47 ms | 1.30 ms | 0.12 | 0.31 |
| 10% | 11.48 ms | 8.91 ms | 0.79 | **1.09** |

Before the incremental ranking, `repair` took 2.41, 3.47 and 10.62 ms in the same three cases. That was a separate run, so the comparison is approximate.

## Findings

1. **Repair wins when queries are frequent and changes are few.** This holds for hourly and daily real data.
2. **Repair loses at about 10% of groups changed per query** once the log is counted, on both datasets.
3. **The 0.1 threshold is too low for the weekly case.** `adaptive` recomputed in 16 of 20 steps, although repairing was faster. When the query arrives, the log has already been paid for, so the threshold should reflect query cost only. Whether to keep a log at all is a separate decision.
4. **One-off queries should not build repair state.** Doing so cost 2.3 times `full` on synthetic data and 1.2 times on real data. Lazy state brought it back to about 1.0.
5. **If the data did not change, a simple cache is enough.** `invalidate` and `repair` both answer in under 0.1 ms.

## Limitations

- The dataset does not link cancellations to sales. They are matched to the customer's latest open line with the same product and price; 2,800 of 16,569 had no match.
- Lines without a customer (234,108) and from other countries (53,117) are skipped.
- Each write is its own transaction. Batched or on-disk writes may change the ratios that include writes.
- `full` already uses a covering index, but no other database or materialized view was compared.
- There is a single query shape, and the replay stops after 80 hours, 80 days or 20 weeks.

## Reproduce

```bash
python -m benchmarks.retail --batches hour --max-steps 80
python -m benchmarks.retail --batches day --max-steps 80
python -m benchmarks.retail --batches week --max-steps 20
python -m benchmarks.e1 --rows 100000 --steps 10 --seeds 11 17 23 --fractions 0.001 0.01 0.1
python -m benchmarks.report runs/<run_id>
```

## Next

- Threshold calibration and batched or on-disk writes: see [D02](D02-threshold-and-writes.md).
- Freeze the design before using reserved seeds.
