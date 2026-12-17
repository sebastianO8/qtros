# Usability phase: progress note

Started 2026-12-16 at the PI's direction. Goal: following only the README, someone who does
not know the code can check their setup, run a test, understand the result, compare two
runs, and start a new strategy.

| # | Piece | State |
|---|---|---|
| 1 | README, master plan, getting-started guide, glossary | in progress |
| 2 | `qtros check`: setup check with fixes | in progress |
| 3 | Plain-language summary at the top of every result | in progress |
| 4 | `qtros compare`: runs side by side, with fairness warnings | in progress |
| 5 | `qtros new-strategy`: working starter strategy | in progress |
| 6 | Beginner error messages | after 2-5 are merged |
| 7 | Investigations: exposure cap, partial exit and breakeven, older data | done: [`docs/proposals/usability_phase_findings.md`](../proposals/usability_phase_findings.md) |
| 8 | Follow the README from a fresh copy | last |

## On hold for the PI

- **"Publishable" must require both fair-testing checks.** Approved on 2026-12-16 with one
  named test change, in `tests/test_analytics.py`. A second existing test,
  `tests/test_validation_scoring.py::TestGatesWithValidation::test_without_validation_is_unchanged`,
  asserts the same old behaviour, and the approval says to change no other test. Nothing
  has been changed.

- **Trading costs look about ten times too low.** See the findings document, section 1.

## Not approved in this phase

Editing protected files, downloading data, pushing to GitHub.
