# Contributing

Thank you for your interest. IOP is early-stage research, so counterexamples, questions about the contract and pointers to related work are as useful as code.

The project has no license yet. Please open an issue before preparing a code contribution.

## Ground rules

- Use Python 3.11+ and the standard library only.
- Use synthetic data only. Never include credentials, customer data or real passenger records.
- Keep `oracle.py` independent: production code must not import it.
- Never edit expected results to hide a divergence. Report it with the smallest failing case.
- Do not state performance numbers without the command, environment and raw data behind them.

## Before opening a pull request

Read [the contract](docs/contract.md) and [the invariants](docs/iop/nao-quebrar.md), then run:

```bash
python -m unittest discover -v
python oracle.py
```

Keep changes small, add a test for new behavior and explain known limitations.
