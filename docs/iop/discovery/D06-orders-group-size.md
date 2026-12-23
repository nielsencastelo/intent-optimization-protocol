# D06: second domain and group size (2026-12-23)

**Exploratory results** on pilot seeds, one machine and in-memory SQLite. All 13,680 attempts were correct.

**Question.** Do the conclusions about flights hold for data with fewer, larger groups?

**Hypothesis, stated before the run.** With larger groups, repair pays off even when more groups change, because each change touches a smaller part of the data.

**Method.** 100,000 synthetic orders, ranked by product. Only the average number of orders per product changes. Each changed group receives one write. 12 sequences of 6 steps for each cell, batched writes. Values are the mean time of `repair` divided by that of `full`, **including writes**, with 95% bootstrap intervals.

| Orders per product | 1% of groups changed | 10% | 50% |
|---|---|---|---|
| 10 | 0.29 (0.28 to 0.30) | 1.10 (1.05 to 1.16) | 1.65 (1.60 to 1.71) |
| 50 | 0.10 (0.09 to 0.10) | 0.56 (0.51 to 0.61) | 1.27 (1.22 to 1.33) |
| 200 | 0.05 (0.05 to 0.05) | 0.27 (0.25 to 0.29) | 0.84 (0.82 to 0.88) |
| 1,000 | 0.03 (0.03 to 0.03) | 0.13 (0.13 to 0.14) | 0.51 (0.49 to 0.54) |

## Findings

1. **The hypothesis holds.** With 200 or more orders per product, repair wins even when half of the products change.
2. **The flights result is replicated.** With 10 rows per group, orders behave like flights: repair loses at 10% once writes count.
3. **"Fraction of groups changed" is not enough to predict the best plan.** The size of the groups matters as much.
4. **A fixed threshold does not transfer between datasets.** With 0.3, `adaptive` refused to repair at 50% and took about as long as `full` (query ratio 1.07 and 1.03), although repair took 0.59 and 0.42.

## Limitations

- The total number of rows is fixed, so larger groups also mean fewer groups and fewer writes for the same fraction. The effect of each cannot be separated here.
- One write per changed group favors large groups. Many writes to the same group were not tested.
- The two domains share the same query shape.

## Reproduce

Run once for each group size:

```bash
python -m benchmarks.e1 --domain orders --group-size 200 --rows 100000 --steps 6 --seeds 11 17 23 --sequences 4 --batch-writes --threshold 0.3 --fractions 0.01 0.1 0.5
```

## Next

Replace the fixed threshold with a cost estimate that considers the size of the groups.
