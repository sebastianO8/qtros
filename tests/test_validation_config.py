"""Validation-plan configuration: schema rules, hash partitioning, per-segment copies."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from qtros.configuration import (
    BacktestConfig,
    ProvenanceClass,
    ResolvedBacktestConfig,
    StrategyConfig,
    ValidationPlanConfig,
    WalkForwardConfig,
    partition,
    with_segment,
)
from qtros.domain.enums import SegmentRole
from tests.test_configuration import BACKTEST, STRATEGY, resolved

WINDOWS: list[dict[str, str]] = [
    {"start": "2023-01-01", "end": "2023-07-01"},
    {"start": "2023-07-01", "end": "2024-01-01"},
    {"start": "2024-01-01", "end": "2024-07-01"},
]

PLAN: dict[str, Any] = {
    "in_sample": {"start": "2023-01-01", "end": "2024-01-01"},
    "out_of_sample": {"start": "2024-01-01", "end": "2024-07-01"},
    "walk_forward": {"windows": WINDOWS},
    "min_segment_trades": 100,
}

OUTER: dict[str, str] = {"start": "2023-01-01", "end": "2024-07-01"}


def _backtest(**overrides: Any) -> BacktestConfig:
    return BacktestConfig(**{**BACKTEST, "date_range": OUTER, **overrides})


def _resolved(**overrides: Any) -> ResolvedBacktestConfig:
    base = resolved()
    return base.model_copy(update={"backtest": _backtest(**overrides)})


def _plan(**overrides: Any) -> dict[str, Any]:
    return {**PLAN, **overrides}


class TestPlanRules:
    def test_valid_plan_parses(self) -> None:
        assert ValidationPlanConfig(**PLAN).min_segment_trades == 100

    def test_overlap_is_refused(self) -> None:
        bad = _plan(out_of_sample={"start": "2023-12-01", "end": "2024-07-01"})
        with pytest.raises(ValidationError, match="must not overlap"):
            ValidationPlanConfig(**bad)

    def test_out_of_sample_before_in_sample_is_allowed(self) -> None:
        swapped = _plan(
            in_sample={"start": "2024-01-01", "end": "2024-07-01"},
            out_of_sample={"start": "2023-01-01", "end": "2024-01-01"},
        )
        assert ValidationPlanConfig(**swapped)

    def test_non_contiguous_windows_are_refused(self) -> None:
        gap = [WINDOWS[0], {"start": "2023-08-01", "end": "2024-01-01"}]
        with pytest.raises(ValidationError, match="contiguous"):
            WalkForwardConfig.model_validate({"windows": gap})

    def test_out_of_order_windows_are_refused(self) -> None:
        with pytest.raises(ValidationError, match="sorted"):
            WalkForwardConfig.model_validate({"windows": [WINDOWS[1], WINDOWS[0]]})

    def test_fewer_than_two_windows_are_refused(self) -> None:
        with pytest.raises(ValidationError, match="at least 2"):
            WalkForwardConfig.model_validate({"windows": [WINDOWS[0]]})

    def test_min_segment_trades_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            ValidationPlanConfig(**_plan(min_segment_trades=0))

    def test_segments_labels_roles_and_order(self) -> None:
        segments = ValidationPlanConfig(**PLAN).segments()
        assert [s.label for s in segments] == [
            "in_sample",
            "out_of_sample",
            "wf_01",
            "wf_02",
            "wf_03",
        ]
        assert [s.role for s in segments] == [
            SegmentRole.IN_SAMPLE,
            SegmentRole.OUT_OF_SAMPLE,
            SegmentRole.WALK_FORWARD,
            SegmentRole.WALK_FORWARD,
            SegmentRole.WALK_FORWARD,
        ]
        assert segments[2].start.isoformat() == "2023-01-01"
        assert segments[4].end.isoformat() == "2024-07-01"


class TestBacktestRules:
    def test_plan_inside_date_range_is_accepted(self) -> None:
        assert _backtest(validation=PLAN).validation is not None

    @pytest.mark.parametrize(
        "bad",
        [
            _plan(in_sample={"start": "2022-12-01", "end": "2024-01-01"}),
            _plan(out_of_sample={"start": "2024-01-01", "end": "2024-08-01"}),
            _plan(
                walk_forward={
                    "windows": [
                        WINDOWS[0],
                        WINDOWS[1],
                        {"start": "2024-01-01", "end": "2024-08-01"},
                    ]
                }
            ),
        ],
    )
    def test_range_outside_date_range_is_refused(self, bad: dict[str, Any]) -> None:
        with pytest.raises(ValidationError, match="inside date_range"):
            _backtest(validation=bad)

    def test_segment_outside_date_range_is_refused(self) -> None:
        segment = {
            "label": "late",
            "role": "OUT_OF_SAMPLE",
            "start": "2024-01-01",
            "end": "2025-01-01",
        }
        with pytest.raises(ValidationError, match="inside date_range"):
            _backtest(segment=segment)

    def test_segment_with_validation_is_refused(self) -> None:
        segment = {
            "label": "in_sample",
            "role": "IN_SAMPLE",
            "start": "2023-01-01",
            "end": "2024-01-01",
        }
        with pytest.raises(ValidationError, match="may not both be set"):
            _backtest(validation=PLAN, segment=segment)

    def test_segment_label_pattern(self) -> None:
        segment = {
            "label": "Bad Label",
            "role": "IN_SAMPLE",
            "start": "2023-01-01",
            "end": "2024-01-01",
        }
        with pytest.raises(ValidationError):
            _backtest(segment=segment)

    def test_segment_end_must_follow_start(self) -> None:
        segment = {
            "label": "x",
            "role": "IN_SAMPLE",
            "start": "2024-01-01",
            "end": "2024-01-01",
        }
        with pytest.raises(ValidationError):
            _backtest(segment=segment)


class TestHashing:
    def test_absent_fields_appear_in_no_partition(self) -> None:
        parts = partition(resolved())
        for kind in ProvenanceClass:
            backtest = parts[kind].get("backtest", {})
            assert "validation" not in backtest
            assert "segment" not in backtest
            assert "development_period" not in parts[kind].get("strategy", {})

    def test_validation_changes_run_hash_only(self) -> None:
        plain = _resolved().hashes()
        planned = _resolved(validation=PLAN).hashes()
        assert planned.run_hash != plain.run_hash
        assert planned.report_hash == plain.report_hash

    def test_moving_a_walk_forward_boundary_changes_run_hash(self) -> None:
        moved = [
            WINDOWS[0],
            {"start": "2023-07-01", "end": "2023-12-01"},
            {"start": "2023-12-01", "end": "2024-07-01"},
        ]
        base = _resolved(validation=PLAN).hashes()
        other = _resolved(validation=_plan(walk_forward={"windows": moved})).hashes()
        assert other.run_hash != base.run_hash

    def test_min_segment_trades_changes_run_hash(self) -> None:
        base = _resolved(validation=PLAN).hashes()
        other = _resolved(validation=_plan(min_segment_trades=101)).hashes()
        assert other.run_hash != base.run_hash

    def test_development_period_changes_run_hash(self) -> None:
        base = resolved()
        strategy = StrategyConfig(
            **{**STRATEGY, "development_period": {"start": "2022-01-01", "end": "2023-01-01"}}
        )
        changed = base.model_copy(update={"strategy": strategy})
        assert changed.hashes().run_hash != base.hashes().run_hash
        assert changed.hashes().report_hash == base.hashes().report_hash


class TestWithSegment:
    def test_each_segment_has_a_distinct_run_hash(self) -> None:
        parent = _resolved(validation=PLAN)
        parent_hashes = parent.hashes()
        seen = {parent_hashes.run_hash}
        for segment in parent.backtest.validation.segments():  # type: ignore[union-attr]
            child = with_segment(parent, segment)
            hashes = child.hashes()
            assert hashes.run_hash not in seen
            seen.add(hashes.run_hash)
            assert hashes.report_hash == parent_hashes.report_hash
            assert child.backtest.validation is None
            assert child.backtest.segment == segment

    def test_everything_else_is_carried_over(self) -> None:
        parent = _resolved(validation=PLAN)
        segment = parent.backtest.validation.segments()[0]  # type: ignore[union-attr]
        child = with_segment(parent, segment)
        assert child.backtest.initial_cash == parent.backtest.initial_cash
        assert child.backtest.paths == parent.backtest.paths
        assert child.backtest.date_range == parent.backtest.date_range
        assert child.instrument == parent.instrument
        assert child.strategy == parent.strategy

    def test_segment_outside_date_range_is_revalidated(self) -> None:
        parent = _resolved(validation=PLAN)
        segment = ValidationPlanConfig(
            **_plan(
                in_sample={"start": "2020-01-01", "end": "2021-01-01"},
            )
        ).segments()[0]
        with pytest.raises(ValidationError, match="inside date_range"):
            with_segment(parent, segment)
