"""Validation-plan segments: one full-range feature frame, a fresh run per window.

Two kinds of data are used. The committed ``phase1_mvp`` configuration on the synthetic
sine bars of ``test_builder`` exercises the real feature pipeline (warm-up trim, lag audit,
provenance) end to end. A scripted strategy on explicit OHLC bars from ``test_backtester``
makes the fresh-state claim hand-checkable: a crash that halts a full-range run must not
halt a later window's own run.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from qtros.configuration import ConfigLoader, ResolvedBacktestConfig, StrategyRegistry
from qtros.configuration.loader import with_segment
from qtros.configuration.models.backtest import BacktestConfig
from qtros.configuration.models.daterange import DateRangeConfig
from qtros.configuration.models.validation import (
    SegmentConfig,
    ValidationPlanConfig,
    WalkForwardConfig,
)
from qtros.domain.enums import Direction, ExitReason, OrderRejectionCode, SegmentRole
from qtros.domain.errors import ConfigurationError
from qtros.domain.orders import TradeIntent
from qtros.domain.signals import StrategyDecision
from qtros.engine.builder import build_run, compute_features, run_from_config
from qtros.engine.segments import SegmentRun, run_segments, slice_feature_frame
from qtros.engine.windowing import midnight_utc, segment_bounds_utc
from tests.conftest import BAR_INTERVAL, EPOCH
from tests.test_backtester import Scripted, flat_bars, frame_from_bars
from tests.test_builder import synthetic_bars

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from qtros.domain.feature_contracts import FeatureFrame
    from qtros.domain.signals import BarContext, StrategyState

CONFIG_ROOT = Path(__file__).resolve().parent.parent / "config"
BARS_PER_DAY = 288  # M5


def utc(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC)


def dr(start: date, end: date) -> DateRangeConfig:
    return DateRangeConfig(start=start, end=end)


def with_plan(
    resolved: ResolvedBacktestConfig, plan: ValidationPlanConfig
) -> ResolvedBacktestConfig:
    """Return ``resolved`` carrying ``plan`` (mirrors ``with_segment``)."""
    fields = {
        name: getattr(resolved.backtest, name) for name in type(resolved.backtest).model_fields
    }
    fields.update(validation=plan, segment=None)
    parts = {name: getattr(resolved, name) for name in type(resolved).model_fields}
    parts["backtest"] = BacktestConfig(**fields)
    return ResolvedBacktestConfig(**parts)


def plan_over(days: Sequence[date]) -> ValidationPlanConfig:
    """In-sample = first day, out-of-sample = the rest, one walk-forward window per day."""
    return ValidationPlanConfig(
        in_sample=dr(days[0], days[1]),
        out_of_sample=dr(days[1], days[-1]),
        walk_forward=WalkForwardConfig(windows=tuple(dr(a, b) for a, b in pairwise(days))),
        min_segment_trades=1,
    )


@pytest.fixture(scope="module")
def mvp() -> ResolvedBacktestConfig:
    import qtros.alpha.strategies.vwap_pullback  # noqa: F401 — registration side effect

    return ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp")


# Sine bars start Monday 2024-01-08 00:00 and run 900 M5 bars, to 2024-01-11 02:55.
SINE_DAYS = (date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10), date(2024, 1, 11))


@pytest.fixture(scope="module")
def sine_parent(mvp: ResolvedBacktestConfig) -> ResolvedBacktestConfig:
    return with_plan(mvp, plan_over(SINE_DAYS))


@pytest.fixture(scope="module")
def sine_features(mvp: ResolvedBacktestConfig) -> FeatureFrame:
    return compute_features(mvp, synthetic_bars())


@pytest.fixture(scope="module")
def sine_runs(
    sine_parent: ResolvedBacktestConfig, sine_features: FeatureFrame
) -> tuple[SegmentRun, ...]:
    return run_segments(sine_parent, sine_features)


# --------------------------------------------------------------------------------------
# Slicing
# --------------------------------------------------------------------------------------


class TestSlice:
    def test_window_rows_are_identical_to_features_computed_without_the_future(
        self, mvp: ResolvedBacktestConfig, sine_features: FeatureFrame
    ) -> None:
        """No-leak known answer: the window's rows do not depend on bars after its end."""
        start, end = utc(SINE_DAYS[1]), utc(SINE_DAYS[2])
        bars = synthetic_bars()
        truncated = compute_features(mvp, bars.filter(pl.col("ts_utc") < end))
        assert truncated.height < sine_features.height
        from_full = slice_feature_frame(sine_features, start, end)
        from_truncated = slice_feature_frame(truncated, start, end)
        assert from_full.height == BARS_PER_DAY
        assert_frame_equal(from_full.frame, from_truncated.frame)

    def test_slice_is_the_half_open_timestamp_filter(self) -> None:
        full = frame_from_bars(flat_bars(2 * BARS_PER_DAY))
        start = EPOCH + BAR_INTERVAL  # a bar sits exactly on the start
        end = EPOCH + BAR_INTERVAL * BARS_PER_DAY  # and exactly on the end
        sliced = slice_feature_frame(full, start, end)
        expected = full.frame.filter((pl.col("ts_utc") >= start) & (pl.col("ts_utc") < end))
        assert_frame_equal(sliced.frame, expected)
        timestamps = sliced.frame.get_column("ts_utc")
        assert timestamps[0] == start, "a bar exactly at start is included"
        assert timestamps[-1] == end - BAR_INTERVAL, "a bar exactly at end is excluded"
        assert sliced.height == BARS_PER_DAY - 1

    def test_metadata_is_carried_and_rows_trimmed_counts_leading_rows(
        self, sine_features: FeatureFrame
    ) -> None:
        start, end = utc(SINE_DAYS[1]), utc(SINE_DAYS[2])
        sliced = slice_feature_frame(sine_features, start, end)
        leading = sine_features.frame.filter(pl.col("ts_utc") < start).height
        assert sliced.rows_trimmed == sine_features.rows_trimmed + leading
        assert sliced.lag_audit is sine_features.lag_audit
        assert sliced.sealed_features is sine_features.sealed_features
        assert sliced.specs == sine_features.specs
        assert sliced.warmup == sine_features.warmup
        assert sliced.feature_columns == sine_features.feature_columns
        assert sliced.lag_policy is sine_features.lag_policy
        assert sliced.availability_shift_applied == sine_features.availability_shift_applied
        assert sliced.feature_set_hash() == sine_features.feature_set_hash()

    def test_sliced_frame_passes_the_run_guards(
        self, mvp: ResolvedBacktestConfig, sine_features: FeatureFrame
    ) -> None:
        sliced = slice_feature_frame(sine_features, utc(SINE_DAYS[1]), utc(SINE_DAYS[2]))
        result = build_run(mvp, sliced).run()
        assert result.reconciliation.passed
        assert result.bars_processed == sliced.height

    @pytest.mark.parametrize(
        ("start", "end"),
        [
            (EPOCH + timedelta(days=30), EPOCH + timedelta(days=31)),  # no rows
            (EPOCH, EPOCH + BAR_INTERVAL),  # one row
        ],
        ids=["empty", "one_row"],
    )
    def test_a_window_with_fewer_than_two_rows_is_refused(
        self, start: datetime, end: datetime
    ) -> None:
        with pytest.raises(ConfigurationError, match="too few feature rows"):
            slice_feature_frame(frame_from_bars(flat_bars(10)), start, end)

    def test_naive_bounds_are_refused(self) -> None:
        with pytest.raises(ConfigurationError, match="timezone-aware"):
            slice_feature_frame(
                frame_from_bars(flat_bars(10)), EPOCH.replace(tzinfo=None), EPOCH + BAR_INTERVAL * 5
            )

    def test_segment_bounds_are_midnight_utc(self) -> None:
        segment = SegmentConfig(
            label="x", role=SegmentRole.IN_SAMPLE, start=date(2024, 1, 2), end=date(2024, 1, 3)
        )
        assert segment_bounds_utc(segment) == (
            datetime(2024, 1, 2, tzinfo=UTC),
            datetime(2024, 1, 3, tzinfo=UTC),
        )
        assert midnight_utc(date(2024, 1, 2)).tzinfo is UTC


# --------------------------------------------------------------------------------------
# Running a plan
# --------------------------------------------------------------------------------------


class TestRunSegments:
    def test_one_run_per_segment_in_plan_order(
        self, sine_parent: ResolvedBacktestConfig, sine_runs: tuple[SegmentRun, ...]
    ) -> None:
        plan = sine_parent.backtest.validation
        assert plan is not None
        assert [r.segment for r in sine_runs] == list(plan.segments())
        assert [r.segment.label for r in sine_runs] == [
            "in_sample",
            "out_of_sample",
            "wf_01",
            "wf_02",
            "wf_03",
        ]

    def test_each_run_covers_exactly_its_window(
        self, sine_features: FeatureFrame, sine_runs: tuple[SegmentRun, ...]
    ) -> None:
        for run in sine_runs:
            start, end = segment_bounds_utc(run.segment)
            expected = sine_features.frame.filter(
                (pl.col("ts_utc") >= start) & (pl.col("ts_utc") < end)
            )
            assert run.result.bars_processed == expected.height
            assert run.components.feature_frame.height == expected.height
            assert run.effective_start_utc == expected.get_column("ts_utc")[0]
            assert run.effective_end_utc == expected.get_column("ts_utc")[-1]
            assert start <= run.effective_start_utc <= run.effective_end_utc < end
            assert run.result.reconciliation.passed and run.result.trusted

    def test_a_window_starting_in_the_warmup_records_a_later_effective_start(
        self, sine_features: FeatureFrame, sine_runs: tuple[SegmentRun, ...]
    ) -> None:
        wf_01 = next(r for r in sine_runs if r.segment.label == "wf_01")
        nominal, _ = segment_bounds_utc(wf_01.segment)
        assert sine_features.rows_trimmed > 0
        assert wf_01.effective_start_utc > nominal
        assert wf_01.effective_start_utc == sine_features.frame.get_column("ts_utc")[0]
        # A window after the warm-up starts on its nominal bound.
        wf_02 = next(r for r in sine_runs if r.segment.label == "wf_02")
        assert wf_02.effective_start_utc == segment_bounds_utc(wf_02.segment)[0]

    def test_every_child_starts_at_initial_cash(
        self, sine_parent: ResolvedBacktestConfig, sine_runs: tuple[SegmentRun, ...]
    ) -> None:
        cash = sine_parent.backtest.initial_cash
        for run in sine_runs:
            first = run.result.equity_curve[0]
            assert first.mtm_equity == cash
            assert first.cash == cash
            assert first.open_position_count == 0

    def test_child_configs_and_hashes(
        self, sine_parent: ResolvedBacktestConfig, sine_runs: tuple[SegmentRun, ...]
    ) -> None:
        for run in sine_runs:
            assert run.resolved.backtest.segment == run.segment
            assert run.resolved.backtest.validation is None
            assert run.components.resolved is run.resolved
            assert run.components.hashes == run.resolved.hashes()
            fills = run.result.fills
            if fills:
                assert fills[0].fill_id.startswith(run.resolved.hashes().run_id_fragment)
        run_hashes = [sine_parent.hashes().run_hash] + [
            r.resolved.hashes().run_hash for r in sine_runs
        ]
        assert len(set(run_hashes)) == len(run_hashes)

    def test_running_twice_is_identical(
        self,
        sine_parent: ResolvedBacktestConfig,
        sine_features: FeatureFrame,
        sine_runs: tuple[SegmentRun, ...],
    ) -> None:
        again = run_segments(sine_parent, sine_features)
        assert len(again) == len(sine_runs)
        assert any(r.result.fills for r in sine_runs), "the sine should trade somewhere"
        for first, second in zip(sine_runs, again, strict=True):
            assert [f.fill_id for f in first.result.fills] == [
                f.fill_id for f in second.result.fills
            ]
            assert [t.trade_id for t in first.result.trades] == [
                t.trade_id for t in second.result.trades
            ]
            assert first.result.equity_curve == second.result.equity_curve
            assert first.result.final_cash == second.result.final_cash
            assert first.effective_start_utc == second.effective_start_utc

    def test_without_a_plan_is_refused(
        self, mvp: ResolvedBacktestConfig, sine_features: FeatureFrame
    ) -> None:
        with pytest.raises(ConfigurationError, match="validation plan"):
            run_segments(mvp, sine_features)


class TestRunFromConfigHonoursSegment:
    def test_a_segment_config_runs_only_its_window(self, mvp: ResolvedBacktestConfig) -> None:
        segment = SegmentConfig(
            label="day_two", role=SegmentRole.WALK_FORWARD, start=SINE_DAYS[1], end=SINE_DAYS[2]
        )
        child = with_segment(mvp, segment)
        bars = synthetic_bars()
        components, result = run_from_config(child, bars)
        full = compute_features(mvp, bars)
        start, end = segment_bounds_utc(segment)
        window_rows = full.frame.filter(
            (pl.col("ts_utc") >= start) & (pl.col("ts_utc") < end)
        ).height
        assert window_rows == BARS_PER_DAY < full.height
        assert result.bars_processed == window_rows
        assert components.feature_frame.height == window_rows
        assert result.reconciliation.passed

    def test_a_segment_outside_the_bars_is_refused(self, mvp: ResolvedBacktestConfig) -> None:
        segment = SegmentConfig(
            label="later",
            role=SegmentRole.WALK_FORWARD,
            start=date(2024, 6, 3),
            end=date(2024, 6, 4),
        )
        with pytest.raises(ConfigurationError, match="too few feature rows"):
            run_from_config(with_segment(mvp, segment), synthetic_bars())


# --------------------------------------------------------------------------------------
# Fresh state: a halt in the full range does not reach a later window
# --------------------------------------------------------------------------------------

# Explicit bars from EPOCH (Tuesday 2024-01-02 00:00), three days of M5.
HALT_DAYS = (date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 5))
DAY_ONE_ENTRY = 10  # decision bar; fills at the open of bar 11
CRASH_BAR = 20  # 0.10 lot long from 95.000; a low of 93.800 is -12,000 (12% of 100,000)
DAY_ONE_EXIT = 30
DAY_TWO_ENTRY = BARS_PER_DAY + 12  # 2024-01-03 01:00
DAY_TWO_EXIT = BARS_PER_DAY + 40


def halting_bars() -> list[tuple[str, str, str, str]]:
    bars = flat_bars(3 * BARS_PER_DAY)
    bars[CRASH_BAR] = ("95.000", "95.100", "93.800", "95.000")
    return bars


class TimedScript(Scripted):
    """Emits scripted intents keyed by timestamp, so a window's local bar index is moot."""

    strategy_id = "vwap_pullback"
    strategy_version = "1.0.0"

    def __init__(self, by_time: Mapping[datetime, Sequence[tuple[Direction, bool]]]) -> None:
        super().__init__({})
        self._by_time = dict(by_time)

    def evaluate(self, ctx: BarContext, state: StrategyState) -> StrategyDecision:
        intents = tuple(
            TradeIntent(
                intent_id=f"{ctx.ts_utc.isoformat()}-{n}",
                ts_utc=ctx.ts_utc,
                instrument_id=ctx.instrument_id,
                direction=direction,
                is_exit=is_exit,
                requested_quantity=None if is_exit else Decimal("0.10"),
                exit_reason=ExitReason.SIGNAL_EXIT if is_exit else None,
                mechanism_tag="" if is_exit else "timed",
            )
            for n, (direction, is_exit) in enumerate(self._by_time.get(ctx.ts_utc, ()))
        )
        return StrategyDecision(state=state.advanced(), intents=intents)


def timed_registry() -> StrategyRegistry:
    def at(index: int) -> datetime:
        return EPOCH + BAR_INTERVAL * index

    script = {
        at(DAY_ONE_ENTRY): [(Direction.LONG, False)],
        at(DAY_ONE_EXIT): [(Direction.SHORT, True)],
        at(DAY_TWO_ENTRY): [(Direction.LONG, False)],
        at(DAY_TWO_EXIT): [(Direction.SHORT, True)],
    }
    registry = StrategyRegistry()
    registry.register("vwap_pullback", "1.0.0", lambda _params: TimedScript(script))
    return registry


class TestFreshState:
    def test_a_halt_in_the_full_range_does_not_halt_a_later_window(
        self, mvp: ResolvedBacktestConfig
    ) -> None:
        parent = with_plan(mvp, plan_over(HALT_DAYS))
        frame = frame_from_bars(halting_bars())
        registry = timed_registry()

        whole = build_run(parent, frame, registry=registry).run()
        assert whole.halted_at_end
        assert [r.code for r in whole.rejected_intents] == [
            OrderRejectionCode.RISK_HALTED,  # the day-two entry
            OrderRejectionCode.NO_OPEN_POSITION,  # its exit, with nothing open
        ]
        assert len(whole.closed_trades) == 1, "only the day-one trade; day two was refused"

        runs = {r.segment.label: r for r in run_segments(parent, frame, registry=registry)}
        day_one = runs["wf_01"].result
        assert day_one.halted_at_end, "the crash is inside day one's own window"

        for label in ("wf_02", "out_of_sample"):
            later = runs[label].result
            assert not later.halted_at_end
            assert later.risk_events == ()
            assert later.rejected_intents == ()
            assert len(later.closed_trades) == 1
            assert later.closed_trades[0].fills[0].ts_utc == EPOCH + BAR_INTERVAL * (
                DAY_TWO_ENTRY + 1
            )
            assert later.equity_curve[0].mtm_equity == parent.backtest.initial_cash
            assert later.reconciliation.passed

        assert runs["wf_03"].result.trades == ()
