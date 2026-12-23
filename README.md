# Intent Optimization Protocol (IOP)

**Exact, freshness-aware answers for AI agents that ask the same analytical question again and again.**

The Intent Optimization Protocol is an experimental research project on how an AI agent should answer repeated analytical queries over changing data. The agent sends a small structured *intent* instead of SQL. The executor chooses between full recomputation, a version-checked cache and incremental repair, and every answer names the data snapshot it belongs to.

> **Status: early research.** The executor, cache, group-level repair and a local Model Context Protocol (MCP) server work on synthetic data and on a public retail dataset. The comparison with real agents has not been run, and there are no confirmed performance results to report.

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

IOP is a layer that works over MCP, not a replacement for it.

## Quickstart

Requires Python 3.11 or newer. There are no dependencies: only the standard library is used.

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

## Run the executor benchmarks

```bash
python -m benchmarks.e1 --rows 10000 --steps 20
python -m benchmarks.retail --batches day --max-steps 20
python -m benchmarks.report runs/<run_id>
```

`e1` uses synthetic flights. `retail` replays real sales and cancellations from [Online Retail II](https://doi.org/10.24432/C5CG6D) (Chen, 2012, CC BY 4.0); the first run downloads about 45 MB and converts it. Both replay identical events against every policy and write raw attempts, a summary and an environment manifest to `runs/`.

The [pilot notes](docs/iop/discovery/README.md) show where repair wins and where it loses. So far, it wins when few groups change or when groups are large, and it loses when many small groups change. These runs measure the executor only and are exploratory.

## Correctness first

- **Independent oracle.** `oracle.py` recomputes each answer in plain Python and shares no logic with the executor.
- **Differential testing.** Seeded runs apply random changes and compare the SQL, cached and repaired answers with the oracle.
- **Closed input.** Clients cannot send SQL, functions, paths or revisions. Unknown fields are rejected.
- **Atomic history.** A write, its revision and its log entry commit together or not at all.
- **Explicit failure.** A failed read raises an error instead of returning an old answer.

## Roadmap

| Stage | Status |
|---|---|
| Contract, synthetic scenarios and reference oracle | Done |
| SQLite store and full recomputation | Done |
| Change log, versioned cache and group-level repair | Done |
| Local MCP server and client | Done |
| Executor benchmarks on synthetic and real data | Pilot done |
| Second domain with synthetic orders | Pilot done |
| End-to-end comparison with programmatic tool use | Planned |

Negative results will be reported too.

## Repository layout

| Path | Contents |
|---|---|
| [iop/](iop/) | Validation, store, executor, planner, cache and MCP server |
| [benchmarks/](benchmarks/) | Executor benchmarks on synthetic and real data |
| [oracle.py](oracle.py) | Independent reference calculator |
| [fixtures/scenarios.json](fixtures/scenarios.json) | Synthetic flights, changes and expected answers |
| [tests/](tests/) | Scenario, differential, failure and protocol tests |
| [docs/contract.md](docs/contract.md) | Experimental contract v0.1 |
| [docs/](docs/README.md) | Documentation index |

## Contributing

Questions, counterexamples and related work are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first, and [SECURITY.md](SECURITY.md) to report a vulnerability.

## Author

Created and developed by **Nielsen Castelo Damasceno Dantas** ([@nielsencastelo](https://github.com/nielsencastelo)). To cite the project, see [CITATION.cff](CITATION.cff).

## License

No license has been chosen yet, so no permission to reuse the code is granted at this point.
