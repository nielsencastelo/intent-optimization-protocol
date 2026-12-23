# Decisions

## 2026-12-23: contract v0.2

- An intent now has only the four fields that vary. The constants of v0.1 made a model write more tokens and lose to SQL ([D08](discovery/D08-end-to-end-local-model.md)).
- The v0.1 form is still accepted, because existing clients and `fixtures/scenarios.json` use it. MCP advertises only the short form.
- Both forms become the same `Intent`, so they share cached state. The format of the answer did not change.

## 2026-12-23: end-to-end benchmark and license

- `benchmarks/e2.py` compares six ways for a local model to answer the same questions. See [D08](discovery/D08-end-to-end-local-model.md).
- Raw SQL and the compact intent live in a separate benchmark server, so the production contract did not change.
- Sandboxed programs may answer with `answer` or with their last expression, as in a REPL. Without this, the control failed because of form, not reasoning.
- The project uses the Apache License 2.0.

## 2026-12-23: second domain and bounded log reading

- Column names moved to `iop/domain.py`. `ORDERS` replicates the study on data with fewer, larger groups. The flights contract and its answers did not change.
- Store errors were renamed from `*_flight` to `*_record`. They are not part of the contract.
- `adaptive` stops reading the log as soon as the affected groups exceed the threshold. In that case `changed_groups` in the trace is a lower bound.
- The oracle was not changed. It reads rows by position, so orders only need their query fields renamed.
- Verified: 78 tests, including random changes to orders checked by the oracle.
- Results: [D05](discovery/D05-bounded-log-reading.md) and [D06](discovery/D06-orders-group-size.md). A fixed threshold does not transfer between datasets, so `Planner` still has no default.

## 2026-12-23: large changes, intervals and transport

- Above the threshold, `adaptive` used to rebuild every group each time. It now rebuilds at the first large change and drops the groups if the next one is also large. They are built again at the first change small enough to repair (`state_missing`).
- **Tried and reverted:** dropping the groups at the first large change. It removed the gain when bursts are isolated ([D03](discovery/D03-large-changes.md)).
- Without a threshold, `adaptive` never builds groups, because it would never use them.
- `calibrate.py` compares repair with a rebuild estimated from the same steps and accepts any pilot run.
- Reports include 95% bootstrap intervals for P95 and mean ratios. Whole sequences are resampled, and no interval is shown for fewer than 10.
- Pilot sequences are derived from the pilot seeds (`--sequences`), so the reserved seeds stay untouched.
- Verified: 70 tests and `oracle.py`. Scale, intervals and MCP transport: [D04](discovery/D04-intervals-scale-transport.md).

## 2026-12-23: batched writes and threshold calibration

- `FlightStore.batch()` commits several writes together. A failed write discards the whole batch, even if the caller catches the error, because a partial write could be missing from the log.
- `benchmarks/calibrate.py` suggests a threshold from query time only. The pilot suggests 0.30.
- `Planner` still has no default threshold: the value comes from one machine and one query shape.

Results: [discovery/D02-threshold-and-writes.md](discovery/D02-threshold-and-writes.md).

## 2026-12-23: incremental ranking, lazy state and real data

- `rerank` avoids scanning every group after a repair, and `lazy_state` avoids building groups for one-off intents. Lazy state is off by default: it moves the cost to the first relevant change.
- The author authorized real public data for experiments. Tests and fixtures stay synthetic.
- Online Retail II was chosen because it has real cancellations, timestamps and a clear license. It is downloaded on demand, checked by SHA-256 and never committed.
- The contract did not change. Sales are mapped to it, so the study still covers a single query shape.
- The MCP client now has a timeout, and E1 reports the observed minimum and Python memory.

Results: [discovery/D01-executor-pilot.md](discovery/D01-executor-pilot.md).

## 2026-12-23: planner, MCP server and E1 harness

- Added the change log, `StateCache`, `Planner`, a standard-library MCP server and client, and the E1 pilot benchmark.
- `adaptive` has no default threshold. The contract prefers `full` without an estimate, and the pilot has not fixed a value. The benchmark default of 0.1 is only a starting point.
- An irrelevant change is reported as `hit` with the new snapshot. The trace tells it apart, because `cache_revision` differs from `snapshot`.
- A random `epoch` identifies each history. Without it, loading data into an empty store at revision 0 would match an older cached empty answer.
- Entries are keyed by the full intent, as the contract says. Sharing groups between limits could help, but it would change what the experiment measures.
- Verified: 43 tests and a short E1 run with 10,000 flights and no incorrect answers.

Known limitations:

- Restoring an old copy of a database file while a process keeps its cache can repeat an epoch and revision. Restart the process after a restore.
- The change log grows until `prune_changes` is called; nothing calls it automatically.
- The MCP server was tested only with the client in this repository.
- Memory figures cover the Python heap, not memory owned by SQLite.

## 2026-12-23: public material in English

README, contract, code and docs are in English to reach an international audience. File names under `docs/iop/` follow the author's standard layout. The README states what is not implemented and makes no performance claim.

## 2026-12-23: SQL baseline

- Strict validation, transactional SQLite and the `full` plan, to have an exact baseline before any cache.
- Accepted writes always bump the revision, even when they change no value (for example, canceling twice), as the oracle does.
- Verified: 12 tests, including the ten scenarios and 100 random changes (seed 11), and `oracle.py`.

Interpretations of points the contract leaves open:

- `passenger` accepts only the letters A to Z, without digits.
- Flights are restricted to the same destinations and years as intents.
- If `SUM(cents)` exceeds 64 bits, SQLite fails and the client gets `snapshot_unavailable`, never a rounded value. Not covered by a test.

Open questions: how the trusted authorization scope will be supplied.
