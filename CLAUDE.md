# QTROS — rules for AI coding agents

The governing document is [`docs/plans/master_automation_plan.md`](docs/plans/master_automation_plan.md).
Where this file and the plan disagree, the plan wins. These are the rules most likely to
matter in any given session.

## The gate (directive A1)

After any change to a `.py` file, run all seven checks. Every one must exit 0.

```bash
source .venv/bin/activate && python scripts/check_sources.py && python scripts/check_regression_tests.py && python -m pytest -q && lint-imports && ruff check . && ruff format --check . && mypy
```

## Tests (directive A2)

- Never modify, delete, skip, xfail, or weaken an existing test to make it pass.
- A failing test is a finding. Report the test name and the exact error, then stop. The
  only permitted action is reverting your own uncommitted change that caused it.
- If a test's expectation looks wrong, report it and propose the change. Do not make it.
- Any test marked `@pytest.mark.regression` is append-only, wherever it lives.
  `scripts/check_regression_tests.py` enforces this against `tests/regression_baseline.txt`.
- New tests are always welcome. A test counts as existing once it is committed.

## Protected files (directive A3)

| Tier | Files | Rule |
|---|---|---|
| Propose-only | `src/qtros/domain/money.py`, `src/qtros/engine/context.py`, `src/qtros/engine/portfolio.py`, `src/qtros/domain/orders.py` | Never edited by an agent. Write the proposed diff in the reply; the PI applies it or signs it off. |
| Sign-off required | `src/qtros/domain/execution.py`, `src/qtros/execution/friction.py`, `src/qtros/execution/broker.py` | May be edited only after explicit PI approval in the same session. |

Both tiers include formatting, import order, and docstrings.

## Lint and formatting

- Run fixers (`ruff check --fix`, `ruff format`) only on the files you changed. Never run
  them over protected files.
- Read-only checks still cover protected files. If one fails there, report it. With PI
  approval, the fix lands as its own commit: formatting only, no logic change, all seven
  checks green before and after.

## Data and publishing

- The repository is public. Never commit vendor market data; `data_lake/` and `results/`
  are gitignored.
- Commit or push only when the PI asks.
