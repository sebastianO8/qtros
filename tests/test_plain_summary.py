"""Plain-language summary tests: one source for the CLI, report.html and summary.txt.

The summary must read correctly for a reader who does not trade: a loss is called a loss,
a run without the fair tests is never called proven, and the code state it reports is the
one the manifest records.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from qtros.analytics.gates import GateCheck, GateReport
from qtros.analytics.metrics import trade_statistics
from qtros.analytics.plain import (
    SUMMARY_FILENAME,
    PlainSection,
    PlainSummary,
    plain_summary,
    render_plain_text,
)
from qtros.analytics.render import render_report
from qtros.cli import app
from qtros.configuration.models.daterange import DateRangeConfig
from qtros.domain.enums import Direction, GateVerdict, OrderRejectionCode, RiskEventKind
from qtros.domain.identifiers import InstrumentId
from qtros.domain.orders import RejectedIntent, TradeIntent
from qtros.risk.engine import RiskEvent
from qtros.workflow import SEGMENTS_DIRECTORY, execute
from tests.test_builder import CONFIG_ROOT, ScoredRun, scored_run, synthetic_bars
from tests.test_cli_workflow import RUN_AT, populate
from tests.test_segments import SINE_DAYS, plan_over, with_plan

if TYPE_CHECKING:
    from pathlib import Path

    from qtros.analytics import PerformanceReport
    from qtros.configuration import ResolvedBacktestConfig
    from qtros.engine.backtester import BacktestResult

VALIDATED_WORD = re.compile(r"\bvalidated\b", re.IGNORECASE)


@pytest.fixture(scope="module")
def scored() -> ScoredRun:
    return scored_run(RUN_AT)


def text(summary: PlainSummary) -> str:
    return render_plain_text(summary)


def with_development(
    resolved: ResolvedBacktestConfig, start: date, end: date
) -> ResolvedBacktestConfig:
    strategy = resolved.strategy.model_copy(
        update={"development_period": DateRangeConfig(start=start, end=end)}
    )
    return resolved.model_copy(update={"strategy": strategy})


def all_passing(report: PerformanceReport, *, fair_tests_run: bool) -> PerformanceReport:
    """Return ``report`` with every gate passing on a full sample, without watermarks."""
    fair = {"oos_sharpe_decay_max_pct", "wfo_min_profit_factor"}
    checks = tuple(
        GateCheck(c.name, GateVerdict.NOT_EVALUATED, None, c.threshold)
        if c.name in fair and not fair_tests_run
        else GateCheck(c.name, GateVerdict.PASS, Decimal("1"), c.threshold)
        for c in report.gates.checks
    )
    gates = GateReport(
        checks=checks,
        kill_criterion=GateCheck(
            "lifetime_concentration", GateVerdict.PASS, Decimal("20"), Decimal("60")
        ),
        overall=GateVerdict.PASS,
        not_evaluated=() if fair_tests_run else tuple(sorted(fair)),
        watermarks=(),
        sample_size=400,
        required_sample=400,
        reporting_id=report.gates.reporting_id,
    )
    trades = replace(report.trades, trade_count=400, net_pnl=Decimal("12345.67"))
    return replace(report, gates=gates, trades=trades)


def calm(result: BacktestResult) -> BacktestResult:
    """Return ``result`` without the drawdown halt the synthetic run ends in."""
    return replace(result, halted_at_end=False, risk_events=())


def fresh(resolved: ResolvedBacktestConfig) -> ResolvedBacktestConfig:
    """Declare a development period that ends before the run's dates."""
    return with_development(resolved, date(2015, 1, 1), date(2020, 1, 1))


class TestMoney:
    def test_a_loss_is_called_a_loss(self, scored: ScoredRun) -> None:
        assert scored.report.trades.net_pnl < 0
        summary = plain_summary(scored.report, scored.result, scored.resolved)
        assert "LOST" in summary.headline
        assert summary.money.answer == "No, a loss"
        assert summary.money.lines[0].startswith("No. It LOST 10,415.14 JPY")
        assert "10.42% of the starting money" in summary.money.lines[0]
        assert "made" not in summary.money.lines[0]
        assert summary.headline.startswith("FAILED")

    def test_zero_trades(self, scored: ScoredRun) -> None:
        result = replace(scored.result, trades=(), rejected_intents=())
        report = replace(scored.report, trades=trade_statistics(()))
        summary = plain_summary(report, result, scored.resolved)
        assert summary.headline.startswith("NO TRADES")
        assert summary.money.answer == "No trades"
        assert "no completed trades" in summary.money.lines[0]
        assert "Trades won" not in text(summary)
        assert any("Do not change the strategy's rules" in s for s in summary.next_steps.lines)
        assert not summary.validated

    def test_profit_that_fails_gates(self, scored: ScoredRun) -> None:
        report = replace(
            scored.report, trades=replace(scored.report.trades, net_pnl=Decimal("2500"))
        )
        summary = plain_summary(report, scored.result, scored.resolved)
        assert summary.headline.startswith("FAILED: it made 2,500.00 JPY")
        assert "but it failed the tests" in summary.headline
        assert summary.money.answer == "Yes, on paper"
        assert not summary.validated

    def test_profit_that_passes_everything(self, scored: ScoredRun) -> None:
        report = all_passing(scored.report, fair_tests_run=True)
        summary = plain_summary(
            report,
            calm(scored.result),
            fresh(scored.resolved),
            code_dirty=False,
            coverage_accepted=True,
        )
        assert summary.validated and summary.is_evidence and summary.numbers_sound
        assert summary.headline.startswith("PASSED every check")
        assert "not a promise of future profit" in summary.headline
        assert summary.gates.lines == ("All 8 tests passed.",)
        assert summary.tone == "pass"

    def test_open_position_at_end_is_mentioned(self, scored: ScoredRun) -> None:
        report = replace(scored.report, trades=replace(scored.report.trades, open_at_end=True))
        summary = plain_summary(report, scored.result, scored.resolved)
        assert any("still open when the test ended" in s for s in summary.money.lines)


class TestNotProven:
    def test_publishable_single_period_run_never_reads_as_proven(self, scored: ScoredRun) -> None:
        report = all_passing(scored.report, fair_tests_run=False)
        assert report.gates.publishable  # the owner is ruling on this separately
        summary = plain_summary(
            report,
            calm(scored.result),
            fresh(scored.resolved),
            code_dirty=False,
            coverage_accepted=True,
        )
        assert not summary.validated and not summary.is_evidence
        assert summary.headline.startswith("NOT PROVEN")
        assert "PASSED" not in summary.headline
        assert any("fair tests were NOT run" in s for s in summary.evidence.lines)
        assert summary.gates.answer == "Not proven"
        assert any("validation run" in s for s in summary.next_steps.lines)

    def test_unchecked_code_state_is_never_validated(self, scored: ScoredRun) -> None:
        report = all_passing(scored.report, fair_tests_run=True)
        summary = plain_summary(report, calm(scored.result), fresh(scored.resolved))
        assert not summary.validated
        assert summary.numbers.answer == "Yes, as far as was checked"
        assert "PASSED" not in summary.headline

    def test_no_unvalidated_case_uses_the_word_or_claims_a_pass(self, scored: ScoredRun) -> None:
        base, result, resolved = scored.report, scored.result, scored.resolved
        cases = [
            plain_summary(base, result, resolved),
            plain_summary(all_passing(base, fair_tests_run=False), calm(result), fresh(resolved)),
            plain_summary(
                all_passing(base, fair_tests_run=True),
                calm(result),
                fresh(resolved),
                code_dirty=True,
                coverage_accepted=True,
            ),
            plain_summary(
                all_passing(base, fair_tests_run=True),
                calm(result),
                fresh(resolved),
                code_dirty=False,
                coverage_accepted=False,
            ),
            plain_summary(
                all_passing(base, fair_tests_run=True),
                result,
                fresh(resolved),
                code_dirty=False,
                coverage_accepted=True,
            ),
        ]
        for summary in cases:
            assert not summary.validated
            assert "PASSED every check" not in text(summary)
            assert VALIDATED_WORD.search(text(summary)) is None


class TestTrust:
    def test_dirty_tree_is_untrusted_even_when_reconciled(self, scored: ScoredRun) -> None:
        assert scored.report.trusted
        summary = plain_summary(scored.report, scored.result, scored.resolved, code_dirty=True)
        assert not summary.numbers_sound and summary.numbers.answer == "No"
        assert summary.headline.startswith("UNTRUSTED")
        assert any("uncommitted changes" in s for s in summary.numbers.lines)
        assert any("git commit" in s for s in summary.next_steps.lines)
        html = render_report(scored.report, scored.result, run_id="r", hashes={}, summary=summary)
        assert "UNTRUSTED — this run did not reconcile" in html

    def test_coverage_not_accepted(self, scored: ScoredRun) -> None:
        summary = plain_summary(
            scored.report, scored.result, scored.resolved, coverage_accepted=False
        )
        assert not summary.numbers_sound
        assert any("--allow-gaps" in s for s in summary.numbers.lines)
        assert any("qtros ingest" in s for s in summary.next_steps.lines)

    def test_early_halt_says_when_trading_stopped(self, scored: ScoredRun) -> None:
        assert scored.result.halted_at_end
        summary = plain_summary(scored.report, scored.result, scored.resolved)
        assert any(
            "Trading stopped early, at 2024-01-10 12:20 UTC" in s for s in summary.money.lines
        )
        assert any("stopped early" in s for s in summary.evidence.lines)

    def test_released_halts_are_counted(self, scored: ScoredRun) -> None:
        event = RiskEvent(
            RiskEventKind.DRAWDOWN_HALT,
            datetime(2024, 1, 9, tzinfo=UTC),
            1,
            Decimal("100000"),
            Decimal("95000"),
            Decimal("5000"),
            Decimal("0.05"),
        )
        result = replace(scored.result, halted_at_end=False, risk_events=(event, event))
        summary = plain_summary(scored.report, result, scored.resolved)
        assert any("paused 2 time(s)" in s for s in summary.money.lines)

    def test_undefined_metric_says_why(self, scored: ScoredRun) -> None:
        checks = tuple(
            replace(c, observed=None, detail="zero return dispersion")
            if c.name == "min_sharpe"
            else c
            for c in scored.report.gates.checks
        )
        report = replace(scored.report, gates=replace(scored.report.gates, checks=checks))
        summary = plain_summary(report, scored.result, scored.resolved)
        assert any(
            "could not be calculated (zero return dispersion)" in s for s in summary.gates.lines
        )

    def test_undeclared_development_period(self, scored: ScoredRun) -> None:
        assert scored.resolved.strategy.development_period is None
        summary = plain_summary(scored.report, scored.result, scored.resolved)
        assert any("Nobody recorded which dates" in s for s in summary.evidence.lines)

    def test_development_overlap_on_a_single_run(self, scored: ScoredRun) -> None:
        resolved = with_development(scored.resolved, date(2023, 1, 1), date(2025, 1, 1))
        summary = plain_summary(scored.report, scored.result, resolved)
        assert any("which overlaps these dates" in s for s in summary.evidence.lines)
        assert not summary.is_evidence

    def test_exposure_rejections_that_are_most_signals_are_counted(self, scored: ScoredRun) -> None:
        intent = TradeIntent(
            intent_id="x",
            ts_utc=datetime(2024, 1, 8, tzinfo=UTC),
            instrument_id=InstrumentId("AUDJPY"),
            direction=Direction.LONG,
            mechanism_tag="test",
        )
        rejection = RejectedIntent(
            intent, OrderRejectionCode.EXCEEDS_NOTIONAL_CAP, "", datetime(2024, 1, 8, tzinfo=UTC)
        )
        result = replace(scored.result, rejected_intents=(rejection,) * 30)
        summary = plain_summary(scored.report, result, scored.resolved)
        assert any("Most trade signals were refused: 30 of 49" in s for s in summary.evidence.lines)
        assert any("Refused: 30, of which 30" in s for s in summary.tested.lines)


class TestRendering:
    def test_text_has_every_section_in_order(self, scored: ScoredRun) -> None:
        body = text(plain_summary(scored.report, scored.result, scored.resolved))
        titles = [
            "What was tested",
            "Did it make money?",
            "Can you trust it? 1.",
            "Can you trust it? 2.",
            "Why it passed or failed",
            "What to do next",
        ]
        positions = [body.index(t) for t in titles]
        assert body.startswith("PLAIN-LANGUAGE SUMMARY\n") and positions == sorted(positions)

    def test_html_shows_the_summary_first_and_stays_self_contained(self, scored: ScoredRun) -> None:
        summary = plain_summary(scored.report, scored.result, scored.resolved)
        html = render_report(scored.report, scored.result, run_id="r", hashes={}, summary=summary)
        assert html.index("In plain words") < html.index("<h2>Summary")
        assert "LOST 10,415.14 JPY" in html
        assert "<script" not in html and "http://" not in html and "https://" not in html

    def test_one_line_per_gate_that_did_not_pass(self, scored: ScoredRun) -> None:
        summary = plain_summary(scored.report, scored.result, scored.resolved)
        gates = scored.report.gates
        failing = [
            c for c in (*gates.checks, gates.kill_criterion) if c.verdict is not GateVerdict.PASS
        ]
        assert len(summary.gates.lines) == len(failing) + 1
        assert any(
            "FAILED. Value 10.42; the limit is at most 10." in s for s in summary.gates.lines
        )


@pytest.fixture
def warehouse(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse" / "qtros.duckdb"
    populate(path, synthetic_bars())
    return path


@pytest.fixture(scope="module")
def base() -> ResolvedBacktestConfig:
    import qtros.alpha.strategies.vwap_pullback  # noqa: F401
    from qtros.configuration import ConfigLoader

    return ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp")


class TestWorkflow:
    def test_summary_txt_in_parent_and_every_child(
        self, base: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        planned = with_plan(base, plan_over(SINE_DAYS))
        outcome = execute(
            planned, warehouse_path=warehouse, results_root=tmp_path / "r", run_at_utc=RUN_AT
        )
        assert outcome.written is not None and outcome.summary is not None
        parent = outcome.written.directory
        assert (parent / SUMMARY_FILENAME).read_text("utf-8") == text(outcome.summary)
        assert "This is a validation run" in text(outcome.summary)
        children = list((parent / SEGMENTS_DIRECTORY).iterdir())
        assert children
        for child in children:
            body = (child / SUMMARY_FILENAME).read_text("utf-8")
            assert "one test period of a validation run" in body
            assert "PASSED every check" not in body
            html = (child / "report.html").read_text("utf-8")
            assert "In plain words" in html

    def test_development_overlap_in_a_validation_run(
        self, base: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        planned = with_development(
            with_plan(base, plan_over(SINE_DAYS)), date(2024, 1, 1), date(2024, 2, 1)
        )
        outcome = execute(
            planned,
            warehouse_path=warehouse,
            results_root=tmp_path / "r",
            run_at_utc=RUN_AT,
            write=False,
            render=False,
        )
        assert outcome.summary is not None
        assert any("are not a fresh test" in s for s in outcome.summary.evidence.lines)
        assert not outcome.summary.validated

    def test_summary_matches_the_manifest_for_a_dirty_tree(
        self, base: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        git = [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "commit.gpgsign=false",
        ]
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        (repo / "uncommitted.txt").write_text("change", encoding="utf-8")
        outcome = execute(
            base,
            warehouse_path=warehouse,
            results_root=tmp_path / "r",
            repo_root=repo,
            run_at_utc=RUN_AT,
        )
        assert outcome.written is not None and outcome.summary is not None
        assert outcome.report.trusted and not outcome.written.manifest.trusted
        assert outcome.summary.code_dirty is True and not outcome.summary.numbers_sound
        assert outcome.summary.headline.startswith("UNTRUSTED")
        html = (outcome.written.directory / "report.html").read_text("utf-8")
        assert "UNTRUSTED — this run did not reconcile" in html

    def test_cli_prints_the_summary_first_and_keeps_every_line(
        self, warehouse: Path, tmp_path: Path
    ) -> None:
        result = CliRunner().invoke(
            app,
            [
                "run",
                "phase1_mvp",
                "--config-root",
                str(CONFIG_ROOT),
                "--warehouse",
                str(warehouse),
                "--results-root",
                str(tmp_path / "results"),
                "--repo-root",
                str(CONFIG_ROOT.parent),
                "--log-level",
                "WARNING",
            ],
        )
        assert result.exit_code == 0, result.output
        out = result.output
        assert out.index("PLAIN-LANGUAGE SUMMARY") < out.index("run_id        ")
        assert "qtros run phase1_mvp" in out or "Commit your code" not in out
        for prefix in ("bars          ", "net_pnl       ", "reconciled    ", "gates         "):
            assert prefix in out
        (run_dir,) = list((tmp_path / "results").iterdir())
        assert (run_dir / SUMMARY_FILENAME).read_text("utf-8") in out


def test_plain_text_is_wrapped_but_never_splits_a_command() -> None:
    command = "`qtros run histdata_audjpy_sweep_validation_2023_2025`"
    blank = PlainSection("T?", "", ())
    long_line = "Commit your code changes first (git add, then git commit), then run it: " + command
    text = render_plain_text(
        PlainSummary(
            headline="H",
            tested=blank,
            money=blank,
            numbers=blank,
            evidence=blank,
            gates=PlainSection("Why it passed or failed", "Failed", ()),
            next_steps=PlainSection("What to do next", "", (long_line, "word " * 60)),
            numbers_sound=True,
            is_evidence=False,
            validated=False,
            code_dirty=False,
            tone="warn",
        )
    )
    assert command in text
    assert "Why it passed or failed: Failed" in text
    assert max(len(line) for line in text.splitlines()) <= 100
