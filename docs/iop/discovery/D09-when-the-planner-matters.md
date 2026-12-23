# D09: when does the planner matter end to end? (2026-12-23)

**Question.** In [D08](D08-end-to-end-local-model.md) the planner saved about 1% of the total time. At what data size and model speed does it become noticeable?

## Hypothesis, stated before the run

The planner saves query time only, so its share grows with the number of rows and shrinks with model time. Dividing the expected query savings (about 10 ms for 100,000 flights, 80 ms for 1 million and 250 ms for 3 million) by the model time seen in short trials gives these predictions for `iop_compact` / `compact_full` at P50:

| Flights | `qwen3.5:9b`, about 2.5 s | `qwen3:4b-instruct`, about 0.8 s |
|---|---|---|
| 100,000 | 0.99 | 0.99 |
| 1,000,000 | 0.97 | 0.91 |
| 3,000,000 | 0.91 | 0.76 |

## Status: paused

Three of six measurements are complete (12 sequences of 5 questions each). The others were interrupted and must run again from the start. Partial, exploratory results for `iop_compact` / `compact_full`, with 95% intervals:

| Flights | Model | P50 | P95 |
|---|---|---|---|
| 100,000 | `qwen3:4b-instruct` | 0.99 (0.98 to 1.00) | 1.01 (0.98 to 1.05) |
| 100,000 | `qwen3.5:9b` | 1.00 (0.99 to 1.01) | 1.00 (1.00 to 1.00) |
| 1,000,000 | `qwen3:4b-instruct` | 1.07 (0.80 to 1.10), inconclusive | 1.08 (0.90 to 1.16) |

- With 1 million flights, model time varied by about 150 ms between sequences, more than the expected saving. The cause is unknown.
- The first question of each intent is slower with the planner (213 against 107 ms of tool time, P50), because it builds the groups for later repairs.
- With `qwen3:4b-instruct`, SQL gave 3 wrong answers of 60 in a valid format in each of the two runs, and needed a retry in 59 of 60. Both intent conditions were always correct.

To continue: run 1,000,000 flights with `qwen3.5:9b`, then 3,000,000 with both models. If the noise persists, alternate the methods at every question and report both designs.

```bash
python -m benchmarks.e2 --model qwen3.5:9b --rows 1000000 --steps 5 --seeds 11 17 23 --sequences 4 --methods iop_compact compact_full sql
```
