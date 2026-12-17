"""Run orchestration: warehouse → features → engine → analytics → persistence → render.

This module is the one place that joins every layer end to end, which is why it sits
above ``analytics`` and ``persistence`` in the import contract and below ``cli``. The CLI
is a thin shell over it; tests drive it directly.

Two decisions live here rather than in the layers below:

* **Coverage is a precondition, not a warning.** A run refuses to start on data with
  unexpected gaps, conflicting duplicates, or impossible bars unless the caller explicitly
  allows it — and an allowed run carries a watermark, so the number it produces cannot
  later be mistaken for a validated one.
* **Only base columns reach the feature pipeline.** The warehouse returns bookkeeping
  columns (``source_id``, ``ingested_at_utc``); the G-4 provenance check would rightly
  refuse a frame carrying unsealed columns, so they are dropped at the boundary.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Final

import structlog

from qtros.analytics import PerformanceReport, analyze, score_validation
from qtros.analytics.plain import (
    SUMMARY_FILENAME,
    PlainSummary,
    plain_summary,
    render_plain_text,
)
from qtros.analytics.render import render_report
from qtros.configuration.registry import StrategyRegistry, strategy_registry
from qtros.data.coverage import analyze_coverage
from qtros.data.fingerprint import compute_fingerprint
from qtros.data.ingestion import IngestionService, default_path_guard
from qtros.data.store import WarehouseStore
from qtros.domain.enums import IngestMode
from qtros.domain.errors import CoverageRefusedError, NoBarsStoredError
from qtros.domain.identifiers import InstrumentId, RunId
from qtros.engine.backtester import ReconciliationFailedError
from qtros.engine.builder import RunComponents, build_run, compute_features, run_from_config
from qtros.engine.segments import run_segments
from qtros.persistence.serialize import to_jsonable
from qtros.persistence.writer import RunExistsError, RunWriter, WrittenRun, git_state, run_id_for

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import polars as pl

    from qtros.analytics.validation import ValidationScore
    from qtros.configuration.loader import ResolvedBacktestConfig
    from qtros.configuration.models.source import DataSourceConfig
    from qtros.domain.data_contracts import CoverageReport, DatasetFingerprint, IngestionReport
    from qtros.domain.timekeeping import SessionCalendar
    from qtros.engine.backtester import BacktestResult
    from qtros.engine.segments import SegmentRun

_LOGGER: Final = structlog.get_logger(__name__)

BASE_INPUT_COLUMNS: Final[tuple[str, ...]] = (
    "ts_utc",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "is_synthetic",
)
"""The Layer 0 columns the feature pipeline may see. Everything else is bookkeeping."""

WATERMARK_COVERAGE: Final[str] = "data coverage not clean (gaps or anomalies allowed by operator)"


@dataclass(frozen=True, slots=True)
class LoadedBars:
    """Bars ready for the feature pipeline, with their provenance.

    Attributes:
        frame: Base columns only, ascending by timestamp.
        fingerprint: Content hash of the loaded range (Directive 10).
        coverage: Quality assessment of the range.
        accepted: Whether coverage met the source's declared policy. ``False`` only when
            the operator allowed an unacceptable range, and the run is then watermarked.
        tolerance: The source's declared missing-bar tolerance, if any.
    """

    frame: pl.DataFrame
    fingerprint: DatasetFingerprint
    coverage: CoverageReport
    accepted: bool = True
    tolerance: Decimal | None = None

    def summary(self) -> dict[str, object]:
        """Return the coverage facts written to ``coverage.json`` and the HTML report."""
        return coverage_summary(self.coverage, tolerance=self.tolerance, accepted=self.accepted)


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Everything one invocation produced.

    Attributes:
        run_id: Run identifier.
        components: The built run graph.
        result: The run.
        report: Layer 5 scoring.
        loaded: The bars and their provenance.
        written: Where artifacts landed, or ``None`` if writing was disabled.
        html: The rendered report, or ``None`` if rendering was disabled.
        validation: The validation plan's score, or ``None`` when the configuration
            carries no plan.
        segment_runs: Each segment's run, in plan order; empty without a plan.
        segments_written: Where each segment's artifacts landed, in plan order; empty
            without a plan or when writing was disabled.
        summary: The plain-language summary printed first by the CLI, shown first in
            ``report.html``, and written to ``summary.txt``.
    """

    run_id: RunId
    components: RunComponents
    result: BacktestResult
    report: PerformanceReport
    loaded: LoadedBars
    written: WrittenRun | None
    html: str | None
    validation: ValidationScore | None = None
    segment_runs: tuple[SegmentRun, ...] = ()
    segments_written: tuple[WrittenRun, ...] = field(default=())
    summary: PlainSummary | None = None


_FRACTION_DISPLAY: Final[Decimal] = Decimal("0.000001")
_LARGEST_GAPS_REPORTED: Final[int] = 20


def coverage_summary(
    coverage: CoverageReport, *, tolerance: Decimal | None, accepted: bool
) -> dict[str, object]:
    """Return a JSON-ready description of a range's coverage and the policy applied.

    Args:
        coverage: The assessment.
        tolerance: Declared missing-bar tolerance, if any.
        accepted: Whether the range met the policy.

    Returns:
        Counts, fractions as exact strings, the largest unexplained gaps, and the
        closed-market bars found. Everything the gate decided on is here, so a reader can
        check the decision without re-running it.
    """
    by_kind: dict[str, int] = {}
    for gap in coverage.gaps:
        by_kind[str(gap.kind)] = by_kind.get(str(gap.kind), 0) + 1
    largest = sorted(coverage.unexpected_gaps, key=lambda g: g.duration, reverse=True)
    return {
        "rows": coverage.row_count,
        "first_ts_utc": coverage.first_ts_utc.isoformat() if coverage.first_ts_utc else None,
        "last_ts_utc": coverage.last_ts_utc.isoformat() if coverage.last_ts_utc else None,
        "gaps_by_kind": dict(sorted(by_kind.items())),
        "unexpected_gaps": len(coverage.unexpected_gaps),
        "unexpected_missing_bars": coverage.unexpected_missing_bars,
        "missing_bar_fraction": str(coverage.missing_bar_fraction.quantize(_FRACTION_DISPLAY)),
        "max_missing_bar_fraction": str(tolerance) if tolerance is not None else None,
        "duplicates": len(coverage.duplicates),
        "ohlc_violations": len(coverage.ohlc_violations),
        "out_of_order_rows": coverage.out_of_order_rows,
        "closed_market_bars": coverage.closed_market_bars,
        "closed_market_samples": [ts.isoformat() for ts in coverage.closed_market_samples],
        "accepted_without_watermark": accepted,
        "largest_unexpected_gaps": [
            {
                "start_ts_utc": gap.start_ts_utc.isoformat(),
                "end_ts_utc": gap.end_ts_utc.isoformat(),
                "minutes": int(gap.duration.total_seconds() // 60),
                "missing_bars": gap.missing_bars,
            }
            for gap in largest[:_LARGEST_GAPS_REPORTED]
        ],
    }


def _window(resolved: ResolvedBacktestConfig) -> tuple[datetime, datetime]:
    """Return the half-open UTC window the date range describes."""
    start = datetime.combine(resolved.backtest.date_range.start, time.min, tzinfo=UTC)
    end = datetime.combine(resolved.backtest.date_range.end, time.min, tzinfo=UTC)
    return start, end


def load_bars(
    resolved: ResolvedBacktestConfig,
    *,
    warehouse_path: Path,
    calendar: SessionCalendar,
    allow_gaps: bool = False,
) -> LoadedBars:
    """Load, assess, and fingerprint the bars a run needs.

    Args:
        resolved: The flattened configuration.
        warehouse_path: DuckDB file.
        calendar: For gap attribution.
        allow_gaps: Proceed on coverage that fails the source's policy. The run is
            watermarked.

    Returns:
        The loaded bars.

    Raises:
        CoverageError: If nothing is stored for the window, or coverage fails the policy
            and was not explicitly allowed. The policy: no duplicates, impossible bars, or
            out-of-order rows ever; unexplained gaps only within the source's declared
            ``max_missing_bar_fraction`` (none, if undeclared).
    """
    instrument_id = InstrumentId(resolved.instrument.instrument_id)
    timeframe = resolved.source.stored_timeframe
    start, end = _window(resolved)

    with WarehouseStore(warehouse_path, read_only=True) as store:
        frame = store.query_bars(
            instrument_id=instrument_id, timeframe=timeframe, start_utc=start, end_utc=end
        )
    if frame.height == 0:
        raise NoBarsStoredError(
            "no bars stored for the requested window; ingest the source first",
            instrument_id=str(instrument_id),
            timeframe=str(timeframe),
            start=start.isoformat(),
            end=end.isoformat(),
            warehouse=str(warehouse_path),
        )

    coverage = analyze_coverage(
        frame, instrument_id=instrument_id, timeframe=timeframe, calendar=calendar
    )
    tolerance: Decimal | None = resolved.source.max_missing_bar_fraction
    gaps_acceptable: bool = not coverage.unexpected_gaps or (
        tolerance is not None and coverage.missing_bar_fraction <= tolerance
    )
    accepted: bool = gaps_acceptable and not coverage.has_structural_problems
    detail: dict[str, object] = {
        "unexpected_gaps": len(coverage.unexpected_gaps),
        "missing_bar_fraction": str(coverage.missing_bar_fraction.quantize(_FRACTION_DISPLAY)),
        "max_missing_bar_fraction": str(tolerance) if tolerance is not None else "none",
        "duplicates": len(coverage.duplicates),
        "ohlc_violations": len(coverage.ohlc_violations),
        "out_of_order_rows": coverage.out_of_order_rows,
    }
    if not accepted:
        if not allow_gaps:
            raise CoverageRefusedError(
                "stored bars do not meet coverage requirements; re-run with gaps allowed "
                "to proceed under a watermark",
                **detail,
            )
        _LOGGER.warning("workflow.coverage_unclean_allowed", **detail)
    elif coverage.unexpected_gaps:
        # Within the declared tolerance: accepted without a watermark, but never silently.
        _LOGGER.warning("workflow.coverage_gaps_within_tolerance", **detail)
    if coverage.closed_market_bars:
        _LOGGER.warning(
            "workflow.closed_market_bars",
            count=coverage.closed_market_bars,
            first=[ts.isoformat() for ts in coverage.closed_market_samples[:5]],
            note="bars stamped while the calendar says closed: check time zone and holidays",
        )

    fingerprint = compute_fingerprint(frame, instrument_id=instrument_id, timeframe=timeframe)
    _LOGGER.info(
        "workflow.bars_loaded",
        rows=frame.height,
        first=str(coverage.first_ts_utc),
        last=str(coverage.last_ts_utc),
        fingerprint=fingerprint.short_hash,
        accepted=accepted,
    )
    return LoadedBars(
        frame=frame.select(BASE_INPUT_COLUMNS),
        fingerprint=fingerprint,
        coverage=coverage,
        accepted=accepted,
        tolerance=tolerance,
    )


SEGMENTS_DIRECTORY: Final[str] = "segments"
"""Sub-directory of a validation run's directory holding one child run per segment."""


def validation_document(
    resolved: ResolvedBacktestConfig,
    score: ValidationScore,
    runs: Sequence[SegmentRun],
    segment_ids: Sequence[RunId],
    *,
    parent_run_id: RunId,
) -> dict[str, object]:
    """Return the JSON-ready body of ``validation.json``.

    Args:
        resolved: The parent configuration; must carry a validation plan.
        score: The scored plan.
        runs: The segment runs, in plan order.
        segment_ids: Each segment's child run id, in the same order.
        parent_run_id: The parent run's identifier.

    Returns:
        The plan, one entry per segment, both gate metrics with the reason either is
        undefined, and the validation watermarks. Decimals are exact strings.
    """
    scores = (score.in_sample, score.out_of_sample, *score.walk_forward)
    segments: list[dict[str, object]] = []
    for seg_score, run, child_id in zip(scores, runs, segment_ids, strict=True):
        segments.append(
            {
                "label": seg_score.label,
                "role": to_jsonable(seg_score.role),
                "start": seg_score.start.isoformat(),
                "end": seg_score.end.isoformat(),
                "effective_start_utc": to_jsonable(seg_score.effective_start_utc),
                "effective_end_utc": to_jsonable(seg_score.effective_end_utc),
                "child_run_id": str(child_id),
                "child_run_hash": seg_score.child_run_hash,
                "bars_processed": run.result.bars_processed,
                "trade_count": seg_score.trades.trade_count,
                "net_pnl": to_jsonable(seg_score.trades.net_pnl),
                "profit_factor": to_jsonable(seg_score.trades.profit_factor),
                "sharpe": to_jsonable(seg_score.sharpe.sharpe),
                "sharpe_reason": seg_score.sharpe.reason,
                "reconciled": run.result.reconciliation.passed,
                "halted_at_end": run.result.halted_at_end,
                "open_at_end": seg_score.open_at_end,
                "thin": seg_score.thin,
                "overlaps_development": seg_score.overlaps_development,
            }
        )
    return {
        "parent_run_id": str(parent_run_id),
        "plan": to_jsonable(resolved.backtest.validation),
        "segments": segments,
        "sharpe_decay_pct": to_jsonable(score.sharpe_decay_pct),
        "sharpe_decay_reason": score.decay_reason,
        "wfo_profit_factor": to_jsonable(score.wfo_profit_factor),
        "wfo_reason": score.wfo_reason,
        "wfo_trade_count": score.wfo_trade_count,
        "watermarks": list(score.watermarks),
    }


def execute(
    resolved: ResolvedBacktestConfig,
    *,
    warehouse_path: Path,
    results_root: Path,
    repo_root: Path | None = None,
    write: bool = True,
    render: bool = True,
    allow_gaps: bool = False,
    run_at_utc: datetime | None = None,
    registry: StrategyRegistry = strategy_registry,
    run_command: str | None = None,
) -> RunOutcome:
    """Run a backtest end to end from the warehouse.

    Args:
        resolved: The flattened configuration.
        warehouse_path: DuckDB file.
        results_root: Where the run directory is written.
        repo_root: Repository to stamp the git revision from; ``None`` skips the lookup.
        write: Persist artifacts.
        render: Render ``report.html``.
        allow_gaps: Proceed on coverage that fails the source's policy, under a watermark.
        run_at_utc: Override the run timestamp for reproducible identifiers.
        registry: Strategy registry.
        run_command: The exact command that reruns this backtest, quoted in the
            summary's next steps.

    Returns:
        The outcome.

    Raises:
        RunExistsError: If this exact run was already saved today. Checked before the work
            starts, so a repeat does not cost a full run first.
    """
    run_at = run_at_utc or datetime.now(UTC)
    if write:
        planned = run_id_for(resolved.strategy.experiment_id, resolved.hashes(), run_at)
        if (results_root / planned).exists():
            raise RunExistsError(
                "run directory already exists; run artifacts are immutable",
                run_id=str(planned),
                directory=str(results_root / planned),
            )
    calendar = resolved.calendar.to_calendar(
        rollover_time_local=resolved.instrument.rollover_time_local,
        rollover_tz=resolved.instrument.rollover_tz,
    )
    loaded = load_bars(
        resolved, warehouse_path=warehouse_path, calendar=calendar, allow_gaps=allow_gaps
    )
    extra = (WATERMARK_COVERAGE,) if not loaded.accepted else ()
    coverage = loaded.summary()
    plan = resolved.backtest.validation

    segment_runs: tuple[SegmentRun, ...] = ()
    validation: ValidationScore | None = None
    if plan is None:
        components, result = run_from_config(resolved, loaded.frame, registry=registry)
    else:
        # One feature frame over the whole range; the parent runs on all of it and every
        # segment is cut from the same frame (see qtros.engine.segments).
        feature_frame = compute_features(resolved, loaded.frame)
        components = build_run(resolved, feature_frame, registry=registry)
        result = components.run()
        segment_runs = run_segments(resolved, feature_frame, registry=registry)
        for segment_run in segment_runs:
            if not segment_run.result.trusted:  # the backtester raises first; belt and braces
                raise ReconciliationFailedError(
                    "a validation segment did not reconcile; the whole run is untrusted",
                    segment=segment_run.segment.label,
                )
        validation = score_validation(segment_runs, resolved, components.calendar)
    report = analyze(
        result,
        resolved,
        components.calendar,
        scored_at_utc=run_at,
        extra_watermarks=extra,
        validation=validation,
    )
    run_id = run_id_for(resolved.strategy.experiment_id, components.hashes, run_at)
    # Looked up once, before anything is rendered, and handed to the writer: the summary
    # and report.html then describe exactly the git state the manifest records.
    git = git_state(repo_root) if repo_root is not None else (None, None)

    def _summarize(
        run_report: PerformanceReport,
        run_result: BacktestResult,
        run_resolved: ResolvedBacktestConfig,
    ) -> PlainSummary:
        return plain_summary(
            run_report,
            run_result,
            run_resolved,
            code_dirty=git[1],
            coverage_accepted=loaded.accepted,
            run_command=run_command,
        )

    def _render(
        run_report: PerformanceReport,
        run_result: BacktestResult,
        run_components: RunComponents,
        rendered_id: RunId,
        summary: PlainSummary,
    ) -> str:
        return render_report(
            run_report,
            run_result,
            run_id=str(rendered_id),
            hashes={
                "run_hash": run_components.hashes.run_hash,
                "report_hash": run_components.hashes.report_hash,
                "config_hash": run_components.hashes.config_hash,
            },
            coverage=coverage,
            summary=summary,
        )

    summary = _summarize(report, result, resolved)
    html: str | None = _render(report, result, components, run_id, summary) if render else None

    # Everything is computed before anything is written: a failure in scoring or
    # rendering a segment leaves no half-written run directory behind.
    segment_ids: tuple[RunId, ...] = tuple(
        run_id_for(r.resolved.strategy.experiment_id, r.components.hashes, run_at)
        for r in segment_runs
    )
    segment_reports: tuple[PerformanceReport, ...] = tuple(
        analyze(
            r.result,
            r.resolved,
            r.components.calendar,
            scored_at_utc=run_at,
            extra_watermarks=extra,
        )
        for r in segment_runs
    )
    segment_summaries: tuple[PlainSummary, ...] = tuple(
        _summarize(rep, r.result, r.resolved)
        for rep, r in zip(segment_reports, segment_runs, strict=True)
    )
    segment_html: tuple[str | None, ...] = tuple(
        _render(rep, r.result, r.components, rid, s) if render else None
        for rep, r, rid, s in zip(
            segment_reports, segment_runs, segment_ids, segment_summaries, strict=True
        )
    )
    extra_files: dict[str, str] = {
        SUMMARY_FILENAME: render_plain_text(summary),
        "coverage.json": json.dumps(coverage, indent=2, sort_keys=True) + "\n",
        **({"report.html": html} if html is not None else {}),
    }
    if validation is not None:
        document = validation_document(
            resolved, validation, segment_runs, segment_ids, parent_run_id=run_id
        )
        extra_files["validation.json"] = json.dumps(document, indent=2, sort_keys=True) + "\n"

    written: WrittenRun | None = None
    segments_written: list[WrittenRun] = []
    if write:
        written = RunWriter(results_root, repo_root=repo_root).write(
            components,
            result,
            report,
            dataset_fingerprint=loaded.fingerprint,
            run_at_utc=run_at,
            lookup_git=repo_root is not None,
            extra_text_files=extra_files,
            git=git,
        )
        if segment_runs:
            child_writer = RunWriter(written.directory / SEGMENTS_DIRECTORY, repo_root=repo_root)
            for seg_run, seg_report, seg_html, seg_summary in zip(
                segment_runs, segment_reports, segment_html, segment_summaries, strict=True
            ):
                segments_written.append(
                    child_writer.write(
                        seg_run.components,
                        seg_run.result,
                        seg_report,
                        dataset_fingerprint=loaded.fingerprint,
                        run_at_utc=run_at,
                        lookup_git=repo_root is not None,
                        git=git,
                        extra_text_files={
                            SUMMARY_FILENAME: render_plain_text(seg_summary),
                            "coverage.json": extra_files["coverage.json"],
                            **({"report.html": seg_html} if seg_html is not None else {}),
                        },
                    )
                )

    _LOGGER.info(
        "workflow.run_complete",
        run_id=str(run_id),
        trades=report.trades.trade_count,
        overall=str(report.gates.overall),
        publishable=report.gates.publishable,
        written=str(written.directory) if written else None,
        segments=len(segment_runs),
    )
    return RunOutcome(
        run_id=run_id,
        components=components,
        result=result,
        report=report,
        loaded=loaded,
        written=written,
        html=html,
        validation=validation,
        segment_runs=segment_runs,
        segments_written=tuple(segments_written),
        summary=summary,
    )


def ingest_source(
    source: DataSourceConfig,
    *,
    warehouse_path: Path,
    input_root: Path,
    results_root: Path,
    mode: IngestMode = IngestMode.APPEND_ONLY,
) -> IngestionReport:
    """Register and ingest one configured source into the warehouse.

    Args:
        source: The source configuration.
        warehouse_path: DuckDB file; created if missing.
        input_root: Raw data tree the source must live under.
        results_root: Forbidden as an input (Cycle 1 self-ingestion guard).
        mode: Write semantics.

    Returns:
        The ingestion report.
    """
    guard = default_path_guard(
        input_root=input_root, results_root=results_root, warehouse_path=warehouse_path
    )
    warehouse_path.parent.mkdir(parents=True, exist_ok=True)
    with WarehouseStore(warehouse_path) as store:
        store.initialize_schema()
        service = IngestionService(store, guard)
        handle = service.register_source(source.to_spec())
        return service.ingest(handle, mode=mode)


__all__ = [
    "BASE_INPUT_COLUMNS",
    "SEGMENTS_DIRECTORY",
    "LoadedBars",
    "RunOutcome",
    "execute",
    "ingest_source",
    "load_bars",
    "validation_document",
]
