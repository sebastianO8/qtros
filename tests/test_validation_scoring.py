"""Scoring a validation plan: Sharpe decay, pooled walk-forward profit factor, and gates.

Known answers are hand-computed from round inputs. The end-to-end tests score segment runs
built by the real engine on the synthetic sine bars of ``test_builder``.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from qtros.analytics import analyze, concentration, evaluate_gates, trade_statistics
from qtros.analytics.metrics import DrawdownResult, SharpeResult, TradeStatistics
from qtros.analytics.validation import (
    WATERMARK_DEVELOPMENT_UNDECLARED,
    WATERMARK_OOS_OVERLAPS_DEVELOPMENT,
    SegmentScore,
    ValidationScore,
    pooled_profit_factor,
    score_validation,
    sharpe_decay_pct,
)
from qtros.configuration import ConfigLoader, ReportingConfig, ResolvedBacktestConfig
from qtros.configuration.models import ConcentrationConfig, SignificancePolicyConfig
from qtros.configuration.models.daterange import DateRangeConfig
from qtros.configuration.models.strategy import StrategyConfig
from qtros.domain.enums import GateVerdict, ReturnBasis, ReturnType, SegmentRole
from qtros.domain.timekeeping import SessionCalendar, WeekBoundary
from qtros.engine.builder import compute_features
from qtros.engine.segments import SegmentRun, run_segments
from qtros.persistence.serialize import to_jsonable
from tests.test_analytics import NY, trade
from tests.test_builder import synthetic_bars
from tests.test_segments import CONFIG_ROOT, SINE_DAYS, plan_over, with_plan

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qtros.analytics.gates import GateCheck, GateReport

D = Decimal
ZERO = D("0")
EPOCH = datetime(2024, 1, 8, tzinfo=UTC)
MIN_TRADES = 400
DECAY = "oos_sharpe_decay_max_pct"
WFO = "wfo_min_profit_factor"


# --------------------------------------------------------------------------------------
# Pure functions
# --------------------------------------------------------------------------------------


class TestSharpeDecay:
    @pytest.mark.parametrize(
        ("is_", "oos", "expected"),
        [
            ("2.0", "1.5", "25.000000"),
            ("2.0", "1.4", "30.000000"),
            ("2.0", "1.3", "35.000000"),
            ("1.0", "1.2", "-20.000000"),
        ],
    )
    def test_known_answers(self, is_: str, oos: str, expected: str) -> None:
        value, reason = sharpe_decay_pct(D(is_), D(oos))
        assert value is not None
        assert str(value) == expected
        assert reason == ""

    @pytest.mark.parametrize(
        ("is_", "oos"),
        [(D("0"), D("1")), (D("-0.5"), D("1")), (None, D("1")), (D("1"), None)],
        ids=["zero_is", "negative_is", "undefined_is", "undefined_oos"],
    )
    def test_undefined(self, is_: Decimal | None, oos: Decimal | None) -> None:
        value, reason = sharpe_decay_pct(is_, oos)
        assert value is None
        assert reason


def stats(gross_profit: str, gross_loss: str, count: int = 0) -> TradeStatistics:
    gp, gl = D(gross_profit), D(gross_loss)
    return TradeStatistics(
        trade_count=count,
        winners=0,
        losers=0,
        scratches=0,
        win_rate=None,
        gross_profit=gp,
        gross_loss=gl,
        net_pnl=gp - gl,
        profit_factor=None,
        expectancy=None,
        average_win=None,
        average_loss=None,
        largest_win=ZERO,
        largest_loss=ZERO,
        total_costs=ZERO,
        average_bars_held=None,
        open_at_end=False,
    )


class TestPooledProfitFactor:
    def test_zero_trade_window_counts_as_zero(self) -> None:
        value, reason = pooled_profit_factor(
            [stats("1000", "500"), stats("200", "400"), stats("0", "0")]
        )
        assert str(value) == "1.333333" and reason == ""

    def test_window_without_losses_still_pools(self) -> None:
        value, _ = pooled_profit_factor([stats("300", "200"), stats("100", "0"), stats("0", "150")])
        assert str(value) == "1.142857"

    def test_no_losses_anywhere_is_undefined(self) -> None:
        value, reason = pooled_profit_factor([stats("300", "0"), stats("0", "0")])
        assert value is None and reason == "no losing trades in any window"

    def test_no_windows_is_undefined(self) -> None:
        value, reason = pooled_profit_factor([])
        assert value is None and reason


# --------------------------------------------------------------------------------------
# Gates with a validation score
# --------------------------------------------------------------------------------------


def sharpe_result(value: Decimal | None) -> SharpeResult:
    return SharpeResult(
        value,
        10,
        D("0.01"),
        D("0.005"),
        252,
        ZERO,
        ReturnBasis.DAILY_CLOSED_EQUITY,
        ReturnType.ARITHMETIC,
        "" if value is not None else "x",
    )


def segment(label: str, role: SegmentRole, count: int) -> SegmentScore:
    return SegmentScore(
        label=label,
        role=role,
        start=date(2024, 1, 1),
        end=date(2024, 2, 1),
        effective_start_utc=EPOCH,
        effective_end_utc=EPOCH,
        child_run_hash="h",
        trades=stats("0", "0", count),
        sharpe=sharpe_result(D("1")),
        open_at_end=False,
        thin=False,
        overlaps_development=False,
    )


def validation(
    *,
    decay: str | None = "10",
    is_trades: int = 50,
    oos_trades: int = 50,
    pf: str | None = "2",
    wfo_trades: int = MIN_TRADES,
    min_segment_trades: int = 30,
    watermarks: tuple[str, ...] = (),
) -> ValidationScore:
    return ValidationScore(
        in_sample=segment("in_sample", SegmentRole.IN_SAMPLE, is_trades),
        out_of_sample=segment("out_of_sample", SegmentRole.OUT_OF_SAMPLE, oos_trades),
        walk_forward=(segment("wf_01", SegmentRole.WALK_FORWARD, wfo_trades),),
        sharpe_decay_pct=None if decay is None else D(decay),
        decay_reason="" if decay is not None else "in-sample Sharpe undefined",
        wfo_profit_factor=None if pf is None else D(pf),
        wfo_reason="" if pf is not None else "no losing trades in any window",
        wfo_trade_count=wfo_trades,
        min_segment_trades=min_segment_trades,
        watermarks=watermarks,
    )


def gates_for(
    cal: SessionCalendar,
    score: ValidationScore | None = None,
    *,
    watermarks: Sequence[str] = (),
    pass_validation: bool = True,
) -> GateReport:
    """Gates on inputs where every in-sample gate passes (mirrors test_analytics).

    With ``pass_validation=False`` the call is made the old way, without the keyword.
    """
    trades = [trade(f"t{i}", "100" if i % 3 else "-20") for i in range(MIN_TRADES)]
    stats_ = trade_statistics(trades)
    sharpe = sharpe_result(D("2"))
    dd = DrawdownResult(D("100"), D("95"), D("5"), D("5"), None, None, 10)
    conc = concentration(trades, ConcentrationConfig(top_n_trades=5), cal)
    reporting = ReportingConfig(reporting_id="r")
    significance = SignificancePolicyConfig.model_validate(
        {"tier": "STANDARD", "min_trades": MIN_TRADES}
    )
    if not pass_validation:
        return evaluate_gates(
            stats=stats_,
            sharpe=sharpe,
            drawdown=dd,
            concentration=conc,
            reporting=reporting,
            significance=significance,
            watermarks=watermarks,
        )
    return evaluate_gates(
        stats=stats_,
        sharpe=sharpe,
        drawdown=dd,
        concentration=conc,
        reporting=reporting,
        significance=significance,
        watermarks=watermarks,
        validation=score,
    )


def check(report: GateReport, name: str) -> GateCheck:
    return next(c for c in report.checks if c.name == name)


@pytest.fixture(scope="module")
def calendar() -> SessionCalendar:
    return SessionCalendar(
        calendar_id="fx",
        week_open=WeekBoundary(6, time(17, 0), NY),
        week_close=WeekBoundary(4, time(17, 0), NY),
        rollover_time_local=time(17, 0),
        rollover_tz=NY,
    )


class TestGatesWithValidation:
    def test_without_validation_is_unchanged(self, calendar: SessionCalendar) -> None:
        old_way = gates_for(calendar, pass_validation=False)
        explicit_none = gates_for(calendar, None)
        assert explicit_none == old_way
        assert to_jsonable(explicit_none) == to_jsonable(old_way)
        assert old_way.not_evaluated == (DECAY, WFO)
        assert not old_way.fully_evaluated
        assert check(old_way, DECAY).verdict is GateVerdict.NOT_EVALUATED
        assert old_way.overall is GateVerdict.PASS and not old_way.publishable

    def test_all_pass_is_fully_evaluated_and_publishable(self, calendar: SessionCalendar) -> None:
        report = gates_for(calendar, validation())
        assert report.not_evaluated == ()
        assert report.fully_evaluated
        assert report.overall is GateVerdict.PASS and report.publishable
        assert [c.name for c in report.checks][-2:] == [DECAY, WFO]

    @pytest.mark.parametrize(
        ("decay", "verdict"),
        [("30", GateVerdict.PASS), ("30.000001", GateVerdict.FAIL), ("-20", GateVerdict.PASS)],
    )
    def test_decay_threshold_is_inclusive(
        self, calendar: SessionCalendar, decay: str, verdict: GateVerdict
    ) -> None:
        c = check(gates_for(calendar, validation(decay=decay)), DECAY)
        assert c.verdict is verdict
        assert c.observed == D(decay)
        assert c.threshold == D("30.0")

    @pytest.mark.parametrize(
        ("pf", "verdict"), [("1.15", GateVerdict.PASS), ("1.149999", GateVerdict.FAIL)]
    )
    def test_pf_threshold_is_inclusive(
        self, calendar: SessionCalendar, pf: str, verdict: GateVerdict
    ) -> None:
        c = check(gates_for(calendar, validation(pf=pf)), WFO)
        assert c.verdict is verdict
        assert c.threshold == D("1.15")

    @pytest.mark.parametrize(
        ("score", "verdict", "observed"),
        [
            (validation(), GateVerdict.PASS, D("10")),
            (validation(decay="40"), GateVerdict.FAIL, D("40")),
            (validation(decay=None), GateVerdict.FAIL, None),
            (validation(decay=None, is_trades=29), GateVerdict.INSUFFICIENT_SAMPLE, None),
            (validation(is_trades=29), GateVerdict.INSUFFICIENT_SAMPLE, D("10")),
            (validation(oos_trades=29), GateVerdict.INSUFFICIENT_SAMPLE, D("10")),
            (validation(is_trades=30, oos_trades=30), GateVerdict.PASS, D("10")),
        ],
        ids=[
            "defined_enough_pass",
            "defined_enough_fail",
            "undefined_enough",
            "undefined_too_few",
            "defined_too_few_is",
            "defined_too_few_oos",
            "exactly_the_floor",
        ],
    )
    def test_decay_verdict_matrix(
        self,
        calendar: SessionCalendar,
        score: ValidationScore,
        verdict: GateVerdict,
        observed: Decimal | None,
    ) -> None:
        report = gates_for(calendar, score)
        c = check(report, DECAY)
        assert c.verdict is verdict
        assert c.observed == observed
        assert report.overall is verdict
        if observed is None:
            assert c.detail == "in-sample Sharpe undefined"

    @pytest.mark.parametrize(
        ("score", "verdict", "observed"),
        [
            (validation(), GateVerdict.PASS, D("2")),
            (validation(pf="1.0"), GateVerdict.FAIL, D("1.0")),
            (validation(pf=None), GateVerdict.FAIL, None),
            (
                validation(pf=None, wfo_trades=MIN_TRADES - 1),
                GateVerdict.INSUFFICIENT_SAMPLE,
                None,
            ),
            (validation(wfo_trades=MIN_TRADES - 1), GateVerdict.INSUFFICIENT_SAMPLE, D("2")),
        ],
        ids=[
            "defined_enough_pass",
            "defined_enough_fail",
            "undefined_enough",
            "undefined_too_few",
            "defined_too_few",
        ],
    )
    def test_wfo_verdict_matrix(
        self,
        calendar: SessionCalendar,
        score: ValidationScore,
        verdict: GateVerdict,
        observed: Decimal | None,
    ) -> None:
        report = gates_for(calendar, score)
        c = check(report, WFO)
        assert c.verdict is verdict
        assert c.observed == observed
        assert report.overall is verdict
        if observed is None:
            assert c.detail == "no losing trades in any window"

    @pytest.mark.parametrize(
        "mark", [WATERMARK_OOS_OVERLAPS_DEVELOPMENT, WATERMARK_DEVELOPMENT_UNDECLARED]
    )
    def test_validation_watermark_blocks_publication(
        self, calendar: SessionCalendar, mark: str
    ) -> None:
        report = gates_for(calendar, validation(watermarks=(mark,)), watermarks=("existing",))
        assert report.overall is GateVerdict.PASS
        assert report.fully_evaluated
        assert report.watermarks == ("existing", mark)
        assert not report.publishable


# --------------------------------------------------------------------------------------
# score_validation end to end on engine-built segment runs
# --------------------------------------------------------------------------------------


def with_development(
    resolved: ResolvedBacktestConfig, period: DateRangeConfig | None
) -> ResolvedBacktestConfig:
    """Return ``resolved`` with ``strategy.development_period`` replaced."""
    strategy_fields = {
        name: getattr(resolved.strategy, name) for name in type(resolved.strategy).model_fields
    }
    strategy_fields["development_period"] = period
    parts = {name: getattr(resolved, name) for name in type(resolved).model_fields}
    parts["strategy"] = StrategyConfig(**strategy_fields)
    return ResolvedBacktestConfig(**parts)


def with_floor(resolved: ResolvedBacktestConfig, floor: int) -> ResolvedBacktestConfig:
    """Return ``resolved`` with the plan's ``min_segment_trades`` replaced."""
    plan = resolved.backtest.validation
    assert plan is not None
    return with_plan(resolved, plan.model_copy(update={"min_segment_trades": floor}))


Scored = tuple[ResolvedBacktestConfig, tuple[SegmentRun, ...]]


@pytest.fixture(scope="module")
def scored() -> Scored:
    import qtros.alpha.strategies.vwap_pullback  # noqa: F401 — registration side effect

    mvp = ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp")
    parent = with_development(with_plan(mvp, plan_over(SINE_DAYS)), None)
    runs = run_segments(parent, compute_features(mvp, synthetic_bars()))
    return parent, runs


class TestScoreValidation:
    def test_segment_statistics_match_the_child_results(self, scored: Scored) -> None:
        parent, runs = scored
        cal = runs[0].components.calendar
        score = score_validation(runs, parent, cal)
        segments = (score.in_sample, score.out_of_sample, *score.walk_forward)
        assert [s.label for s in segments] == [
            "in_sample",
            "out_of_sample",
            "wf_01",
            "wf_02",
            "wf_03",
        ]
        assert any(s.trades.trade_count for s in segments), "the sine should trade somewhere"
        for seg, run in zip(segments, runs, strict=True):
            result = run.result
            assert seg.role is run.segment.role
            assert seg.trades.trade_count == len(result.closed_trades)
            assert seg.trades == trade_statistics(result.trades)
            assert seg.open_at_end == seg.trades.open_at_end
            assert seg.child_run_hash == run.components.hashes.run_hash
            assert seg.effective_start_utc == run.effective_start_utc
            assert seg.effective_end_utc == run.effective_end_utc
            assert (seg.start, seg.end) == (run.segment.start, run.segment.end)
            assert seg.thin == (seg.trades.trade_count < 1)
            assert seg.overlaps_development is None
            # Sharpe is computed exactly the way analyze computes it for a full run.
            full = analyze(result, run.resolved, cal, scored_at_utc=EPOCH)
            assert seg.sharpe == full.sharpe
        assert score.wfo_trade_count == sum(s.trades.trade_count for s in score.walk_forward)
        expected_pf, _ = pooled_profit_factor([s.trades for s in score.walk_forward])
        assert score.wfo_profit_factor == expected_pf
        expected_decay, _ = sharpe_decay_pct(
            score.in_sample.sharpe.sharpe, score.out_of_sample.sharpe.sharpe
        )
        assert score.sharpe_decay_pct == expected_decay
        assert score.min_segment_trades == 1
        assert score.watermarks == (WATERMARK_DEVELOPMENT_UNDECLARED,)

    def test_thin_follows_the_plan_floor(self, scored: Scored) -> None:
        parent, runs = scored
        strict_parent = with_floor(parent, 10_000)
        score = score_validation(runs, strict_parent, runs[0].components.calendar)
        assert score.min_segment_trades == 10_000
        assert all(s.thin for s in (score.in_sample, score.out_of_sample, *score.walk_forward))

    @pytest.mark.parametrize(
        ("period", "expected_oos", "watermarks"),
        [
            # Ends exactly where out-of-sample starts: half-open, so OOS does not overlap.
            # It still covers wf_01 (the same day), so the plan is watermarked.
            ((date(2024, 1, 1), SINE_DAYS[1]), False, (WATERMARK_OOS_OVERLAPS_DEVELOPMENT,)),
            # Ends exactly where the first segment starts: nothing overlaps.
            ((date(2023, 1, 1), SINE_DAYS[0]), False, ()),
            # Runs one day into out-of-sample.
            ((date(2024, 1, 1), SINE_DAYS[2]), True, (WATERMARK_OOS_OVERLAPS_DEVELOPMENT,)),
        ],
        ids=["touching_oos_covering_wf_01", "disjoint", "overlapping_oos"],
    )
    def test_development_overlap_is_half_open(
        self,
        scored: Scored,
        period: tuple[date, date],
        expected_oos: bool,
        watermarks: tuple[str, ...],
    ) -> None:
        parent, runs = scored
        declared = with_development(parent, DateRangeConfig(start=period[0], end=period[1]))
        score = score_validation(runs, declared, runs[0].components.calendar)
        assert score.out_of_sample.overlaps_development is expected_oos
        assert score.watermarks == watermarks

    def test_development_ending_where_oos_and_windows_start_is_clean(self, scored: Scored) -> None:
        """Development = the in-sample day; with wf_01 dropped, nothing else touches it."""
        parent, runs = scored
        kept = tuple(r for r in runs if r.segment.label != "wf_01")
        declared = with_development(parent, DateRangeConfig(start=SINE_DAYS[0], end=SINE_DAYS[1]))
        score = score_validation(kept, declared, runs[0].components.calendar)
        assert score.in_sample.overlaps_development is True
        assert score.out_of_sample.overlaps_development is False
        assert all(s.overlaps_development is False for s in score.walk_forward)
        assert score.watermarks == ()

    def test_score_serialises_and_flows_through_analyze(self, scored: Scored) -> None:
        parent, runs = scored
        cal = runs[0].components.calendar
        score = score_validation(runs, parent, cal)
        first = runs[0].result
        report = analyze(first, parent, cal, scored_at_utc=EPOCH, validation=score)
        assert report.validation is score
        assert report.gates.not_evaluated == ()
        assert report.gates.fully_evaluated
        assert report.gates.watermarks[-1] == WATERMARK_DEVELOPMENT_UNDECLARED
        assert not report.gates.publishable
        flat = to_jsonable(report)
        assert flat["validation"]["in_sample"]["role"] == "IN_SAMPLE"
        assert flat["validation"]["in_sample"]["start"] == SINE_DAYS[0].isoformat()
        assert flat["validation"]["watermarks"] == [WATERMARK_DEVELOPMENT_UNDECLARED]
        without = analyze(first, parent, cal, scored_at_utc=EPOCH)
        assert without.validation is None
        assert to_jsonable(without)["validation"] is None
        assert dataclasses.replace(report, validation=None, gates=without.gates) == without

    def test_needs_one_in_sample_and_one_out_of_sample(self, scored: Scored) -> None:
        parent, runs = scored
        with pytest.raises(ValueError, match="exactly one in-sample"):
            score_validation(runs[1:], parent, runs[0].components.calendar)

    def test_needs_a_validation_plan(self, scored: Scored) -> None:
        _, runs = scored
        bare = runs[0].resolved  # children carry no plan
        with pytest.raises(ValueError, match="validation plan"):
            score_validation(runs, bare, runs[0].components.calendar)
