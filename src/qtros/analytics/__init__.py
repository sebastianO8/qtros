"""Layer 5 — metrics, concentration, attribution, and constitutional gates.

Everything here is **report-affecting** (ARCH-002 D-1): it scores a fixed ledger and
never changes which fills occurred. A stored run can be re-scored under a new reporting
config without being re-run, and the result carries the ``reporting_id`` that scored it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from qtros.analytics.attribution import AttributionReport, attribute
from qtros.analytics.concentration import ConcentrationResult, concentration
from qtros.analytics.gates import (
    WATERMARK_FAVOURABLE_FIRST,
    WATERMARK_HALTED,
    WATERMARK_SAME_BAR_CLOSE,
    WATERMARK_UNTRUSTED,
    GateCheck,
    GateReport,
    evaluate_gates,
)
from qtros.analytics.metrics import (
    DailyPoint,
    DrawdownResult,
    SharpeResult,
    TradeStatistics,
    curve_sharpe,
    daily_equity,
    drawdown,
    periodic_returns,
    sharpe_ratio,
    trade_statistics,
)
from qtros.analytics.validation import (
    SegmentScore,
    ValidationScore,
    pooled_profit_factor,
    score_validation,
    sharpe_decay_pct,
)
from qtros.domain.enums import ExecutionTiming, PathAssumption

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qtros.configuration.loader import ResolvedBacktestConfig
    from qtros.domain.timekeeping import SessionCalendar
    from qtros.engine.backtester import BacktestResult


@dataclass(frozen=True, slots=True)
class PerformanceReport:
    """Everything Layer 5 says about one run.

    Attributes:
        strategy_id: Strategy that ran.
        strategy_version: Its version.
        reporting_id: Rulebook that scored it.
        trades: Trade statistics.
        sharpe: Sharpe result with its convention.
        drawdown: Mark-to-market drawdown.
        concentration: Both concentration tests.
        attribution: PnL and friction attribution.
        gates: Gate verdicts.
        daily_points: Daily equity used for returns.
        trusted: Whether the run reconciled.
        scored_at_utc: When the scoring ran.
        validation: Per-segment scores of a validation plan, when one was run.
    """

    strategy_id: str
    strategy_version: str
    reporting_id: str
    trades: TradeStatistics
    sharpe: SharpeResult
    drawdown: DrawdownResult
    concentration: ConcentrationResult
    attribution: AttributionReport
    gates: GateReport
    daily_points: int
    trusted: bool
    scored_at_utc: datetime
    validation: ValidationScore | None = None


def watermarks_for(result: BacktestResult, resolved: ResolvedBacktestConfig) -> tuple[str, ...]:
    """Return every condition that disqualifies a run from publication."""
    marks: list[str] = []
    if not result.trusted:
        marks.append(WATERMARK_UNTRUSTED)
    execution = resolved.backtest.execution
    if execution.timing is ExecutionTiming.SAME_BAR_CLOSE:
        marks.append(WATERMARK_SAME_BAR_CLOSE)
    if execution.path_assumption is PathAssumption.FAVOURABLE_FIRST:
        marks.append(WATERMARK_FAVOURABLE_FIRST)
    if result.halted_at_end:
        marks.append(WATERMARK_HALTED)
    return tuple(marks)


def analyze(
    result: BacktestResult,
    resolved: ResolvedBacktestConfig,
    calendar: SessionCalendar,
    *,
    scored_at_utc: datetime | None = None,
    extra_watermarks: Sequence[str] = (),
    validation: ValidationScore | None = None,
) -> PerformanceReport:
    """Score a run under its reporting configuration.

    Args:
        result: The run.
        resolved: Its configuration; only ``reporting`` and ``strategy.significance``
            are read.
        calendar: For trading-day attribution.
        scored_at_utc: Override the scoring timestamp, for reproducible artifacts.
        extra_watermarks: Conditions the caller already knows disqualify the run, such
            as unclean data coverage.
        validation: Out-of-sample and walk-forward scores from
            :func:`~qtros.analytics.validation.score_validation`. When given, the two
            validation gates are evaluated and its watermarks join the report's.

    Returns:
        The report.
    """
    reporting = resolved.reporting
    stats = trade_statistics(result.trades)
    sharpe, daily_points = curve_sharpe(result.equity_curve, calendar, reporting.sharpe)
    dd = drawdown(result.equity_curve)
    conc = concentration(result.trades, reporting.concentration, calendar)
    attr = attribute(
        result.trades, result.fills, calendar, reporting.concentration.trade_period_attribution
    )
    gates = evaluate_gates(
        stats=stats,
        sharpe=sharpe,
        drawdown=dd,
        concentration=conc,
        reporting=reporting,
        significance=resolved.strategy.significance,
        watermarks=(*watermarks_for(result, resolved), *extra_watermarks),
        validation=validation,
    )
    return PerformanceReport(
        strategy_id=result.strategy_id,
        strategy_version=result.strategy_version,
        reporting_id=reporting.reporting_id,
        trades=stats,
        sharpe=sharpe,
        drawdown=dd,
        concentration=conc,
        attribution=attr,
        gates=gates,
        daily_points=daily_points,
        trusted=result.trusted,
        scored_at_utc=scored_at_utc or datetime.now(UTC),
        validation=validation,
    )


__all__ = [
    "AttributionReport",
    "ConcentrationResult",
    "DailyPoint",
    "DrawdownResult",
    "GateCheck",
    "GateReport",
    "PerformanceReport",
    "SegmentScore",
    "SharpeResult",
    "TradeStatistics",
    "ValidationScore",
    "analyze",
    "attribute",
    "concentration",
    "daily_equity",
    "drawdown",
    "evaluate_gates",
    "periodic_returns",
    "pooled_profit_factor",
    "score_validation",
    "sharpe_decay_pct",
    "sharpe_ratio",
    "trade_statistics",
    "watermarks_for",
]
