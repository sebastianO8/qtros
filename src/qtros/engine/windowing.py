"""Cut a date window out of a finished feature frame.

This sits in its own module so that both :mod:`qtros.engine.builder` (which honours a
config's ``segment``) and :mod:`qtros.engine.segments` (which runs a whole validation plan
on top of ``build_run``) can use it without importing each other. See
:mod:`qtros.engine.segments` for why cutting a computed frame cannot leak.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Final

import polars as pl

from qtros.domain.errors import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qtros.configuration.models.validation import SegmentConfig
    from qtros.domain.feature_contracts import FeatureFrame

MIN_WINDOW_ROWS: Final[int] = 2
"""Fewest rows a window may hold. With fewer, the T-1 lag leaves no bar to decide on and
no next bar to fill at, so the run would be empty by construction rather than by result."""


def midnight_utc(day: date) -> datetime:
    """Return 00:00 UTC on a date: the instant a half-open date bound denotes."""
    return datetime.combine(day, time.min, tzinfo=UTC)


def segment_bounds_utc(segment: SegmentConfig) -> tuple[datetime, datetime]:
    """Return a segment's half-open window as UTC instants.

    Args:
        segment: The segment.

    Returns:
        ``(start, end)``: rows with ``start <= ts_utc < end`` belong to the segment.
    """
    return midnight_utc(segment.start), midnight_utc(segment.end)


def slice_feature_frame(
    feature_frame: FeatureFrame, start_utc: datetime, end_utc: datetime
) -> FeatureFrame:
    """Return the rows of a computed feature frame with ``start_utc <= ts_utc < end_utc``.

    Feature values are not recomputed: each row keeps the value computed over the full
    range, which depended only on rows at or before it. Every other field is carried over
    unchanged — specs, warmup plan, lag policy, availability shift, lag-audit report,
    feature columns, and sealed provenance — so ``BarContextFactory``'s guards and
    ``verify_feature_provenance`` see exactly what they saw on the full frame.
    ``rows_trimmed`` grows by the leading rows dropped, so it still counts the input rows
    that precede the frame's first row.

    Args:
        feature_frame: A computed frame, ascending by ``ts_utc``.
        start_utc: First instant included. Must be timezone-aware.
        end_utc: First instant excluded. Must be timezone-aware.

    Returns:
        The windowed frame.

    Raises:
        ConfigurationError: If a bound is naive, or fewer than two rows fall inside the
            window.
    """
    if start_utc.tzinfo is None or end_utc.tzinfo is None:
        raise ConfigurationError(
            "window bounds must be timezone-aware UTC instants",
            start=start_utc.isoformat(),
            end=end_utc.isoformat(),
        )
    frame = feature_frame.frame
    ts = pl.col("ts_utc")
    leading: int = frame.select((ts < start_utc).sum()).item()
    window = frame.filter((ts >= start_utc) & (ts < end_utc))
    if window.height < MIN_WINDOW_ROWS:
        raise ConfigurationError(
            "window holds too few feature rows to run",
            start=start_utc.isoformat(),
            end=end_utc.isoformat(),
            rows=window.height,
            minimum=MIN_WINDOW_ROWS,
            frame_first=_first_ts(frame),
            frame_last=_last_ts(frame),
        )
    return dataclasses.replace(
        feature_frame, frame=window, rows_trimmed=feature_frame.rows_trimmed + leading
    )


def _first_ts(frame: pl.DataFrame) -> str | None:
    """Return the first timestamp as ISO text, or ``None`` for an empty frame."""
    return frame.get_column("ts_utc")[0].isoformat() if frame.height else None


def _last_ts(frame: pl.DataFrame) -> str | None:
    """Return the last timestamp as ISO text, or ``None`` for an empty frame."""
    return frame.get_column("ts_utc")[-1].isoformat() if frame.height else None


__all__: Sequence[str] = (
    "MIN_WINDOW_ROWS",
    "midnight_utc",
    "segment_bounds_utc",
    "slice_feature_frame",
)
