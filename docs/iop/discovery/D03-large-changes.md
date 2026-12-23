# D03: what to do after a large change (2026-12-23)

**Exploratory results.** The rule was designed after seeing the first mixed run, and all runs use pilot seeds, one machine and in-memory SQLite. Every answer was correct (11,160 attempts in the comparison below).

**Question.** Above the threshold, repair is too slow. Should `adaptive` rebuild its groups or drop them?

| Version | First large change | Next consecutive large changes |
|---|---|---|
| Rebuild (commit `1107371`) | Rebuild groups | Rebuild groups |
| Drop | Drop groups | Drop groups |
| **Current** | Rebuild groups | Drop groups |

After dropping, the first small change recomputes and builds the groups again.

## Result

100,000 synthetic flights, 12 independent sequences of 10 steps, threshold 0.3. *Bursts* change 50% of groups in one step of five and 1% in the others. *Periods* have five steps at 1%, then five at 50%. Values are the mean query time of `adaptive` divided by that of `full`, with 95% bootstrap intervals. The versions ran one after the other, each against its own control.

| Version | Bursts | Periods |
|---|---|---|
| Rebuild | 0.74 (0.70 to 0.79) | 1.63 (1.57 to 1.70) |
| Drop | 0.99 (0.93 to 1.05) | 1.06 (1.01 to 1.13) |
| **Current** | **0.71 (0.68 to 0.74)** | 1.17 (1.11 to 1.23) |

- Dropping at once was the first attempt, and it removed the gain in bursts: the next query paid to build the groups again.
- The current rule keeps the gain in bursts and most of the improvement in periods.

## Where it still loses

- In long periods of large changes, `full` is still faster (1.17).
- With the cost of writes included, `adaptive` loses in both workloads: 1.11 (1.05 to 1.16) in bursts and 1.34 (1.31 to 1.37) in periods.
- P95 is worse than `full` in both (2.64 and 2.23), because the slowest steps are the large changes. Reading a large log costs time even when the planner then recomputes.

## Threshold

`calibrate.py` now compares repair with a rebuild estimated from the same steps. With 60 steps it suggests 0.40; leaving one seed out gives 0.30 or 0.40. The planner still has no default.

## Reproduce

```bash
python -m benchmarks.e1 --rows 100000 --steps 10 --seeds 11 17 23 --sequences 4 --batch-writes --threshold 0.3 --mixed --fractions
python -m benchmarks.e1 --rows 100000 --steps 4 --seeds 11 17 23 --batch-writes --fractions 0.1 0.2 0.3 0.4 0.5
```

The *drop* version was never committed. It differs from the current one only in `Planner._builds_groups`, which returned `False` for every `above_threshold`.
