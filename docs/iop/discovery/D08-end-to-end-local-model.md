# D08: end-to-end pilot with a local model (2026-12-23)

**Question.** When a real model reads the question, does IOP answer faster than code with efficient SQL, and which part of the gain comes from the planner?

## Hypotheses, stated before the measured run

They were written after short trials that already pointed the same way, so the run is a check, not an independent confirmation.

1. The model takes seconds and the executor milliseconds, so `iop` and `intent_full` take about the same time end to end.
2. The full intent is longer than the equivalent SQL, so `iop` is not faster than `sql`.
3. `iop_compact`, which asks only for the four fields that vary, is faster than both `sql` and `code_sql`.

## Method

- **Model:** `qwen3.5:9b` (Q4_K_M, digest `56671c2ab938`) in Ollama 0.40.25 on an RTX A2000 12GB, temperature 0, reasoning off. The model ran entirely on the GPU.
- **Workload:** 100,000 synthetic flights and 12 sequences of 10 English questions: 20% new intents, 40% repeats and 40% repeats after 1% of the groups changed. Repeats may use other words.
- **Conditions:** every condition gets the same questions, up to three attempts, its own copy of the data and the same MCP server.
- **Clock:** from the question to a validated structured answer. The prompt was warmed up before each sequence, and writes are not included.
- **Code conditions:** programs run in a warm Docker container without network, host files or privileges.

| Condition | What the model writes | What runs |
|---|---|---|
| `iop` | All seven fields of the intent | Planner |
| `iop_compact` | The four fields that vary; the server fills in the constants | Planner |
| `intent_full` | All seven fields | Full recomputation |
| `sql` | SQL | The query |
| `code_sql` (control) | Python that calls SQL | The query |
| `code_iop` | Python that calls IOP | Planner |

## Result

**Exploratory.** All 720 answers were correct on the first attempt.

| Condition | P50 | P95 | Tool time, P50 | Output tokens, P50 | P95 ratio to `code_sql` (95% interval) |
|---|---|---|---|---|---|
| `iop` | 3,569 ms | 3,611 ms | 2.0 ms | 106 | **1.13 (1.13 to 1.14)** |
| `iop_compact` | 2,493 ms | 2,541 ms | 2.0 ms | 69 | 0.80 (0.79 to 0.80) |
| `intent_full` | 3,607 ms | 3,664 ms | 12.8 ms | 107 | **1.15 (1.14 to 1.16)** |
| `sql` | 3,126 ms | 3,178 ms | 12.5 ms | 93 | 1.00 (0.99 to 1.00) |
| `code_sql` | 3,144 ms | 3,189 ms | 21.4 ms | 91 | control |
| `code_iop` | 2,537 ms | 2,584 ms | 10.8 ms | 70 | 0.81 (0.80 to 0.81) |

## Findings

1. **The planner hardly matters here (hypothesis 1 holds).** It cuts median tool time from 12.8 to 2.0 ms, but the model takes over 2 seconds. End to end, `iop` takes 0.99 times as long as `intent_full`.
2. **The current intent loses to SQL (hypothesis 2 holds).** Its constant fields make the model write more, and `iop` is 14% slower than `sql`.
3. **A compact intent wins (hypothesis 3 holds).** `iop_compact` is 20% faster than both `sql` and `code_sql`. The gain comes from writing fewer tokens, not from cache or repair.
4. **Accuracy does not separate the conditions.** The questions are easy for this model, so there is no evidence that intents are safer than SQL.

## Limitations

- One model, one GPU, one query shape and four question templates. The intervals cover variation between these sequences only, not other models or questions.
- The model has one tool and answers in one turn. Code execution is meant for work with many tools or steps, which this workload does not test.
- With larger data, slower databases or faster models, the planner would weigh more. This was not measured.
- The code prompts were changed three times before the measured run, because the first versions misled the model: the first one got no correct answer in either code condition. Those trials are excluded. The example in the `code_iop` prompt shows the constant fields, which may help it.
- In one excluded trial, a program made up rows after its import failed. The format check rejected them, but it would accept invented rows in the right format.
- The benchmark code was not committed yet when it ran.

## Reproduce

```bash
ollama pull qwen3.5:9b
docker pull python:3.13-alpine
python -m benchmarks.e2 --steps 10 --seeds 11 17 23 --sequences 4
```

## Next

- The contract dropped its constant fields in v0.2. `iop_compact` now stands for the current contract and `iop` for v0.1.
- Where the planner starts to matter end to end: see [D09](D09-when-the-planner-matters.md).
- Test questions with several steps, where code execution should do better.
