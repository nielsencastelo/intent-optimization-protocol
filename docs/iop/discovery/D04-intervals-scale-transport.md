# D04: intervals, one million flights and MCP transport (2026-12-23)

**Exploratory results** on pilot seeds, one machine and in-memory SQLite unless noted. Every answer was correct.

## P95 ratio with intervals

100,000 synthetic flights, 12 independent sequences of 10 steps, batched writes. P95 of `repair` divided by P95 of `full`, with 95% intervals from 10,000 resamples of whole sequences.

| Groups changed | Query | Query + writes |
|---|---|---|
| 0.1% | 0.05 (0.04 to 0.06) | 0.07 (0.05 to 0.10) |
| 1% | 0.13 (0.11 to 0.24) | 0.31 (0.26 to 0.40) |
| 10% | 0.88 (0.77 to 1.04), inconclusive | **1.17 (1.09 to 1.36)**, repair loses |

Lazy state has a worse P95 than `full` in these cases (1.65 to 1.76 for the query), because one step in ten builds the groups. Its P50 matches `adaptive`.

## One million flights

One sequence of 6 steps per row, so there are no intervals.

| Groups changed | `full` P50 | `repair` P50 | Ratio, query | Ratio, query + writes |
|---|---|---|---|---|
| 0.1% | 84.28 ms | 3.71 ms | 0.05 | 0.07 |
| 1% | 82.24 ms | 13.45 ms | 0.16 | 0.34 |
| 10% | 79.97 ms | 80.09 ms | 0.99 | 1.16 |

The shape is the same as with 100,000 flights. The groups of one intent take about 17 MiB of Python memory.

## Local MCP transport

300 calls per cell, 100,000 flights in a database file.

| Plan | In process, P50 | Over MCP stdio, P50 |
|---|---|---|
| `hit` | 0.10 ms | 0.34 ms |
| `full` | 11.12 ms | 11.27 ms |

A call sends about 210 bytes and receives about 720. This covers local transport only, without a model or a network.

## Reproduce

```bash
python -m benchmarks.e1 --rows 100000 --steps 10 --seeds 11 17 23 --sequences 4 --batch-writes --threshold 0.15 --fractions 0.001 0.01 0.1
python -m benchmarks.e1 --rows 1000000 --steps 6 --seeds 11 --batch-writes --threshold 0.15 --fractions 0.001 0.01 0.1
python -m benchmarks.transport
```

The first two ran on the *drop* version described in [D03](D03-large-changes.md). `repair` and `full` are the same in all versions.
