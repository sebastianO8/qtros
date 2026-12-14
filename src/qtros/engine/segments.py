"""Run every segment of a validation plan as its own fresh backtest.

**One feature frame, many windows.** Features are computed once over the whole
``date_range``; each segment's rows are then cut out of the finished frame by timestamp,
``start 00:00 UTC <= ts_utc < end 00:00 UTC``. This cannot leak future information into a
window. A value at row *t* of the full frame depends only on rows at or before *t* — the
pipeline's prefix-invariance audit (Directive 1) verifies exactly that, and a frame that
failed it never reaches here. So the indicator values at a window's first rows were
computed from earlier bars, i.e. from the past, which is the same information a live
system starting that day would hold. Cutting the frame after computation, rather than
recomputing on each window's bars, is also what keeps an out-of-sample window from
spending its first weeks in warm-up.

**Fresh state per window.** Each segment is built with the unchanged
:func:`~qtros.engine.builder.build_run` from its own child configuration
(:func:`~qtros.configuration.loader.with_segment`): a new portfolio at ``initial_cash``, a
new risk engine (peak reset, not halted), a new identifier factory prefixed by the child's
run hash, and a new strategy with empty state. Nothing carries over from an earlier
window, so a drawdown halt in one window cannot silence the next, and each window's
statistics describe that window alone.

**Timing is unchanged inside a window.** The T-1 availability lag (ASS-002) is applied by
the unchanged ``BarContextFactory`` when each window runs, and the G-3 bar ordering with
next-bar-open execution (ASS-001) holds within the window exactly as in a full run. A
window's first bar is therefore lagless and its last bar unfillable, as for any run.

If a window begins inside the full-range warm-up trim, it starts at the first row the
pipeline kept; :attr:`SegmentRun.effective_start_utc` records where it really began.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import structlog

from qtros.configuration.loader import with_segment
from qtros.configuration.registry import StrategyRegistry, strategy_registry
from qtros.domain.errors import ConfigurationError
from qtros.engine.builder import RunComponents, build_run
from qtros.engine.windowing import segment_bounds_utc, slice_feature_frame

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from qtros.configuration.loader import ResolvedBacktestConfig
    from qtros.configuration.models.validation import SegmentConfig
    from qtros.domain.feature_contracts import FeatureFrame
    from qtros.engine.backtester import BacktestResult

_LOGGER: Final = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class SegmentRun:
    """One segment of a validation plan, run on its own.

    Attributes:
        segment: The segment.
        resolved: The child configuration: ``segment`` set, ``validation`` cleared.
        components: The child's run graph.
        result: The child's result.
        effective_start_utc: Timestamp of the first row actually in the window. Later
            than the nominal start when the window begins inside the warm-up trim or on a
            day with no bars.
        effective_end_utc: Timestamp of the last row actually in the window.
    """

    segment: SegmentConfig
    resolved: ResolvedBacktestConfig
    components: RunComponents
    result: BacktestResult
    effective_start_utc: datetime
    effective_end_utc: datetime


def run_segments(
    resolved: ResolvedBacktestConfig,
    feature_frame: FeatureFrame,
    *,
    registry: StrategyRegistry = strategy_registry,
    session_column: str | None = None,
) -> tuple[SegmentRun, ...]:
    """Run each segment of the configured validation plan, in plan order.

    Args:
        resolved: The parent configuration; must carry a validation plan.
        feature_frame: Features computed once over the parent's whole ``date_range``.
        registry: Strategy registry.
        session_column: Session index column in the frame, if any.

    Returns:
        One :class:`SegmentRun` per segment: in-sample, out-of-sample, then the
        walk-forward windows.

    Raises:
        ConfigurationError: If the configuration has no validation plan, or a segment
            holds fewer than two feature rows.
    """
    plan = resolved.backtest.validation
    if plan is None:
        raise ConfigurationError(
            "run_segments needs a configuration with a validation plan",
            run_label=resolved.backtest.run_label,
        )

    runs: list[SegmentRun] = []
    for segment in plan.segments():
        child = with_segment(resolved, segment)
        start_utc, end_utc = segment_bounds_utc(segment)
        window = slice_feature_frame(feature_frame, start_utc, end_utc)
        components = build_run(child, window, registry=registry, session_column=session_column)
        result = components.run()
        timestamps = window.frame.get_column("ts_utc")
        run = SegmentRun(
            segment=segment,
            resolved=child,
            components=components,
            result=result,
            effective_start_utc=timestamps[0],
            effective_end_utc=timestamps[-1],
        )
        _LOGGER.info(
            "engine.segment_run",
            label=segment.label,
            role=str(segment.role),
            run_hash=components.hashes.run_hash[:16],
            nominal_start=start_utc.isoformat(),
            effective_start=run.effective_start_utc.isoformat(),
            effective_end=run.effective_end_utc.isoformat(),
            bars=result.bars_processed,
            trades=len(result.closed_trades),
            reconciled=result.reconciliation.passed,
            halted_at_end=result.halted_at_end,
        )
        runs.append(run)
    return tuple(runs)


__all__: Sequence[str] = ("SegmentRun", "run_segments", "slice_feature_frame")
