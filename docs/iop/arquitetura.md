# Architecture

| File | Responsibility |
|---|---|
| `iop/intent.py` | `parse_intent`: strict validation into a frozen `Intent` |
| `iop/store.py` | `FlightStore`: schema, transactional writes, `batch()`, change log, `snapshot()` |
| `iop/executor.py` | `execute`: full plan and response; `explain`: query plan |
| `iop/cache.py` | `StateCache`: bounded LRU that refuses older revisions |
| `iop/planner.py` | `Planner`: policies, authorization, decision and repair |
| `iop/mcp_server.py` | MCP over stdio: `iop_query`, `iop_query_full`, `iop_revision` |
| `iop/mcp_client.py` | Minimal client that counts transport bytes |
| `benchmarks/replay.py` | Paired replay engine: methods, raw log, summary, memory |
| `benchmarks/e1.py` | Synthetic workload |
| `benchmarks/retail.py` | Real sales and cancellations mapped to the contract |
| `benchmarks/calibrate.py` | Threshold suggestion from pilot runs |
| `benchmarks/report.py` | Markdown tables computed from the raw log |
| `iop/errors.py` | Errors with a stable `code` |

Flow: `Planner.answer` → `parse_intent` → authorization → `store.snapshot()` (pins the snapshot) → cache lookup → decision → `full`, `hit` or `repair` → publication → response. `execute` skips the planner and always recomputes.

## Decision

| Situation | Plan | `fallback_reason` |
|---|---|---|
| No cached state, or policy `full` | `full` | `null` |
| Same revision, or only irrelevant changes | `hit` | `null` |
| Different history (`epoch`) | `full` | `history_changed` |
| Reader older than the cache | `full` | `older_snapshot` |
| Policy `invalidate` and a new revision | `full` | `invalidated` |
| Gap in the log | `full` | `log_incomplete` |
| Log cannot be read | `full` | `log_unavailable` |
| Lazy state, first relevant change | `full` | `state_missing` |
| `adaptive` without a threshold | `full` | `no_estimate` |
| `adaptive` above the threshold | `full` | `above_threshold` |
| Otherwise | `repair` | `null` |

`repair` and `adaptive` keep every group, so their cold run costs more than the plain ranking query. With `lazy_state=True` the first answer costs the same as `full`, and the groups are built at the first relevant change.

After a repair, `rerank` decides the ranking from the affected groups and the previous rows. It scans every group only if the previous last row is no longer a valid boundary. Entries are keyed by the full intent: a different `limit` starts cold.

## Connections

Each `FlightStore` owns one connection. File databases use WAL, so a reader keeps its snapshot while another connection writes.

## Query plan

`explain()` output with SQLite 3.50.4 (the wording may vary by version):

```text
SEARCH flights USING COVERING INDEX flights_completed_spend (destination=? AND year=?)
USE TEMP B-TREE FOR ORDER BY
```

The index `(destination, year, passenger, cents) WHERE completed = 1` covers the query, so the table is not read. Rows arrive grouped by passenger, so grouping needs no temporary structure. Only the final ranking is sorted, because it depends on the computed sums.
