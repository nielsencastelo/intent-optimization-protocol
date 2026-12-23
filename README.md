# Intent Optimization Protocol (IOP)

[![Tests](https://github.com/nielsencastelo/intent-optimization-protocol/actions/workflows/tests.yml/badge.svg)](https://github.com/nielsencastelo/intent-optimization-protocol/actions/workflows/tests.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)
![Status: early research](https://img.shields.io/badge/status-early%20research-orange)

**Exact, freshness-aware answers for AI agents that ask the same analytical question again and again.**

AI agents often repeat an analytical query while the data underneath keeps changing. With IOP, the agent sends a small structured *intent* instead of SQL. A planner then recomputes the answer, reuses a version-checked cache or repairs only what changed. Every answer is exact and names the data snapshot it belongs to.

[Quickstart](#quickstart) · [MCP server](#use-it-from-an-mcp-client) · [Pilot results](#pilot-results) · [Limitations](#limitations) · [Documentation](docs/README.md)

> **Status: early research.** The executor, planner and local Model Context Protocol (MCP) server work on synthetic data and on a public retail dataset. All results so far are exploratory, including a first end-to-end comparison with a local model.

## Why it matters

Caching the visible answer is not enough. Take a top-2 ranking of passengers with more than one completed flight to London:

| | #1 | #2 |
|---|---|---|
| Before | A, 1000 | B, 1000 |
| After A cancels one flight | B, 1000 | **D, 900** |

D enters the ranking although nothing about D changed. A cache holding only the top two rows cannot know that. The options are to recompute everything, or to keep enough state to repair the answer exactly.

**Research question:** when does choosing between recomputation, cache and repair reduce end-to-end P95 latency compared with an agent that already uses efficient SQL, while keeping every answer exact?

## How it works

```mermaid
flowchart LR
    A[AI agent] -->|structured intent| V[Strict validation]
    V --> P{Planner}
    P -->|no usable state| F[Full recomputation]
    P -->|nothing relevant changed| H[Cache hit]
    P -->|few groups changed| R[Group-level repair]
    F --> S[(SQLite snapshot + change log)]
    H --> S
    R --> S
    S --> O[Exact rows + snapshot revision]
```

Every write stores its before and after images in a change log, in the same transaction. The planner uses the log to find the affected groups, reads only those again and rebuilds the ranking. If the log has a gap, it recomputes everything.

| Plan | When it is used | What it reads |
|---|---|---|
| `full` | No usable state, or too much changed | All rows that match the intent |
| `hit` | Nothing relevant changed | At most the change log |
| `repair` | Few groups changed | The change log and the affected groups |

IOP is a layer that works over MCP, not a replacement for it.

### An intent

```json
{
  "version": 1,
  "metric": "completed_spend",
  "destination": "LON",
  "year": 2026,
  "count_gt": 1,
  "limit": 2,
  "freshness": "exact"
}
```

This asks for the two passengers who spent the most on completed flights to London in 2026, among those with more than one such flight. The [contract](docs/contract.md) defines every field and rule.

## Quickstart

Requires Python 3.11 or newer. Only the standard library is used, so there is nothing else to install.

```bash
git clone https://github.com/nielsencastelo/intent-optimization-protocol.git
cd intent-optimization-protocol
```

```python
import json
from iop.planner import Planner
from iop.store import FlightStore

with open("fixtures/scenarios.json", encoding="utf-8") as file:
    data = json.load(file)

with FlightStore(":memory:") as store:
    store.load(data["flights"])
    planner = Planner(store, repair_threshold=0.25)  # illustrative threshold
    print(planner.answer(data["intent"]))
    store.cancel(2)  # passenger A cancels a flight
    print(planner.answer(data["intent"]))
```

The first answer is computed in full. After the cancellation, only passenger A is read again:

```text
{'version': 1, 'snapshot': 0, 'plan': 'full', 'rows': [['A', 2, 1000], ['B', 2, 1000]], 'fallback_reason': None}
{'version': 1, 'snapshot': 1, 'plan': 'repair', 'rows': [['B', 2, 1000], ['D', 2, 900]], 'fallback_reason': None}
```

Run the checks:

```bash
python -m unittest discover -v
python oracle.py
```

## Use it from an MCP client

The server speaks MCP over stdio and exposes `iop_query`, `iop_query_full` and `iop_revision`. Many clients accept a configuration like this one:

```json
{
  "mcpServers": {
    "iop": {
      "command": "python",
      "args": ["-m", "iop.mcp_server", "--load", "fixtures/scenarios.json"],
      "cwd": "/path/to/intent-optimization-protocol"
    }
  }
}
```

If your client does not support `cwd`, set `PYTHONPATH` to the repository and use an absolute path in `--load`. Without `--repair-threshold`, the server recomputes after any relevant change.

## Pilot results

Values are the time of `repair` divided by the time of full recomputation, **including the cost of writing the change log**. Below 1, repair is faster.

**Real data.** Sales and cancellations from [Online Retail II](https://doi.org/10.24432/C5CG6D) (Chen, 2012, CC BY 4.0), replayed in their original order with one query after each period. Median of paired steps:

| Query every | Groups changed | Ratio |
|---|---|---|
| Hour | 0.18% | 0.13 |
| Day | 1.78% | 0.68 |
| Week | 10.69% | 1.16 (repair loses) |

**Synthetic orders.** 100,000 orders, ratio of mean times:

| Orders per product | 1% of products changed | 10% | 50% |
|---|---|---|---|
| 10 | 0.29 | 1.10 (loses) | 1.65 (loses) |
| 50 | 0.10 | 0.56 | 1.27 (loses) |
| 200 | 0.05 | 0.27 | 0.84 |
| 1,000 | 0.03 | 0.13 | 0.51 |

Repair wins when few groups change or when groups are large. It loses when many small groups change. No incorrect answer was found in these runs.

These numbers come from one machine and in-memory SQLite, and they measure the executor only.

**End to end with a local model.** A 9B model answered 120 questions per condition over 100,000 flights. All answers were correct.

| What the model writes | P95 | Ratio to code with SQL |
|---|---|---|
| Python that calls SQL (control) | 3,189 ms | 1.00 |
| SQL | 3,178 ms | 1.00 |
| Full intent (current contract) | 3,611 ms | 1.13 (loses) |
| Compact intent (experimental) | 2,541 ms | 0.80 |

The model takes seconds and the query milliseconds, so at this scale the planner saves only about 1% of the total time. The compact intent wins because the model writes fewer tokens. See [D08](docs/iop/discovery/D08-end-to-end-local-model.md) for the method and its limits.

The [pilot notes](docs/iop/discovery/README.md) give the method, confidence intervals where available, and the negative results.

### Run the benchmarks

```bash
python -m benchmarks.e1 --rows 10000 --steps 20
python -m benchmarks.retail --batches day --max-steps 20
python -m benchmarks.report runs/<run_id>
```

`e1` uses synthetic data. `retail` downloads about 45 MB on its first run. Both replay identical events against every policy and write raw attempts, a summary and an environment manifest to `runs/`. The end-to-end benchmark, `python -m benchmarks.e2`, also needs Ollama and Docker.

## Correctness first

- **Independent oracle.** `oracle.py` recomputes each answer in plain Python and shares no logic with the executor.
- **Differential testing.** Seeded runs apply random changes and compare the SQL, cached and repaired answers with the oracle.
- **Closed input.** Clients cannot send SQL, functions, paths or revisions. Unknown fields are rejected.
- **Atomic history.** A write, its revision and its log entry commit together or not at all.
- **Explicit failure.** A failed read raises an error instead of returning an old answer.

## Limitations

- **One query shape:** a filtered top-k ranking by sum, with a minimum count, in two domains (flights and orders).
- **One model:** the end-to-end pilot used a single local model and simple, single-step questions.
- **Local only:** one process, one SQLite database and MCP over stdio. There is no remote transport or multi-user authorization.
- **Manual threshold:** the planner uses a fixed repair threshold, and the pilot shows that one value does not fit every dataset.
- **Narrow baseline:** full recomputation uses a covering index, but no other database or materialized view has been compared.

## Roadmap

| Stage | Status |
|---|---|
| Contract, synthetic scenarios and reference oracle | Done |
| SQLite store, change log, cache and group-level repair | Done |
| Local MCP server and client | Done |
| Executor benchmarks on synthetic and real data | Pilot done |
| Second domain with synthetic orders | Pilot done |
| Cost estimate in place of the fixed threshold | Next |
| End-to-end comparison with a local model and sandboxed code | Pilot done |
| Confirmatory run with a frozen design | Planned |

## Repository layout

| Path | Contents |
|---|---|
| [iop/](iop/) | Validation, store, executor, planner, cache and MCP server |
| [benchmarks/](benchmarks/) | Workload replay, calibration, bootstrap intervals and transport cost |
| [oracle.py](oracle.py) | Independent reference calculator |
| [fixtures/scenarios.json](fixtures/scenarios.json) | Synthetic flights, changes and expected answers |
| [tests/](tests/) | Scenario, differential, failure and protocol tests |
| [docs/contract.md](docs/contract.md) | Experimental contract v0.1 |
| [docs/](docs/README.md) | Documentation index |

## Contributing

Questions, counterexamples and related work are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first, and [SECURITY.md](SECURITY.md) to report a vulnerability.

## Author and citation

Created and developed by **Nielsen Castelo Damasceno Dantas** ([@nielsencastelo](https://github.com/nielsencastelo)). To cite the project, see [CITATION.cff](CITATION.cff).

## License

Copyright 2026 Nielsen Castelo Damasceno Dantas. Licensed under the [Apache License 2.0](LICENSE).
