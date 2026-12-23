# `iop` module

Validates an intent and answers it exactly over a local SQLite snapshot, by recomputation, cache or repair. Code: [iop/](../../iop/). Tests: [tests/](../../tests/). Benchmarks: [benchmarks/](../../benchmarks/).

Order of authority: tests, then code, then documentation.

| Document | Contents |
|---|---|
| [nao-quebrar.md](nao-quebrar.md) | Invariants. Read before changing code |
| [arquitetura.md](arquitetura.md) | Code map, flow and query plan |
| [decisoes.md](decisoes.md) | Decisions and open questions, newest first |
| [discovery/](discovery/README.md) | Experiments and their results |

Not implemented: programmatic tool use in a sandbox, model integration, remote transport and a second domain.
