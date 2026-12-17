"""A plain-language summary of one run, for a reader who does not trade.

Every result QTROS produces opens with this summary: the CLI prints it first, it is the
first thing on ``report.html``, and it is written to ``summary.txt`` in the run directory.
All three come from the single :class:`PlainSummary` built here, so they cannot disagree.

The summary computes no new metric. Every figure is read from the
:class:`~qtros.analytics.PerformanceReport`, the run result, or the configuration; the
only arithmetic is presentation (net result as a percentage of starting money, a ratio
shown as a percentage, counts of rejected signals).

It answers two different trust questions and never merges them:

* **Are the numbers sound?** The books reconciled, the code was committed, and the data
  passed its coverage checks. This is about the arithmetic, not the strategy.
* **Is it evidence about the strategy?** Enough trades, tested on dates the strategy was
  not designed on, the fair tests (out-of-sample and walk-forward) actually evaluated, and
  no early halt or exposure limit that hides most of the strategy's behaviour.

A run is described as having passed every check only when both answers are yes and every
gate, the fair tests included, passed. A single-period run never reads as proven, whatever
``GateReport.publishable`` says.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Final

from qtros.analytics.gates import (
    WATERMARK_FAVOURABLE_FIRST,
    WATERMARK_HALTED,
    WATERMARK_SAME_BAR_CLOSE,
    WATERMARK_UNTRUSTED,
)
from qtros.analytics.validation import (
    WATERMARK_DEVELOPMENT_UNDECLARED,
    WATERMARK_OOS_OVERLAPS_DEVELOPMENT,
)
from qtros.domain.enums import GateVerdict, OrderRejectionCode, RiskEventKind, SegmentRole

if TYPE_CHECKING:
    from datetime import date, datetime

    from qtros.analytics import PerformanceReport
    from qtros.analytics.gates import GateCheck
    from qtros.configuration.loader import ResolvedBacktestConfig
    from qtros.engine.backtester import BacktestResult

SUMMARY_FILENAME: Final[str] = "summary.txt"
"""Name of the plain-text summary written into every run directory."""

TEXT_WIDTH: Final[int] = 100
"""Columns the plain-text version is wrapped to."""

_NO_BREAK: Final[str] = "\u00a0"

HUNDRED: Final[Decimal] = Decimal("100")
ONE_DAY: Final[timedelta] = timedelta(days=1)

EXPOSURE_CODES: Final[frozenset[str]] = frozenset(
    {
        str(OrderRejectionCode.EXCEEDS_NOTIONAL_CAP),
        str(OrderRejectionCode.EXCEEDS_MAX_LOT),
        str(OrderRejectionCode.MAX_POSITIONS_OPEN),
    }
)
"""Rejections by the account's size and exposure limits (G-1)."""

_GATE_WORDS: Final[dict[str, tuple[str, str]]] = {
    # name: (what it measures, direction of the limit)
    "min_sharpe": (
        "Steadiness of returns (Sharpe ratio: average daily gain divided by how much daily "
        "results swing, scaled to a year)",
        "at least",
    ),
    "min_profit_factor": (
        "Profit factor (money made on winning trades divided by money lost on losing trades)",
        "at least",
    ),
    "max_drawdown_pct": ("Biggest fall from a high point, in % of that high", "at most"),
    "quarterly_concentration": (
        "Share of a quarter's profit that came from its few best trades, in % (worst quarter)",
        "at most",
    ),
    "significance_sample": ("Number of completed trades", "at least"),
    "oos_sharpe_decay_max_pct": (
        "How much the steadiness score dropped from the earlier (in-sample) period to the "
        "held-back (out-of-sample) one, in %",
        "at most",
    ),
    "wfo_min_profit_factor": (
        "Profit factor across the walk-forward windows (consecutive periods tested with the "
        "rules unchanged)",
        "at least",
    ),
    "lifetime_concentration": (
        "Share of all profit that came from the few best trades, in %",
        "at most",
    ),
}

_VERDICT_WORDS: Final[dict[GateVerdict, str]] = {
    GateVerdict.PASS: "PASSED",
    GateVerdict.FAIL: "FAILED",
    GateVerdict.INSUFFICIENT_SAMPLE: "NOT ENOUGH TRADES TO JUDGE",
    GateVerdict.NOT_EVALUATED: "NOT RUN",
}

_ROLE_WORDS: Final[dict[SegmentRole, str]] = {
    SegmentRole.IN_SAMPLE: "the in-sample period, the dates set aside for building the strategy",
    SegmentRole.OUT_OF_SAMPLE: "the out-of-sample period, dates meant to be held back as unseen",
    SegmentRole.WALK_FORWARD: "one walk-forward window, a consecutive period with the rules "
    "unchanged",
}


@dataclass(frozen=True, slots=True)
class PlainSection:
    """One titled part of the summary.

    Attributes:
        title: The question the section answers.
        answer: A one- or two-word answer, or ``""`` when the section is a list.
        lines: Short plain sentences, in reading order.
    """

    title: str
    answer: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlainSummary:
    """The plain-language summary of one run.

    Attributes:
        headline: One sentence: what happened and whether it counts.
        tested: What was tested.
        money: Did it make money.
        numbers: Can you trust it, part 1: are the numbers sound.
        evidence: Can you trust it, part 2: is it evidence about the strategy.
        gates: Why it passed or failed, one line per gate that did not pass.
        next_steps: What to do next.
        numbers_sound: The run reconciled, the code was not dirty, and the data coverage
            was not rejected.
        is_evidence: Enough trades, fresh dates, the fair tests evaluated on a sufficient
            sample, no early halt, no exposure limit refusing most signals, and no
            optimistic simulation assumption.
        validated: Both of the above, and every gate passed with nothing left unrun.
        code_dirty: The git state the manifest records: ``True`` for uncommitted changes,
            ``False`` for a clean tree, ``None`` when it was not checked.
        tone: ``pass``, ``warn`` or ``fail``, for colouring the headline.
    """

    headline: str
    tested: PlainSection
    money: PlainSection
    numbers: PlainSection
    evidence: PlainSection
    gates: PlainSection
    next_steps: PlainSection
    numbers_sound: bool
    is_evidence: bool
    validated: bool
    code_dirty: bool | None
    tone: str

    @property
    def sections(self) -> tuple[PlainSection, ...]:
        """Return every section in reading order."""
        return (self.tested, self.money, self.numbers, self.evidence, self.gates, self.next_steps)


# --------------------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------------------


def _money(value: Decimal, currency: str) -> str:
    """Return ``12,345.67 JPY``."""
    return f"{value:,.2f} {currency}"


def _pct(value: Decimal) -> str:
    """Return a percentage figure with two decimals, without the sign."""
    return f"{value:.2f}%"


def _number(value: Decimal) -> str:
    """Return a gate value: whole numbers without decimals, others to two places."""
    if value == value.to_integral_value():
        return f"{value:,.0f}"
    return f"{value:,.2f}"


def _last_day(end_exclusive: date) -> date:
    """Return the last date included by a half-open range."""
    return end_exclusive - ONE_DAY


def _span(start: date, end_exclusive: date) -> str:
    """Return ``2023-01-01 through 2024-12-31`` for a half-open range."""
    return f"{start.isoformat()} through {_last_day(end_exclusive).isoformat()}"


def _when(ts: datetime | None) -> str:
    """Return a UTC timestamp to the minute."""
    return f"{ts:%Y-%m-%d %H:%M} UTC" if ts is not None else "an unknown time"


def _overlaps(start: date, end: date, other_start: date, other_end: date) -> bool:
    """Return whether two half-open date ranges overlap."""
    return start < other_end and other_start < end


# --------------------------------------------------------------------------------------
# Sections
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Facts:
    """Everything the sections read, gathered once."""

    currency: str
    initial_cash: Decimal
    trades: int
    net: Decimal
    reconciled: bool
    code_dirty: bool | None
    coverage_accepted: bool | None
    is_child: bool
    role: SegmentRole | None
    label: str
    start: date
    end: date
    signals: int
    exposure_rejections: int
    other_rejections: int
    halt_events: tuple[tuple[datetime, Decimal], ...]
    halted_at_end: bool
    run_command: str
    first_bar: datetime | None
    last_bar: datetime | None


def _signal_counts(result: BacktestResult) -> tuple[int, int, int]:
    """Return ``(entry signals, exposure rejections, other entry rejections)``.

    An entry signal is an entry the strategy asked for: one that became a trade, or one
    the risk engine or broker refused.
    """
    entries = [r for r in result.rejected_intents if not r.intent.is_exit]
    exposure = sum(1 for r in entries if str(r.code) in EXPOSURE_CODES)
    return len(result.trades) + len(entries), exposure, len(entries) - exposure


def _tested(
    facts: _Facts, report: PerformanceReport, resolved: ResolvedBacktestConfig
) -> PlainSection:
    """Build "What was tested"."""
    strategy = resolved.strategy
    instrument = resolved.instrument
    minutes = int(resolved.source.stored_timeframe.duration.total_seconds() // 60)
    hypothesis = " ".join(strategy.mechanism_hypothesis.split())
    lines = [
        f"Strategy: {strategy.strategy_id}, version {strategy.strategy_version}.",
        f"The idea behind it, in its author's words: {hypothesis}",
        f"Market: {instrument.display_name} ({instrument.instrument_id}), "
        f"using {minutes}-minute price bars.",
        f"Dates: {_span(facts.start, facts.end)}. This is a simulation on past prices; "
        "no real money was traded.",
    ]
    if facts.first_bar is not None and facts.last_bar is not None:
        lines.append(
            f"Price data actually used: {_when(facts.first_bar)} to {_when(facts.last_bar)}."
        )
    if facts.is_child and facts.role is not None:
        lines.append(
            f"This is one test period of a validation run: {facts.label}, "
            f"{_ROLE_WORDS[facts.role]}. It started with a fresh account."
        )
    elif report.validation is not None:
        v = report.validation
        lines.append(
            "This is a validation run. Besides the whole period, the strategy was run "
            f"separately, each time with a fresh account, on: the in-sample period "
            f"{_span(v.in_sample.start, v.in_sample.end)} (dates set aside for building it); "
            f"the out-of-sample period {_span(v.out_of_sample.start, v.out_of_sample.end)} "
            f"(dates meant to be unseen); and {len(v.walk_forward)} walk-forward windows "
            "(consecutive periods with the rules unchanged)."
        )
    lines.append(f"Starting money: {_money(facts.initial_cash, facts.currency)} (simulated).")
    lines.append(f"Completed trades: {facts.trades}.")
    refused = facts.exposure_rejections + facts.other_rejections
    if refused:
        lines.append(
            f"Trade signals: {facts.signals}. Refused: {refused}, of which "
            f"{facts.exposure_rejections} would have broken the account's size or exposure "
            "limits."
        )
    return PlainSection("What was tested", "", tuple(lines))


def _money_section(facts: _Facts, report: PerformanceReport) -> PlainSection:
    """Build "Did it make money?"."""
    stats = report.trades
    dd = report.drawdown
    lines: list[str] = []
    share = _pct(abs(facts.net) / facts.initial_cash * HUNDRED)
    if facts.trades == 0:
        answer = "No trades"
        lines.append("It made no completed trades, so there was no profit or loss.")
    elif facts.net < 0:
        answer = "No, a loss"
        lines.append(
            f"No. It LOST {_money(abs(facts.net), facts.currency)}, which is {share} of the "
            "starting money, after trading costs."
        )
    elif facts.net > 0:
        answer = "Yes, on paper"
        lines.append(
            f"On paper, yes: it made {_money(facts.net, facts.currency)}, which is {share} of "
            "the starting money, after trading costs. Whether that means anything is "
            "answered below."
        )
    else:
        answer = "No, broke even"
        lines.append("No. Its trades added up to exactly zero after trading costs.")
    if dd.max_drawdown > 0:
        lines.append(
            f"Biggest fall from a high point: {_money(dd.max_drawdown, facts.currency)}, "
            f"{_pct(dd.max_drawdown_pct)} below that high (from {_when(dd.peak_ts_utc)} "
            f"to {_when(dd.trough_ts_utc)})."
        )
    else:
        lines.append("The account never fell below an earlier high point.")
    if facts.trades and stats.win_rate is not None:
        lines.append(
            f"Trades won: {stats.winners} of {facts.trades} ({_pct(stats.win_rate * HUNDRED)})."
        )
    if stats.open_at_end:
        lines.append(
            "One position was still open when the test ended. It is left out of the trade "
            "figures above."
        )
    if facts.halted_at_end and facts.halt_events:
        ts, fraction = facts.halt_events[-1]
        lines.append(
            f"Trading stopped early, at {_when(ts)}, when the account had fallen "
            f"{_pct(fraction * HUNDRED)} from its high and hit the risk limit. No new trades "
            "were opened after that, so the rest of the dates were never really tested."
        )
    elif facts.halt_events:
        lines.append(
            f"Trading was paused {len(facts.halt_events)} time(s) when losses hit the risk "
            "limit, and resumed afterwards."
        )
    return PlainSection("Did it make money?", answer, tuple(lines))


def _numbers_section(facts: _Facts) -> tuple[PlainSection, bool]:
    """Build "Can you trust it? 1. Are the numbers sound?"."""
    lines: list[str] = []
    if facts.reconciled:
        lines.append(
            "The books balance: every trade, cost and cash movement adds up to the final balance."
        )
    else:
        lines.append(
            "NO: the books do not balance. The trades and costs do not add up to the final "
            "balance, so every figure here is suspect."
        )
    if facts.code_dirty is True:
        lines.append(
            "NO: the code had uncommitted changes when this ran, so nobody can re-create "
            "this exact run. That makes the run untrusted."
        )
    elif facts.code_dirty is False:
        lines.append("The code was committed, so this exact run can be re-created.")
    else:
        lines.append("The code version was not checked for this run.")
    if facts.coverage_accepted is False:
        lines.append(
            "NO: the price data had gaps or errors beyond what is allowed and was used "
            "anyway (the --allow-gaps option)."
        )
    elif facts.coverage_accepted is True:
        lines.append("The price data passed its gap and quality checks.")
    sound = (
        facts.reconciled and facts.code_dirty is not True and facts.coverage_accepted is not False
    )
    if not sound:
        answer = "No"
    elif facts.code_dirty is None or facts.coverage_accepted is None:
        answer = "Yes, as far as was checked"
    else:
        answer = "Yes"
    return PlainSection("Can you trust it? 1. Are the numbers sound?", answer, tuple(lines)), sound


def _fresh_dates(
    facts: _Facts, report: PerformanceReport, resolved: ResolvedBacktestConfig
) -> tuple[bool, str]:
    """Return whether the dates are fresh, and the sentence saying so."""
    development = resolved.strategy.development_period
    validation = report.validation
    undeclared = (
        "Nobody recorded which dates the strategy was designed on, so there is no way to tell "
        "whether the test dates were really unseen."
    )
    if development is None:
        return False, undeclared
    designed = _span(development.start, development.end)
    if facts.is_child and facts.role is SegmentRole.IN_SAMPLE:
        return False, (
            "This is the in-sample period, the part of history used for building the strategy, "
            "so it is not a fresh test."
        )
    if validation is not None:
        overlapping = [
            s.label
            for s in (validation.out_of_sample, *validation.walk_forward)
            if s.overlaps_development
        ]
        if overlapping:
            return False, (
                f"The strategy was designed on {designed}, and these test periods meant to be "
                f"unseen fall inside those dates: {', '.join(overlapping)}. So they are not a "
                "fresh test."
            )
        return True, f"No test period meant to be unseen overlaps the design dates ({designed})."
    if _overlaps(facts.start, facts.end, development.start, development.end):
        return False, (
            f"The strategy was designed on {designed}, which overlaps these dates. A good "
            "result on the dates it was built on is expected and proves little."
        )
    return True, f"The strategy was designed on {designed}, which does not overlap these dates."


def _evidence_section(
    facts: _Facts, report: PerformanceReport, resolved: ResolvedBacktestConfig
) -> tuple[PlainSection, bool]:
    """Build "Can you trust it? 2. Is it evidence about the strategy?"."""
    gates = report.gates
    lines: list[str] = []
    ok = True

    if facts.trades >= gates.required_sample:
        lines.append(
            f"Enough trades: {facts.trades} completed; the rulebook needs {gates.required_sample}."
        )
    else:
        ok = False
        lines.append(
            f"Too few trades: {facts.trades} completed; the rulebook needs "
            f"{gates.required_sample} before the results mean anything. Fewer than that and "
            "luck can explain the result."
        )

    fresh, sentence = _fresh_dates(facts, report, resolved)
    ok = ok and fresh
    lines.append(sentence)

    fair = [
        c for c in gates.checks if c.name in {"oos_sharpe_decay_max_pct", "wfo_min_profit_factor"}
    ]
    if facts.is_child:
        ok = False
        lines.append(
            "This is one test period on its own; the fair tests (on unseen dates) are judged "
            "in the parent validation run, not here."
        )
    elif any(c.verdict is GateVerdict.NOT_EVALUATED for c in fair):
        ok = False
        lines.append(
            "The fair tests were NOT run: checking the strategy on dates it never saw "
            "(out-of-sample) and over consecutive periods (walk-forward). A single-period "
            "backtest cannot run them, so this result is not proof of anything."
        )
    elif any(c.verdict is GateVerdict.INSUFFICIENT_SAMPLE for c in fair):
        ok = False
        lines.append(
            "The fair tests on unseen dates were run, but the test periods had too few trades "
            "to judge them."
        )
    else:
        lines.append("The fair tests on unseen dates were run with enough trades to judge them.")

    if facts.halted_at_end:
        ok = False
        lines.append(
            "Trading stopped early because losses hit the risk limit, so the later dates "
            "were never really tested."
        )

    if facts.signals and facts.exposure_rejections * 2 > facts.signals:
        ok = False
        share = _pct(Decimal(facts.exposure_rejections) / Decimal(facts.signals) * HUNDRED)
        lines.append(
            f"Most trade signals were refused: {facts.exposure_rejections} of {facts.signals} "
            f"({share}) would have broken the account's size or exposure limits. The result "
            "only covers the trades the limits let through."
        )

    marks = set(report.gates.watermarks)
    if WATERMARK_SAME_BAR_CLOSE in marks or WATERMARK_FAVOURABLE_FIRST in marks:
        ok = False
        lines.append(
            "The simulation used optimistic assumptions about how orders fill, so the result "
            "is flattered."
        )

    answer = "Yes" if ok else "No"
    title = "Can you trust it? 2. Is it evidence about the strategy?"
    return PlainSection(title, answer, tuple(lines)), ok


def _gate_line(check: GateCheck, *, is_child: bool, kill: bool) -> str:
    """Return one plain line for a gate that did not pass."""
    measures, direction = _GATE_WORDS.get(check.name, (check.name, "limit"))
    verdict = _VERDICT_WORDS[check.verdict]
    name = (
        f"{measures} (the kill test: failing it rules the strategy out until its author "
        "writes down why the profit is so concentrated)"
        if kill
        else measures
    )
    if check.verdict is GateVerdict.NOT_EVALUATED:
        if check.name == "lifetime_concentration":
            return f"{name}: {verdict}. There was no profit to measure."
        where = (
            "It is judged in the parent validation run."
            if is_child
            else "It needs a validation run, which tests on dates the strategy never saw."
        )
        return f"{name}: {verdict}. {where}"
    value = (
        _number(check.observed)
        if check.observed is not None
        else f"could not be calculated ({check.detail or 'undefined'})"
    )
    limit = f"{direction} {_number(check.threshold)}" if check.threshold is not None else "none"
    return f"{name}: {verdict}. Value {value}; the limit is {limit}."


def _gates_section(facts: _Facts, report: PerformanceReport) -> PlainSection:
    """Build "Why it passed or failed"."""
    gates = report.gates
    every = (*gates.checks, gates.kill_criterion)
    lines = [
        _gate_line(c, is_child=facts.is_child, kill=c is gates.kill_criterion)
        for c in every
        if c.verdict is not GateVerdict.PASS
    ]
    passed = sum(1 for c in every if c.verdict is GateVerdict.PASS)
    if lines:
        lines.insert(
            0,
            f"{passed} of {len(every)} tests passed. Each one that did not pass, with what "
            "it measures:",
        )
    else:
        lines.append(f"All {len(every)} tests passed.")
    marks = _unexplained_marks(report)
    if marks:
        lines.append(f"Other warnings recorded with this run: {'; '.join(marks)}.")
    if passed == len(every):
        answer = "Passed"
    elif gates.overall is GateVerdict.FAIL:
        answer = "Failed"
    elif gates.overall is GateVerdict.INSUFFICIENT_SAMPLE:
        answer = "Not enough trades"
    else:  # every evaluated gate passed, but some were not run
        answer = "Not proven"
    return PlainSection("Why it passed or failed", answer, tuple(lines))


_EXPLAINED_MARKS: Final[frozenset[str]] = frozenset(
    {
        WATERMARK_UNTRUSTED,
        WATERMARK_SAME_BAR_CLOSE,
        WATERMARK_FAVOURABLE_FIRST,
        WATERMARK_HALTED,
        WATERMARK_DEVELOPMENT_UNDECLARED,
        WATERMARK_OOS_OVERLAPS_DEVELOPMENT,
    }
)


def _unexplained_marks(report: PerformanceReport) -> tuple[str, ...]:
    """Return watermarks no other sentence of the summary already explains.

    The coverage watermark is explained by the "numbers" section when the caller says
    coverage was not accepted; it is matched by its wording because it is defined above
    this layer, in :mod:`qtros.workflow`.
    """
    return tuple(
        m
        for m in report.gates.watermarks
        if m not in _EXPLAINED_MARKS and not m.startswith("data coverage not clean")
    )


def _next_steps(
    facts: _Facts,
    report: PerformanceReport,
    resolved: ResolvedBacktestConfig,
    *,
    validated: bool,
) -> PlainSection:
    """Build "What to do next"."""
    gates = report.gates
    steps: list[str] = []
    record = (
        "Record your decision for this run (ACCEPT, REJECT or HOLD) in "
        "config/registry/decisions.yaml, then rebuild the list of results: `qtros registry`."
    )
    if not facts.reconciled:
        steps.append(
            "Do not use these numbers. The books did not balance, which is a bug: report it "
            "with the run folder (see reconciliation.json)."
        )
        return PlainSection("What to do next", "", tuple(steps))
    if facts.is_child:
        steps.append(
            "Read the parent run's summary (summary.txt two folders up) for the overall verdict."
        )
    if facts.code_dirty is True:
        steps.append(
            "Commit your code changes (git add, then git commit), then run it again: "
            f"`{facts.run_command}`."
        )
    if facts.coverage_accepted is False:
        steps.append(
            "Fix the gaps in the price data (re-ingest it: "
            f"`qtros ingest {resolved.source.source_id}`), then run again without --allow-gaps."
        )
    if facts.is_child:
        return PlainSection("What to do next", "", tuple(steps))
    if facts.trades == 0:
        steps.append(
            "Check that the data covers the dates and hours this strategy trades, then run "
            "again. Do not change the strategy's rules just to make it trade."
        )
    elif gates.overall is GateVerdict.FAIL:
        steps.append(
            "Treat this idea as not working on these dates. " + record + " Do not adjust its "
            "settings until it passes: that only fits it to past prices, and the next test "
            "would mean nothing. A genuinely new idea needs a new strategy version and dates "
            "it has never been tested on."
        )
    elif validated:
        steps.append(record)
        steps.append(
            "Passing is evidence, not a promise of future profit. Keep testing it on new data "
            "as it arrives before any real money is involved."
        )
    else:
        if facts.trades < gates.required_sample:
            steps.append(
                f"It needs more trades ({facts.trades} of {gates.required_sample}). Test it on "
                "a longer stretch of data if you have one. Do not loosen its rules to make it "
                "trade more."
            )
        if gates.not_evaluated:
            steps.append(
                "Run a validation run, which tests the strategy on dates it was not designed "
                "on: a backtest file with a `validation:` section, such as "
                "config/backtest/histdata_audjpy_sweep_validation_2023_2025.yaml."
            )
        development = resolved.strategy.development_period
        if development is None:
            steps.append(
                "Write down the dates the strategy was designed on (`development_period` in "
                "its file under config/strategies/), so a test can show it used fresh dates."
            )
        elif report.validation is not None and WATERMARK_OOS_OVERLAPS_DEVELOPMENT in set(
            gates.watermarks
        ):
            steps.append(
                "A fair test needs dates the strategy was not designed on: before "
                f"{development.start.isoformat()}, or from {development.end.isoformat()} "
                "onwards, and only if nobody has looked at results on them."
            )
        steps.append(record)
    return PlainSection("What to do next", "", tuple(steps))


def _headline(
    facts: _Facts, report: PerformanceReport, *, numbers_sound: bool, validated: bool
) -> tuple[str, str]:
    """Return the one-sentence verdict and its tone."""
    share = _pct(abs(facts.net) / facts.initial_cash * HUNDRED)
    if facts.net < 0:
        outcome = (
            f"it LOST {_money(abs(facts.net), facts.currency)} ({share} of its starting money)"
        )
    elif facts.net > 0:
        outcome = f"it made {_money(facts.net, facts.currency)} ({share} of its starting money)"
    else:
        outcome = "it broke even"
    if not numbers_sound:
        return (
            f"UNTRUSTED: {outcome}, but the numbers cannot be relied on (see below).",
            "fail",
        )
    if facts.trades == 0:
        return (
            "NO TRADES: the strategy never completed a trade, so this run says nothing about "
            "whether the idea works.",
            "warn",
        )
    if validated:
        return (
            f"PASSED every check QTROS runs: {outcome}. That is evidence, not a promise of "
            "future profit.",
            "pass",
        )
    if facts.is_child:
        return (
            f"ONE TEST PERIOD of a validation run: {outcome}. The verdict is in the parent run.",
            "fail" if facts.net < 0 else "warn",
        )
    if report.gates.overall is GateVerdict.FAIL:
        joiner = "and" if facts.net <= 0 else "but"
        return f"FAILED: {outcome}, {joiner} it failed the tests.", "fail"
    if facts.net < 0:
        return (
            f"NOT PROVEN, AND A LOSS: {outcome}, and there is not enough evidence to judge "
            "the strategy.",
            "fail",
        )
    return (
        f"NOT PROVEN: {outcome}, but it has not been tested fairly enough to count.",
        "warn",
    )


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------


def plain_summary(
    report: PerformanceReport,
    result: BacktestResult,
    resolved: ResolvedBacktestConfig,
    *,
    code_dirty: bool | None = None,
    coverage_accepted: bool | None = None,
    run_command: str | None = None,
) -> PlainSummary:
    """Build the plain-language summary of one run.

    Args:
        report: Layer 5 scoring of the run.
        result: The run.
        resolved: Its configuration. A child of a validation run carries a ``segment``.
        code_dirty: The git state the manifest will record: ``True`` for uncommitted
            changes, ``False`` for a clean tree, ``None`` when not checked.
        coverage_accepted: Whether the data met its coverage policy; ``None`` if unknown.
        run_command: The exact command that reruns this backtest, for the next steps.

    Returns:
        The summary. Pure: the same inputs always give the same text.
    """
    segment = resolved.backtest.segment
    period = segment if segment is not None else resolved.backtest.date_range
    signals, exposure, other = _signal_counts(result)
    facts = _Facts(
        currency=resolved.instrument.quote_currency,
        initial_cash=resolved.backtest.initial_cash,
        trades=report.trades.trade_count,
        net=report.trades.net_pnl,
        reconciled=result.reconciliation.passed and result.trusted,
        code_dirty=code_dirty,
        coverage_accepted=coverage_accepted,
        is_child=segment is not None,
        role=segment.role if segment is not None else None,
        label=segment.label if segment is not None else "",
        start=period.start,
        end=period.end,
        signals=signals,
        exposure_rejections=exposure,
        other_rejections=other,
        halt_events=tuple(
            (e.ts_utc, e.drawdown_fraction)
            for e in result.risk_events
            if e.kind is RiskEventKind.DRAWDOWN_HALT
        ),
        halted_at_end=result.halted_at_end,
        run_command=run_command or "qtros run <backtest id>",
        first_bar=result.equity_curve[0].ts_utc if result.equity_curve else None,
        last_bar=result.equity_curve[-1].ts_utc if result.equity_curve else None,
    )
    numbers, numbers_sound = _numbers_section(facts)
    evidence, is_evidence = _evidence_section(facts, report, resolved)
    gates = report.gates
    validated = (
        numbers_sound
        and is_evidence
        and code_dirty is False
        and coverage_accepted is True
        and gates.publishable
        and gates.fully_evaluated
        and gates.overall is GateVerdict.PASS
        and all(c.verdict is GateVerdict.PASS for c in gates.checks)
        and gates.kill_criterion.verdict is GateVerdict.PASS
    )
    headline, tone = _headline(facts, report, numbers_sound=numbers_sound, validated=validated)
    return PlainSummary(
        headline=headline,
        tested=_tested(facts, report, resolved),
        money=_money_section(facts, report),
        numbers=numbers,
        evidence=evidence,
        gates=_gates_section(facts, report),
        next_steps=_next_steps(facts, report, resolved, validated=validated),
        numbers_sound=numbers_sound,
        is_evidence=is_evidence,
        validated=validated,
        code_dirty=code_dirty,
        tone=tone,
    )


def _wrapped(text: str, first: str, rest: str) -> str:
    """Wrap to a normal terminal's width, keeping a `command` in backticks on one line."""
    held = re.sub(r"`[^`]*`", lambda m: m.group().replace(" ", _NO_BREAK), text)
    wrapped = textwrap.fill(
        held,
        width=TEXT_WIDTH,
        initial_indent=first,
        subsequent_indent=rest,
        break_long_words=False,
        break_on_hyphens=False,
    )
    return wrapped.replace(_NO_BREAK, " ")


def render_plain_text(summary: PlainSummary) -> str:
    """Render the summary as plain text, for the terminal and ``summary.txt``.

    Args:
        summary: The summary.

    Returns:
        Text ending in a newline.
    """
    out = ["PLAIN-LANGUAGE SUMMARY", _wrapped(summary.headline, "", "")]
    for section in summary.sections:
        joiner = " " if section.title.endswith("?") else ": "
        out.append("")
        out.append(f"{section.title}{joiner}{section.answer}" if section.answer else section.title)
        out.extend(_wrapped(line, "  - ", "    ") for line in section.lines)
    return "\n".join(out) + "\n"


__all__ = [
    "SUMMARY_FILENAME",
    "PlainSection",
    "PlainSummary",
    "plain_summary",
    "render_plain_text",
]
