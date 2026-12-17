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

## Decisions made 2026-12-17

The PI approved these four, then told the lead to use its own judgement to make the project as
good as it can be. Tests and protected files changed under that instruction are listed here.

- **Trading costs corrected.** Done, and the Asian-session tests run again.
- **"Publishable" requires both fair tests.** Done. One line changed in each of three tests:
  `test_full_sample_passes_when_every_gate_holds`, `test_without_validation_is_unchanged` and
  `test_publishable_single_period_run_never_reads_as_proven`.
- **Import contract no longer names packages that do not exist.** Done.
- **Push to GitHub.** Done with this note.
- **"Take half off, move stop to breakeven".** Done. One protected file changed,
  `src/qtros/domain/orders.py` (adds `ScaleOut`). The engine resolves it in step 2 (ASS-012), and
  the Asian-session strategy uses it as version 1.1.0. Version 1.0.0 gives the same fills as before.
  Result: −37.5%, worse than 1.0.0.
- **Running the same test twice in a day** now says so at once and explains what to do.

- **Older price data** downloaded with the PI's approval: 2010-2017 loaded except 2012, 2018-2022
  sealed. See [`docs/data_periods.md`](../data_periods.md).
