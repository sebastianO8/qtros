"""Validation plans: in-sample / out-of-sample split and walk-forward windows.

A plan is configuration only. It names date segments; nothing here runs a backtest.
Every range is half-open, ``[start, end)``, as in :class:`DateRangeConfig`, so adjacent
segments tile without overlap. The plan is run-affecting: moving a boundary or changing the
trade floor mints a new run hash, so a plan cannot be quietly edited after seeing results.
"""

from __future__ import annotations

from datetime import date
from itertools import pairwise

from pydantic import Field, model_validator

from qtros.configuration.models.base import ProvenanceClass, QtrosConfig
from qtros.configuration.models.daterange import DateRangeConfig
from qtros.domain.enums import SegmentRole

_MIN_WALK_FORWARD_WINDOWS: int = 2


class SegmentConfig(QtrosConfig):
    """One labelled date segment, half-open ``[start, end)``.

    Attributes:
        label: Stable identifier: lowercase letters, digits, underscores.
        role: What the segment is used for.
        start: First date included.
        end: First date excluded.
    """

    __provenance__ = ProvenanceClass.RUN_AFFECTING

    label: str = Field(pattern=r"^[a-z0-9_]+$")
    role: SegmentRole
    start: date
    end: date

    @model_validator(mode="after")
    def _ordered(self) -> SegmentConfig:
        """Require a non-empty segment."""
        if self.end <= self.start:
            raise ValueError("segment.end must be after segment.start")
        return self

    @property
    def date_range(self) -> DateRangeConfig:
        """Return the segment's dates as a :class:`DateRangeConfig`."""
        return DateRangeConfig(start=self.start, end=self.end)


class WalkForwardConfig(QtrosConfig):
    """Consecutive walk-forward windows.

    Attributes:
        windows: At least two windows, sorted, each ending where the next begins.
    """

    windows: tuple[DateRangeConfig, ...]

    @model_validator(mode="after")
    def _contiguous(self) -> WalkForwardConfig:
        """Require at least two windows, sorted and contiguous."""
        if len(self.windows) < _MIN_WALK_FORWARD_WINDOWS:
            raise ValueError(f"walk_forward needs at least {_MIN_WALK_FORWARD_WINDOWS} windows")
        for previous, current in pairwise(self.windows):
            if current.start < previous.start:
                raise ValueError("walk_forward windows must be sorted by start date")
            if current.start != previous.end:
                raise ValueError(
                    "walk_forward windows must be contiguous: each window's end must equal "
                    "the next window's start"
                )
        return self


class ValidationPlanConfig(QtrosConfig):
    """In-sample / out-of-sample split plus walk-forward windows.

    Attributes:
        in_sample: The development period.
        out_of_sample: The held-out period. Must not overlap ``in_sample``; it may come
            before or after it.
        walk_forward: Contiguous walk-forward windows.
        min_segment_trades: Closed trades a segment needs before its statistics count.
    """

    __provenance__ = ProvenanceClass.RUN_AFFECTING

    in_sample: DateRangeConfig
    out_of_sample: DateRangeConfig
    walk_forward: WalkForwardConfig
    min_segment_trades: int = Field(gt=0)

    @model_validator(mode="after")
    def _disjoint(self) -> ValidationPlanConfig:
        """Refuse an out-of-sample range that overlaps the in-sample range."""
        is_, oos = self.in_sample, self.out_of_sample
        if is_.start < oos.end and oos.start < is_.end:
            raise ValueError("out_of_sample must not overlap in_sample")
        return self

    def segments(self) -> tuple[SegmentConfig, ...]:
        """Return every segment in order: in-sample, out-of-sample, then ``wf_01``..``wf_NN``.

        Returns:
            The segments, with matching roles.
        """
        out = [
            SegmentConfig(
                label="in_sample",
                role=SegmentRole.IN_SAMPLE,
                start=self.in_sample.start,
                end=self.in_sample.end,
            ),
            SegmentConfig(
                label="out_of_sample",
                role=SegmentRole.OUT_OF_SAMPLE,
                start=self.out_of_sample.start,
                end=self.out_of_sample.end,
            ),
        ]
        out.extend(
            SegmentConfig(
                label=f"wf_{index:02d}",
                role=SegmentRole.WALK_FORWARD,
                start=window.start,
                end=window.end,
            )
            for index, window in enumerate(self.walk_forward.windows, start=1)
        )
        return tuple(out)
