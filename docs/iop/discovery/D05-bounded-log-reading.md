# D05: stop reading the log above the threshold (2026-12-23)

**Exploratory results** on pilot seeds, one machine and in-memory SQLite. All 7,440 attempts were correct.

**Question.** Above the threshold the planner recomputes anyway. Does it help to stop reading the log as soon as the threshold is exceeded?

**Method.** Same workloads as [D03](D03-large-changes.md): 100,000 flights, 12 sequences of 10 steps, threshold 0.3. The two versions ran one after the other, each against its own control. Ratios are the mean time of `adaptive` divided by that of `full`, with 95% bootstrap intervals.

| Version | Decision time above the threshold, P50 | Bursts, query | Periods, query |
|---|---|---|---|
| Whole log | 5.4 to 5.8 ms | 0.71 (0.67 to 0.76) | 1.16 (1.12 to 1.20) |
| **Bounded** | 1.5 to 1.6 ms | 0.67 (0.63 to 0.72) | **1.04 (0.98 to 1.10)** |

- In periods, the loss against `full` is no longer distinguishable from zero.
- In bursts, the intervals overlap, so the improvement is not established.
- With writes included, `adaptive` still loses: 1.11 (1.07 to 1.14) in bursts and 1.30 (1.27 to 1.33) in periods. This change does not affect the cost of writing the log.

The new version also reads the affected groups without a temporary structure in SQLite, so the gain cannot be attributed to the early stop alone.

## Reproduce

```bash
python -m benchmarks.e1 --rows 100000 --steps 10 --seeds 11 17 23 --sequences 4 --batch-writes --threshold 0.3 --mixed --fractions
```

The earlier version was never committed on its own.
