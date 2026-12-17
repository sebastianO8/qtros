# Usability phase: progress note

Started 2026-12-16 at the PI's direction. Goal: following only the README, someone who does
not know the code can check their setup, run a test, understand the result, compare two
runs, and start a new strategy.

| # | Piece | State |
|---|---|---|
| 1 | README, master plan, getting-started guide, glossary | done |
| 2 | `qtros check`: setup check with fixes | done |
| 3 | Plain-language summary at the top of every result | done |
| 4 | `qtros compare`: runs side by side, with fairness warnings | done |
| 5 | `qtros new-strategy`: working starter strategy | done |
| 6 | Beginner error messages | done |
| 7 | Investigations: exposure cap, partial exit and breakeven, older data | done: [`docs/proposals/usability_phase_findings.md`](../proposals/usability_phase_findings.md) |
| 8 | Follow the README from a fresh copy | done 2026-12-16; problems found were fixed |

## On hold for the PI

- **"Publishable" must require both fair-testing checks.** Approved on 2026-12-16 with one
  named test change, in `tests/test_analytics.py`. A second existing test,
  `tests/test_validation_scoring.py::TestGatesWithValidation::test_without_validation_is_unchanged`,
  asserts the same old behaviour, and the approval says to change no other test. Nothing
  has been changed.

- **Trading costs look about ten times too low.** See the findings document, section 1.

- **A fresh `pip install` breaks one of the seven checks.** It picks up import-linter 2.17, which
  refuses the contract in `pyproject.toml` because it names `qtros.portfolio` and
  `qtros.regime`, planned packages that do not exist. GitHub's checks pass because `uv.lock`
  pins 2.15. The fix is to remove those two names, which is a contract change for the PI.

## Not approved in this phase

Editing protected files, downloading data, pushing to GitHub.
