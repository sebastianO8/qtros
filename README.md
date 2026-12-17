# QTROS: a backtesting system built to catch its own mistakes

QTROS (Quantitative Trading Research OS) is a Python system for testing trading ideas
against historical market data. It answers one question: *if I had followed this
rule in the past, what would have happened?* It is designed to make the common ways
backtests produce believable but wrong answers either impossible or loud.

It currently trades one currency pair (Australian dollar / Japanese yen, AUD/JPY) on
five-minute bars, with two strategies: a reference strategy, and a port of the
Asian-session strategy I first tested as a single script.

**Status in one paragraph.** The full pipeline works: price files are loaded, checked for
quality, run through a simulated broker with risk limits, scored against written pass/fail
rules, and saved as a report that starts with a plain-language summary. **No strategy here has
been shown to make money.** The main one, an Asian-session idea, lost 29.9% over 2023–2025 and
50.0% over 2013–2017, years it was not designed on. It lost money even before trading costs.

**New here?** Start with [Use it](#use-it). Words you don't know are in the
[glossary](docs/glossary.md), and the [getting-started guide](docs/getting_started.md)
explains how to read a result and write your own strategy.

---

## Why I built it

Before this project I backtested an AUD/JPY trading idea as a single Python script,
translated from a TradingView strategy and run on 2023–2025 one-minute data. The
numbers looked reasonable. The design notes in this repository record what went wrong
in that first round, which the code calls "Cycle 1":

- Partial exits changed the account balance without being recorded as trades, so the
  trade log and the balance disagreed.
- A data file's time zone was guessed instead of declared, and daylight-saving changes
  shifted session times. One of these cost an evening of debugging.
- The same idea that looked profitable on five-minute bars lost money on fifteen-minute
  bars, so the bar interval had to be treated as part of a strategy's identity.

None of those mistakes crashed anything. They produced plausible numbers. I wanted a
system where each of those failure types is either structurally impossible or stops
the run with an error, so that a good-looking result has earned some trust.

---

## The rules it enforces

Each rule below is enforced by code, not by convention. File paths are under
`src/qtros/`.

### 1. No looking into the future

A decision made at the close of bar *T* can see bar *T*'s prices, but every indicator
it reads was computed only through bar *T − 1*. The resulting order fills at the
**open of bar *T + 1***, never at the price the decision was based on.

| What | Where |
|---|---|
| Indicators are read from the previous row; the one-bar lag is a single named constant | `engine/context.py` → `BarContextFactory.feature_row_for`, `AVAILABILITY_LAG_BARS` |
| A data frame that was already shifted is refused, so features can't silently become two bars stale | `engine/context.py` → `BarContextFactory._guard_shift` |
| A data frame that hasn't passed the look-ahead audit is refused | `engine/context.py` → `BarContextFactory._guard_audit` |
| The audit recomputes every indicator on shortened history and fails if any past value changes | `features/lag_audit.py` → `LagAuditor.audit` |
| The audit is itself tested against a deliberately cheating indicator and must catch it | `features/lag_audit.py` → `verify_detector`; `tests/test_lag_audit.py` |
| A strategy may only read indicators produced by a registered, audited transform | `alpha/base.py` → `verify_feature_provenance` |
| Orders fill at the next bar's open; no decision is taken on the final bar | `execution/broker.py` → `SimulatedBroker._reference_price`; `engine/context.py` → `BarContextFactory.last_decision_index` |

### 2. Realistic trading costs

Every fill pays half the bid–ask spread, slippage that always works against the
trader, and commission. Each cost is recorded separately so you can see which one
killed an idea.

| What | Where |
|---|---|
| Negative slippage is refused; turning all costs off requires an explicit acknowledgement flag | `execution/friction.py` → `StandardFrictionModel.__post_init__` |
| Fill prices are moved against the trader and rounded to the price grid against the trader | `execution/broker.py` → `SimulatedBroker._apply_adverse_adjustment`; `domain/instrument.py` → `InstrumentSpec.round_price` |
| Spread and slippage costs are measured from the price actually received, not the price intended | `execution/broker.py` → `SimulatedBroker._derive_implicit_costs` |

### 3. Exact accounting

All money is stored as exact decimals, rounded to the nearest 0.01 of the quote
currency with banker's rounding. Cash can change only by booking a recorded fill. At
the end of every run, the sum of every fill's cash change must equal the change in the
account balance **exactly**. A difference of 0.01 yen fails the run.

| What | Where |
|---|---|
| Every value is rounded before it is stored; split costs add back to the original exactly | `domain/money.py` → `quantize_money`, `apportion` |
| The single function that moves cash | `engine/portfolio.py` → `Portfolio._book` |
| Each fill checks its own accounting identity | `domain/execution.py` → `ExecutionFill.assert_internally_consistent` |
| End-of-run reconciliation with zero tolerance; the run raises if it fails | `engine/portfolio.py` → `Portfolio.reconcile`; `engine/backtester.py` → `Backtester.run` |
| Config files reject floating-point numbers for money, so precision can't be lost when a file is read | `configuration/models/base.py` → `reject_float_input` |

### 4. Drawdown is measured at the worst price inside each bar

Drawdown is the drop from the account's highest value. A bar's closing price can hide
how bad it got during the bar. After each bar, the risk engine values any open
position at the bar's **low** (for a long position) or **high** (for a short one).
That is the number a funded trading account would be judged on. If the drop from the
peak reaches the limit (10% in the current config), new trades are blocked. Exits are
still allowed, so an open position can always be closed.

| What | Where |
|---|---|
| Worst intrabar value of the account | `risk/engine.py` → `RiskEngine.adverse_extreme` |
| Measured against the peak *before* the bar, then the peak is updated | `risk/engine.py` → `RiskEngine.on_bar_close` |
| New entries refused while halted; exits always allowed | `risk/engine.py` → `RiskEngine._approve_entry`, `RiskEngine._approve_exit` |

### Other safeguards

- **When one bar touches both the stop and the target, the stop wins.** Price data
  can't say which came first, so the system assumes the worse case. If price gaps past
  a stop, the fill is at that bar's opening price, not the stop price.
  `execution/broker.py` → `SimulatedBroker.resolve_protective_exit`, `SimulatedBroker._stop_trigger`.
- **Every order must pass the risk engine.** An approved order can't be constructed
  without a token that only the risk engine uses.
  `domain/orders.py` → `ApprovedOrder.__post_init__`; `risk/engine.py` → `RiskEngine._mint`;
  checked by `tests/test_risk.py::TestApprovalTokenIsConfinedToRisk`.
- **Position size limits reject, never shrink.** A hard maximum lot size and a cap on
  total exposure as a multiple of the account. An order over either limit is refused,
  not resized. `risk/limits.py` → `MaxLotRule`, `MaxNotionalExposureRule`.
- **Bad data stops the run.** Duplicates, impossible prices, or out-of-order bars
  always refuse the run. Missing bars refuse it unless the data source declares a
  tolerance and the run stays within it. Every run writes the gap counts to
  `coverage.json` either way. An operator override stamps the result as not
  publishable. Bars that appear while the market should be closed are counted and
  flagged, since a wrong time zone produces them. Ambiguous daylight-saving
  timestamps raise an error instead of being guessed.
  `workflow.py` → `load_bars`; `data/coverage.py` → `analyze_coverage`;
  `domain/timekeeping/calendar.py` → `localize`.
- **Results are reproducible.** Every run records a fingerprint of its configuration,
  a fingerprint of the exact data, and the code version. A run from uncommitted code
  is stamped untrusted. `configuration/hashing.py` → `compute_hashes`;
  `persistence/writer.py` → `RunWriter.write`.
- **Layers can't reach around each other.** For example, only one module may talk to
  the database. These rules are enforced by `import-linter` contracts in `pyproject.toml`.

---

## Use it

You need Python 3.11 or newer (3.12 is what it is tested on) and git. Type the commands in a
terminal, one at a time.

### 1. Install

```bash
git clone https://github.com/sebastianO8/qtros.git
cd qtros
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Each time you open a new terminal, go back to the `qtros` folder and run
`source .venv/bin/activate` again.

### 2. Get price data

Price data is not included, because it belongs to the vendor.

1. Go to [HistData's AUD/JPY one-minute page](https://www.histdata.com/download-free-forex-historical-data/?/ascii/1-minute-bar-quotes/audjpy)
   and download the full-year files for 2023, 2024 and 2025 ("Generic ASCII" format).
2. Unzip them and put the three `DAT_ASCII_AUDJPY_M1_*.csv` files in
   `data_lake/raw/histdata_audjpy_m1/`. Create that folder if it isn't there.
3. Load them:

```bash
qtros ingest histdata_audjpy_m1
```

The same page has older years, back to 2002. They are optional. Before using them, read
[which data may be used for what](docs/data_periods.md).

### 3. Check your setup

```bash
qtros check
```

It lists anything missing, how to fix it, and the next command to run. It changes nothing, so
you can run it any time something seems wrong.

### 4. Run a test

```bash
qtros run histdata_audjpy_sweep_validation_2023_2025
```

This tests the Asian-session strategy over three years, then again on separate periods to see
whether the result holds up. It prints a summary: what was tested, whether it made or lost
money, whether you can trust the result, and why it passed or failed.

The full report is `report.html` inside the folder named on the `written` line. Open it in a
browser.

### 5. Compare runs

Run a second test, then list your saved runs:

```bash
qtros run histdata_audjpy_sweep_2023_2025
qtros compare
```

`qtros compare` on its own lists every saved run and shows an example command. Give it the last
8 characters of two or more run names to see them side by side, with a warning for anything that
makes the comparison unfair.

### 6. Start your own strategy

```bash
qtros new-strategy my_first_idea
```

This creates a small working example with its settings and tests, and prints the next commands.
It is there to be edited, not because it is expected to make money. See the
[guide](docs/getting_started.md#write-your-own-strategy).

### All commands

| Command | What it does |
|---|---|
| `qtros check` | Says whether everything is ready, and how to fix what isn't |
| `qtros ingest SOURCE` | Loads downloaded price files |
| `qtros run BACKTEST` | Runs a test and saves the result |
| `qtros compare [RUNS]` | Shows saved runs side by side |
| `qtros new-strategy NAME` | Creates a starter strategy |
| `qtros validate BACKTEST` | Checks one backtest's settings without running it |
| `qtros registry` | Rebuilds [`docs/registry.md`](docs/registry.md), the table of all runs in `results/` |

Add `--help` to any of them for its options.

---

## Current status

### First real-data run: reference strategy (12 October 2026)

Run `20261012-AUDJPY_VWAP_PULLBACK-d06f887b`, from commit `65a724b`, on HistData.com
AUD/JPY one-minute data for 2023–2025. Artifacts are in
[`docs/first_real_run/`](docs/first_real_run/).

| Step | Result |
|---|---|
| Ingestion | 1,067,161 one-minute rows read, 0 rejected, aggregated to 214,089 five-minute bars |
| Data quality gate | **Refused the run.** 805 unexpected gaps, about 4.4% of expected bars missing. I confirmed in the raw vendor file that the holes are in the data itself, for example no rows from 12:00 to 14:59 on 7 July 2023. |
| Run with `--allow-gaps` | Completed and stamped **not publishable** |
| Look-ahead audit | Passed on all 5 indicator columns |
| Trades | **0.** The volume-weighted price (VWAP) was undefined on every bar because this data has no volume, so the strategy never got a signal |
| Reconciliation | Passed, 0 fills, 0.00 discrepancy |
| Gates | `INSUFFICIENT_SAMPLE`: 0 of the 400 trades required |

![Report from the first real-data run](docs/first_real_run/report.png)

**This is the system working, not a strategy result.** Two safeguards fired on real
data: the data-quality gate refused incomplete data, and the indicator layer refused
to invent volume. The run says nothing about whether the strategy is any good.

Getting to this run found three problems:

1. **The vendor's documented time zone is wrong for these files.** HistData says its
   timestamps are Eastern Standard Time with no daylight saving. In fact five US jobs
   reports, released at 08:30 New York time, all spike at 08:30 on the file's clock,
   summer and winter alike. The files follow New York local time with daylight saving.
   Reading them as fixed EST would have put every summer bar an hour late. My first
   script made that same assumption. The source config now declares the right zone,
   and a test covers a summer and a winter bar.
2. **Any data source without volume had every row rejected.** This was a null-safety
   mistake in the bad-bar check. It is fixed, with regression tests in
   `tests/test_aggregation.py`.
3. **The data-quality gate could not see the time-zone error.** It checked for missing
   bars, not for bars that appear while the market is supposed to be closed. With the
   correct time zone, 287 bars fall in closed time, mostly thin Christmas Day trading.
   With the wrong one, 1,163 do. The gate now counts and flags these bars.

This run predates the declared gap tolerance and the 2023 holidays, both added later the
same day. Re-run today, the same data would pass the gate without an override.

### Second real-data run: Asian-session sweep (12 October 2026)

Run `20261012-AUDJPY_ASIAN_SWEEP-42af60d1`, from commit `1c267d3`, on the same
HistData.com data. This is a port of the strategy from my original script. Price trades
beyond the Asian-session range (19:00–04:00 New York), then closes back inside it, and
the strategy fades the move. This version does not include the original's 50% partial exit
at 1R or its move-to-breakeven stop, which the engine could not do at the time (version 1.1.0
has both; see the fourth run below). The module docstring of
`src/qtros/alpha/strategies/audjpy_asian_sweep.py` lists every difference from the
original. Artifacts are in [`docs/asian_sweep_run/`](docs/asian_sweep_run/).

| Step | Result |
|---|---|
| Data quality gate | Accepted. 4.30% of expected bars missing, under the source's declared 5% tolerance. 367 closed-market bars flagged. |
| Look-ahead audit | Passed on all indicator columns |
| Signals | 47 entry signals from January to March 2023. The 10× exposure cap refused 25 as too leveraged, and 22 were traded. |
| Trades | 8 winners, 14 losers. Profit factor 0.71. |
| Result | −¥4,794 on ¥100,000 (−4.8%), after ¥572 of trading costs |
| Drawdown halt | On 31 March 2023 the account fell 10.02% below its ¥106,224 peak at the worst price inside a bar. The halt lasts for the rest of the run, so nothing traded after that date. |
| Gates | **FAIL.** Maximum drawdown 10.37% is over the 10% limit. The top five trades made 77.6% of all gross profit, over the 60% limit. 22 trades is far below the 400 required. |
| Reconciliation | Passed, 44 fills, 0.00 discrepancy |

![Report from the Asian-session sweep run](docs/asian_sweep_run/report.png)

**What this shows, and what it doesn't.** It shows the risk rules working on real
trades. The exposure cap refused more than half the signals, and the drawdown limit
stopped trading after a 10% loss. It does not show whether the idea works. The run
effectively covers three months, and 22 trades is too few to judge. The strategy was
also developed on this same 2023–2025 data, so even a good result here would be
in-sample.

Two choices behind this run were made after looking at the data, and are recorded in
the config files that hold them. The 5% gap tolerance was set after the first run
measured 4.4% missing. The exposure cap was raised from 3× to 10× before this run, but
after the reference strategy's results.

### Third real-data run: the full three years, with fair testing (14 December 2026)

Run `20261214-AUDJPY_ASIAN_SWEEP-d489f900`, with the same strategy and data. The drawdown halt was
turned off so that the run covered the whole period. The 10% drawdown *rule* still applied to
the score.

**This run, and the two above, used trading costs about ten times too low.** The spread had been
entered in pips where the system expects ticks. It was corrected on 17 December 2026 to 1.5 pips
with no separate commission, and the test was run again as `20261217-AUDJPY_ASIAN_SWEEP-e6a5763f`.

| | Old costs (too low) | Corrected costs |
|---|---|---|
| Full period, 2023–2025, on ¥100,000 | 212 trades, −¥18,146 (−18.1%) | 212 trades, −¥29,862 (−29.9%) |
| Biggest fall (limit 10%) | 28.1% | 37.2% |
| Earlier part, 2023–2024 | 140 trades, −¥11,873 | 139 trades, −¥22,554 |
| Later part, 2025 | 72 trades, −¥6,993 | 73 trades, −¥12,177 |
| Half-year windows that lost money | 4 of 6 | 5 of 6 |
| Signals refused by the 10× exposure cap | 427 of 639 | 427 of 639 |
| Verdict | **FAIL** | **FAIL** |

Neither run is publishable: every period tested overlaps the dates the strategy was designed on.
With the corrected costs, ¥18,000 of the loss was trading costs; the other ¥11,862 was the trades
themselves.

**The strategy lost money in both parts.** This is a fuller answer than the 22-trade run above,
but still not a final one: 212 trades is below the 400 required, two-thirds of its signals never
traded, and this version leaves out the original's partial exit.

### Fourth real-data run: with the original script's exits (17 December 2026)

Run `20261217-AUDJPY_ASIAN_SWEEP-9aec1403`, strategy version 1.1.0. It adds the two exits the port
had left out: close half once the trade is ahead by the amount it risked, then move the stop on
the rest to the entry price. Same data, costs and risk limits as the corrected run above.

| | 1.0.0 | 1.1.0, half off and breakeven |
|---|---|---|
| Result on ¥100,000 | −¥29,862 (−29.9%) | −¥37,504 (−37.5%) |
| Biggest fall (limit 10%) | 37.2% | 39.9% |
| Trades won | 70 of 212 (33%) | 96 of 217 (44%) |
| Half-year windows that lost money | 5 of 6 | 6 of 6 |
| Verdict | **FAIL** | **FAIL** |

**It won more often and lost more money.** Taking half off early made the winners smaller, while
most losing trades still lost the full amount. When one price bar can't show which came first,
QTROS assumes the worse order. That decided 8 of the 217 trades.

### Fifth real-data run: the first fair test (17 December 2026)

Run `20261217-AUDJPY_ASIAN_SWEEP-dcb94a94`: the original strategy, version 1.0.0, on 2013–2017. It was
not designed on those years. The dates and windows were committed before the run, and nothing was
adjusted.

| | Result |
|---|---|
| Result on ¥100,000 | 437 trades, −¥49,989 (−50.0%) |
| Biggest fall (limit 10%) | 51.2% |
| Trades won | 143 of 437 (33%) |
| Years that lost money | 5 of 5 |
| Trading costs | ¥36,512 of the loss; the trades themselves lost the other ¥13,477 |
| Signals refused by the 10× exposure cap | 622 of 1,060 |
| Verdict | **FAIL**: enough trades to judge, and 6 of 8 tests failed |

**This settles the idea as written.** It has now lost money on the years it was designed on and on
years it had never seen. One limit remains: the exposure cap refused 59% of the signals, so the
result describes only the trades the account could afford.

### What works

- Loading vendor files with declared time zones, quality checks, and fingerprints.
- Indicators with the look-ahead audit, including one that follows New York daylight time.
- A simulated broker with costs, stops, targets, and gap handling.
- Risk limits: position sizing, exposure caps, and the drawdown halt.
- A repeatable run loop with exact bookkeeping.
- Scoring against pass/fail rules, plus out-of-sample and walk-forward testing.
- Reports that start with a plain-language summary, and commands to check the setup, compare runs
  and start a new strategy.
- Automated tests, type checking (`mypy --strict`), linting (`ruff`), and layer contracts
  (`import-linter`), run on every push by GitHub Actions.

### What is unfinished

- **No strategy has passed.** One lost money; the other made no trades.
- **Trading costs are a typical figure, not a real broker's.** AUD/JPY uses 1.5 pips with no
  commission. Put your own broker's numbers in `config/instruments/AUDJPY.yaml` and
  `config/friction/retail_fx_typical.yaml`.
- **Only one strategy has had a fair test, and it failed.** 2018–2022 is kept unopened for a final
  test of a finished strategy. See
  [which data may be used for what](docs/data_periods.md).
- **A drawdown halt ends a run for good.** The `research_no_halt` risk profile avoids this for
  research runs. Prop-firm daily rules can be written in a config but are not enforced.
- **The reference strategy needs volume data**, which the free files don't have.
- **The closed-market check flags but doesn't block.**
- **Single instrument, single position, no margin model.**
- **Only tested on Python 3.12**, although the package declares 3.11 support.
- **Some design documents are missing.** Code comments refer to design rulings (ARCH-001,
  ARCH-003 to ARCH-007) and a project "constitution" that are not in the repository.

---

## How this was built

I designed and directed this project. AI coding agents wrote most of the code to my
specifications, and I used a separate AI model as a planning reviewer to draft and
critique design options. I made the final calls.

- **July–August 2026.** The agents drafted design documents laying out options and
  open questions, for example whether to fingerprint configuration as one hash or
  three, and how to keep config files from losing decimal precision. I approved or
  rejected each proposal. I copied each generated module into the repository, ran the
  test suite, and made the first eleven commits. `scripts/check_sources.py` exists
  because code arrived in pieces, and an outdated copy of one file could silently
  compute wrong answers.
- **October 2026.** I switched to an agent that edits the repository directly, working
  under a written operating plan I adopted
  ([`docs/plans/master_automation_plan.md`](docs/plans/master_automation_plan.md)).
  The plan requires every change to pass the full test, lint, and type-checking gate,
  and tells the agent to stop on any failure. It forbids changes to core accounting
  files without my approval and makes the agent pause for my review after each major
  module. I approved the design rulings it built against, for example measuring
  drawdown at the worst intrabar price, and blocking new trades but not exits after a
  drawdown halt. Commits from this phase carry a co-author line for the agent.

My work was setting the goals and constraints, deciding design questions as they came
up, and reviewing results. I did not write most of the code line by line.

---

## What I learned

- **Passing tests can still hide a wrong total.** An early version charged spread and
  slippage twice, once in the fill price and again as a cash fee. Every component test
  passed. A simple buy-and-hold benchmark with a hand-computed answer caught it: about
  8 basis points per round trip, enough to make good strategies look bad
  (`docs/validation/assumptions.md`, ASS-006).
- **"Exact" needs a limit on decimal places.** Python's decimals keep up to 28 digits
  after a division, and adding the same amounts in a different order can then round
  differently. A randomized property test found this, not any hand-written case
  (ASS-007).
- **Check documentation against the data.** The data vendor's stated time zone was
  wrong for these files, and so was my first script, which trusted it. Scheduled news
  releases give you a clock you can verify. Real data also exposed the missing-volume
  bug and 4.4% missing bars, which synthetic test data never would have.
- **The dangerous bugs produce believable numbers, not crashes.** Most of the system
  exists to turn silent errors into loud ones.
- **Directing AI agents is mostly specifying and checking.** The useful work was
  writing down rules precise enough to test, and building checks that make a broken
  change fail.

---

## Repository layout

```
config/            YAML configuration: instruments, calendar, data sources, features,
                   strategy, risk, costs, scoring rules, backtests
src/qtros/
  domain/          core types: money, bars, orders, fills, trades, calendar
  data/            the only door to files and the database: ingestion, quality, fingerprints
  features/        indicators and the look-ahead audit
  alpha/           strategies
  risk/            sizing, exposure caps, drawdown halt
  execution/       simulated broker and trading costs
  engine/          run loop, portfolio ledger, config-to-run builder
  analytics/       metrics, concentration, attribution, gates, HTML report
  persistence/     result folders and the run registry
  workflow.py      joins the layers end to end
  cli.py           the `qtros` command
tests/             automated tests
docs/              getting-started guide, glossary, findings, design documents, past runs
```

## License

MIT. See [LICENSE](LICENSE).
