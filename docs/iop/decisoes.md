# Decisions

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
- The MCP client has no timeout. The server was tested only with this client.
- E1 has no offline minimum-cost control and does not measure peak memory yet.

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

Open questions: license; how the trusted authorization scope will be supplied.
