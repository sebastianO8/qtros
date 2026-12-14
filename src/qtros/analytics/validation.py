"""Scoring a validation plan: out-of-sample Sharpe decay and walk-forward profit factor.

Each segment of a plan runs as its own fresh backtest (:mod:`qtros.engine.segments`).
This module scores those runs with exactly the formulas a full run is scored with —
:func:`~qtros.analytics.metrics.trade_statistics` and
:func:`~qtros.analytics.metrics.curve_sharpe` under the same reporting convention — and
derives the two figures the constitution gates on:

* **Sharpe decay**, ``(SR_IS - SR_OOS) / SR_IS * 100``. Defined only when the in-sample
  Sharpe is positive: with nothing to decay from, a percentage is meaningless. A negative
  decay (out-of-sample better) is a valid value.
* **Pooled walk-forward profit factor**, total gross profit over total gross loss across
  every window. Pooling, rather than averaging per-window ratios, weights each window by
  what it actually earned and lost, and a window with no trades contributes nothing to
  either sum rather than an undefined ratio.

An out-of-sample period is only out of sample if the strategy was not designed on it.
That is checked against ``strategy.development_period``; a result that cannot show it is
watermarked, never silently trusted.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from qtros.analytics.metrics import (
    HUNDRED,
    ZERO,
    SharpeResult,
    TradeStatistics,
    curve_sharpe,
    quantize_metric,
    trade_statistics,
)
from qtros.domain.enums import SegmentRole

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date, datetime
    from decimal import Decimal

    from qtros.configuration.loader import ResolvedBacktestConfig
    from qtros.configuration.models.daterange import DateRangeConfig
    from qtros.domain.timekeeping import SessionCalendar
    from qtros.engine.segments import SegmentRun

WATERMARK_OOS_OVERLAPS_DEVELOPMENT: Final[str] = (
    "out-of-sample period overlaps the strategy's development period"
)
WATERMARK_DEVELOPMENT_UNDECLARED: Final[str] = (
    "strategy development period not declared; out-of-sample status unverified"
)


@dataclass(frozen=True, slots=True)
class SegmentScore:
    """One segment's statistics.

    Attributes:
        label: Segment label (``in_sample``, ``out_of_sample``, ``wf_01``...).
        role: What the segment is used for.
        start: Nominal first date included.
        end: Nominal first date excluded.
        effective_start_utc: First bar actually in the window.
        effective_end_utc: Last bar actually in the window.
        child_run_hash: Run hash of the segment's own configuration.
        trades: Trade statistics over the segment's closed trades.
        sharpe: Sharpe over the segment's own equity curve.
        open_at_end: Whether a position was open when the segment ended.
        thin: Whether the segment closed fewer than ``min_segment_trades`` trades.
        overlaps_development: Whether ``[start, end)`` overlaps the strategy's declared
            development period; ``None`` when none is declared.
    """

    label: str
    role: SegmentRole
    start: date
    end: date
    effective_start_utc: datetime
    effective_end_utc: datetime
    child_run_hash: str
    trades: TradeStatistics
    sharpe: SharpeResult
    open_at_end: bool
    thin: bool
    overlaps_development: bool | None


@dataclass(frozen=True, slots=True)
class ValidationScore:
    """Everything the two validation gates need.

    Attributes:
        in_sample: The in-sample segment.
        out_of_sample: The out-of-sample segment.
        walk_forward: The walk-forward windows, in order.
        sharpe_decay_pct: Out-of-sample Sharpe decay, or ``None`` when undefined.
        decay_reason: Why the decay is undefined, when it is.
        wfo_profit_factor: Pooled walk-forward profit factor, or ``None``.
        wfo_reason: Why the pooled profit factor is undefined, when it is.
        wfo_trade_count: Closed trades across every walk-forward window.
        min_segment_trades: The plan's per-segment trade floor.
        watermarks: Conditions that disqualify the result from publication.
    """

    in_sample: SegmentScore
    out_of_sample: SegmentScore
    walk_forward: tuple[SegmentScore, ...]
    sharpe_decay_pct: Decimal | None
    decay_reason: str
    wfo_profit_factor: Decimal | None
    wfo_reason: str
    wfo_trade_count: int
    min_segment_trades: int
    watermarks: tuple[str, ...]


def sharpe_decay_pct(
    in_sample: Decimal | None, out_of_sample: Decimal | None
) -> tuple[Decimal | None, str]:
    """Return the percentage by which the out-of-sample Sharpe fell short of in-sample.

    Args:
        in_sample: In-sample Sharpe, or ``None`` when undefined.
        out_of_sample: Out-of-sample Sharpe, or ``None`` when undefined.

    Returns:
        ``(decay, "")`` with ``decay = (in_sample - out_of_sample) / in_sample * 100`` at
        metric precision, or ``(None, reason)`` when it is undefined.
    """
    if in_sample is None:
        return None, "in-sample Sharpe undefined"
    if in_sample <= ZERO:
        return None, "in-sample Sharpe not positive: nothing to decay from"
    if out_of_sample is None:
        return None, "out-of-sample Sharpe undefined"
    return quantize_metric((in_sample - out_of_sample) / in_sample * HUNDRED), ""


def pooled_profit_factor(stats: Sequence[TradeStatistics]) -> tuple[Decimal | None, str]:
    """Return total gross profit over total gross loss across windows.

    Args:
        stats: One entry per window; a window with no trades contributes zero to both.

    Returns:
        ``(factor, "")`` at metric precision, or ``(None, reason)`` when undefined.
    """
    if not stats:
        return None, "no walk-forward windows"
    gross_profit = sum((s.gross_profit for s in stats), ZERO)
    gross_loss = sum((s.gross_loss for s in stats), ZERO)
    if gross_loss <= ZERO:
        return None, "no losing trades in any window"
    return quantize_metric(gross_profit / gross_loss), ""


def _overlaps(start: date, end: date, period: DateRangeConfig) -> bool:
    """Return whether half-open ``[start, end)`` overlaps half-open ``period``."""
    return start < period.end and period.start < end


def score_validation(
    runs: Sequence[SegmentRun],
    resolved: ResolvedBacktestConfig,
    calendar: SessionCalendar,
) -> ValidationScore:
    """Score every segment of a validation plan.

    Args:
        runs: The segment runs from :func:`~qtros.engine.segments.run_segments`:
            exactly one in-sample, exactly one out-of-sample, then walk-forward windows.
        resolved: The parent configuration. ``reporting``, ``strategy``, and
            ``backtest.validation`` are read.
        calendar: For the trading-day boundary of daily returns.

    Returns:
        The validation score.

    Raises:
        ValueError: If the parent has no validation plan, or ``runs`` does not hold
            exactly one in-sample and one out-of-sample segment.
    """
    plan = resolved.backtest.validation
    if plan is None:
        raise ValueError("score_validation needs the parent configuration's validation plan")
    floor = plan.min_segment_trades
    development = resolved.strategy.development_period
    convention = resolved.reporting.sharpe

    scores: list[SegmentScore] = []
    for run in runs:
        segment = run.segment
        stats = trade_statistics(run.result.trades)
        sharpe, _ = curve_sharpe(run.result.equity_curve, calendar, convention)
        scores.append(
            SegmentScore(
                label=segment.label,
                role=segment.role,
                start=segment.start,
                end=segment.end,
                effective_start_utc=run.effective_start_utc,
                effective_end_utc=run.effective_end_utc,
                child_run_hash=run.components.hashes.run_hash,
                trades=stats,
                sharpe=sharpe,
                open_at_end=stats.open_at_end,
                thin=stats.trade_count < floor,
                overlaps_development=(
                    None
                    if development is None
                    else _overlaps(segment.start, segment.end, development)
                ),
            )
        )

    in_sample = [s for s in scores if s.role is SegmentRole.IN_SAMPLE]
    out_of_sample = [s for s in scores if s.role is SegmentRole.OUT_OF_SAMPLE]
    walk_forward = tuple(s for s in scores if s.role is SegmentRole.WALK_FORWARD)
    if len(in_sample) != 1 or len(out_of_sample) != 1:
        raise ValueError(
            "score_validation needs exactly one in-sample and one out-of-sample segment, "
            f"got {len(in_sample)} and {len(out_of_sample)}"
        )
    is_score, oos_score = in_sample[0], out_of_sample[0]

    decay, decay_reason = sharpe_decay_pct(is_score.sharpe.sharpe, oos_score.sharpe.sharpe)
    is_sharpe = is_score.sharpe.sharpe
    if is_sharpe is None:
        decay_reason = f"{decay_reason}: {is_score.sharpe.reason}"
    elif decay is None and is_sharpe > ZERO:  # positive in-sample: the OOS side is undefined
        decay_reason = f"{decay_reason}: {oos_score.sharpe.reason}"

    pf, pf_reason = pooled_profit_factor([s.trades for s in walk_forward])

    if development is None:
        watermarks: tuple[str, ...] = (WATERMARK_DEVELOPMENT_UNDECLARED,)
    elif any(s.overlaps_development for s in (oos_score, *walk_forward)):
        watermarks = (WATERMARK_OOS_OVERLAPS_DEVELOPMENT,)
    else:
        watermarks = ()

    return ValidationScore(
        in_sample=is_score,
        out_of_sample=oos_score,
        walk_forward=walk_forward,
        sharpe_decay_pct=decay,
        decay_reason=decay_reason,
        wfo_profit_factor=pf,
        wfo_reason=pf_reason,
        wfo_trade_count=sum(s.trades.trade_count for s in walk_forward),
        min_segment_trades=floor,
        watermarks=watermarks,
    )


__all__: Sequence[str] = (
    "WATERMARK_DEVELOPMENT_UNDECLARED",
    "WATERMARK_OOS_OVERLAPS_DEVELOPMENT",
    "SegmentScore",
    "ValidationScore",
    "pooled_profit_factor",
    "score_validation",
    "sharpe_decay_pct",
)
