"""Thin command-line shell over :mod:`qtros.workflow` (ARCH-002 §2.1).

Nothing here computes anything. Each command resolves configuration, calls one workflow
function, and prints a summary. Errors raised deliberately by the system
(:class:`~qtros.domain.errors.QtrosError`) are reported in one line and exit non-zero;
anything else is a bug and is allowed to traceback.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Final

import typer

from qtros.configuration.loader import ConfigLoader, ResolvedBacktestConfig
from qtros.configuration.models.source import DataSourceConfig
from qtros.domain.enums import IngestMode
from qtros.domain.errors import QtrosError
from qtros.guidance import GuidanceContext, check_log_options, dropped_runs_warning, render_error
from qtros.logging_setup import configure_logging

if TYPE_CHECKING:
    from qtros.analytics import PerformanceReport
    from qtros.workflow import RunOutcome

app: Final = typer.Typer(
    name="qtros",
    help="Quantitative Trading Research OS - Phase 1 backtesting.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)

DEFAULT_CONFIG_ROOT: Final[Path] = Path("config")


def _resolve_target(target: str, config_root: Path | None) -> tuple[Path, str]:
    """Turn a backtest identifier or YAML path into ``(config_root, backtest_id)``.

    Accepts ``phase1_mvp``, ``config/backtest/phase1_mvp.yaml``, or any ``*.yaml`` path
    whose parent is a ``backtest/`` directory under a config root.
    """
    candidate = Path(target)
    if candidate.suffix in {".yaml", ".yml"} or candidate.is_file():
        root = (
            candidate.parent.parent
            if candidate.parent.name == "backtest"
            else (config_root or candidate.parent)
        )
        return root, candidate.stem
    return config_root or DEFAULT_CONFIG_ROOT, target


def _load(target: str, config_root: Path | None) -> ResolvedBacktestConfig:
    """Resolve a backtest, importing the strategy library so registrations exist."""
    import qtros.alpha.strategies  # noqa: F401 - registers every strategy

    root, backtest_id = _resolve_target(target, config_root)
    return ConfigLoader(root).load_backtest(backtest_id)


def _fail(exc: QtrosError, ctx: GuidanceContext | None = None) -> None:
    """Report a deliberate system error (what happened, what to do) and exit non-zero."""
    for line in render_error(exc, ctx or GuidanceContext()):
        typer.secho(line, err=True, fg=typer.colors.RED if line.startswith("error:") else None)
    raise typer.Exit(code=1)


def _progress(message: str) -> None:
    """Tell a person watching a terminal that work has started; say nothing to a pipe."""
    if sys.stderr.isatty():
        typer.echo(message, err=True)


def _data_line(outcome: RunOutcome) -> str:
    """Return the data-quality facts of the run's bars on one line."""
    coverage = outcome.loaded.coverage
    tolerance = outcome.loaded.tolerance
    limit = f" (limit {tolerance:.1%})" if tolerance is not None else ""
    return (
        f"{coverage.missing_bar_fraction:.1%} of bars missing{limit}"
        f"   {coverage.closed_market_bars} bars while the market was closed"
    )


def _setup_logging(level: str, log_format: str) -> None:
    """Validate the log options, then configure logging (before anything can log)."""
    check_log_options(level, log_format)
    configure_logging(level, log_format)


ConfigRoot = Annotated[
    Path | None, typer.Option("--config-root", help="Config tree root (default: ./config).")
]
LogLevel = Annotated[str, typer.Option("--log-level", help="DEBUG, INFO, WARNING, ERROR.")]
LogFormat = Annotated[str, typer.Option("--log-format", help="console or json.")]


@app.command()
def validate(
    target: Annotated[str, typer.Argument(help="Backtest id or path to its YAML.")],
    config_root: ConfigRoot = None,
    log_level: LogLevel = "WARNING",
    log_format: LogFormat = "console",
) -> None:
    """Resolve a backtest composition and print its Directive 10 hashes."""
    ctx = GuidanceContext("validate", target, config_root or DEFAULT_CONFIG_ROOT)
    try:
        _setup_logging(log_level, log_format)
        resolved = _load(target, config_root)
    except QtrosError as exc:
        _fail(exc, ctx)
        return
    hashes = resolved.hashes()
    typer.echo(f"backtest      {resolved.backtest.run_label}")
    source = resolved.source
    interval = (
        f"{source.timeframe} -> {source.stored_timeframe} at ingestion"
        if source.aggregate_to is not None
        else str(source.timeframe)
    )
    typer.echo(f"instrument    {resolved.instrument.instrument_id} ({interval})")
    typer.echo(
        f"strategy      {resolved.strategy.strategy_id} {resolved.strategy.strategy_version}"
    )
    transforms = ", ".join(t.transform for t in resolved.features.transforms)
    typer.echo(f"features      {resolved.features.feature_set_id}: {transforms}")
    typer.echo(
        f"risk          {resolved.risk.risk_limits_id}   friction {resolved.friction.friction_id}"
        f"   reporting {resolved.reporting.reporting_id}"
    )
    typer.echo(f"run_hash      {hashes.run_hash}")
    typer.echo(f"report_hash   {hashes.report_hash}")
    typer.echo(f"config_hash   {hashes.config_hash}")


def _gate_line(report: PerformanceReport, name: str) -> str:
    """Return ``"value (VERDICT)"`` for the named gate check."""
    check = next(c for c in report.gates.checks if c.name == name)
    value = check.observed if check.observed is not None else "n/a"
    return f"{value} ({check.verdict})"


def _echo_validation(outcome: RunOutcome) -> None:
    """Print the validation summary lines when the run carried a validation plan."""
    validation = outcome.validation
    if validation is None:
        return
    typer.echo(
        f"segments      {len(outcome.segment_runs)} run, {len(outcome.segments_written)} written"
    )
    typer.echo(f"oos decay %   {_gate_line(outcome.report, 'oos_sharpe_decay_max_pct')}")
    typer.echo(f"wfo pf        {_gate_line(outcome.report, 'wfo_min_profit_factor')}")
    # Validation watermarks are already in the report's, printed with the others below.


@app.command()
def run(
    target: Annotated[str, typer.Argument(help="Backtest id or path to its YAML.")],
    config_root: ConfigRoot = None,
    warehouse: Annotated[
        Path | None,
        typer.Option("--warehouse", help="DuckDB file (default: backtest paths.warehouse)."),
    ] = None,
    results_root: Annotated[
        Path | None,
        typer.Option("--results-root", help="Results tree (default: backtest paths.results_root)."),
    ] = None,
    no_write: Annotated[
        bool, typer.Option("--no-write", help="Run and score without writing artifacts.")
    ] = False,
    no_render: Annotated[bool, typer.Option("--no-render", help="Skip report.html.")] = False,
    allow_gaps: Annotated[
        bool, typer.Option("--allow-gaps", help="Proceed on unclean coverage, under a watermark.")
    ] = False,
    repo_root: Annotated[
        Path | None, typer.Option("--repo-root", help="Git repository to stamp (default: cwd).")
    ] = None,
    log_level: LogLevel = "ERROR",
    log_format: LogFormat = "console",
) -> None:
    """Run a backtest end to end against ingested data and write results/{run_id}/."""
    ctx = GuidanceContext("run", target, config_root or DEFAULT_CONFIG_ROOT)
    try:
        # Logging first: loading the strategies logs at DEBUG while it imports them.
        _setup_logging(log_level, log_format)
        from qtros.workflow import execute  # imports the strategies: after logging is set

        resolved = _load(target, config_root)
        ctx.source_id = resolved.source.source_id
        _progress(f"Running {resolved.backtest.run_label}. This can take a minute or two.")
        outcome = execute(
            resolved,
            warehouse_path=warehouse or resolved.backtest.paths.warehouse,
            results_root=results_root or resolved.backtest.paths.results_root,
            repo_root=repo_root or Path.cwd(),
            write=not no_write,
            render=not no_render,
            allow_gaps=allow_gaps,
            run_command=f"qtros run {target}",
        )
    except QtrosError as exc:
        _fail(exc, ctx)
        return

    if outcome.summary is not None:
        from qtros.analytics.plain import render_plain_text

        typer.echo(render_plain_text(outcome.summary))
    report = outcome.report
    typer.echo(f"run_id        {outcome.run_id}")
    sharpe = report.sharpe.sharpe if report.sharpe.sharpe is not None else "n/a"
    # Without a manifest, apply the manifest's rule: a dirty tree is untrusted.
    dirty = outcome.summary is not None and outcome.summary.code_dirty is True
    trusted = outcome.written.manifest.trusted if outcome.written else report.trusted and not dirty
    typer.echo(
        f"bars          {outcome.result.bars_processed}   fills {len(outcome.result.fills)}"
        f"   trades {report.trades.trade_count}"
    )
    typer.echo(f"data          {_data_line(outcome)}")
    typer.echo(
        f"net_pnl       {report.trades.net_pnl}   max_dd {report.drawdown.max_drawdown_pct}%"
        f"   sharpe {sharpe}"
    )
    typer.echo(f"reconciled    {outcome.result.reconciliation.passed}   trusted {trusted}")
    typer.echo(f"gates         {report.gates.overall}   publishable {report.gates.publishable}")
    _echo_validation(outcome)
    for mark in report.gates.watermarks:
        typer.secho(f"watermark     {mark}", fg=typer.colors.YELLOW)
    if outcome.written is not None:
        typer.echo(f"written       {outcome.written.directory}")


@app.command()
def ingest(
    source_id: Annotated[str, typer.Argument(help="Source id under config/sources/.")],
    config_root: ConfigRoot = None,
    warehouse: Annotated[Path, typer.Option("--warehouse")] = Path(
        "./data_lake/warehouse/qtros.duckdb"
    ),
    input_root: Annotated[Path, typer.Option("--input-root")] = Path("./data_lake/raw"),
    results_root: Annotated[Path, typer.Option("--results-root")] = Path("./results"),
    mode: Annotated[
        IngestMode, typer.Option("--mode", help="APPEND_ONLY, REPLACE_RANGE, or DRY_RUN.")
    ] = IngestMode.APPEND_ONLY,
    log_level: LogLevel = "WARNING",
    log_format: LogFormat = "console",
) -> None:
    """Register and ingest a configured raw source into the warehouse."""
    ctx = GuidanceContext("ingest", source_id, config_root or DEFAULT_CONFIG_ROOT, source_id)
    try:
        _setup_logging(log_level, log_format)
        from qtros.workflow import ingest_source  # imports the strategies: after logging is set

        source = ConfigLoader(config_root or DEFAULT_CONFIG_ROOT).load_one(
            "source", source_id, DataSourceConfig
        )
        _progress(f"Loading {source_id}. This can take a minute.")
        report = ingest_source(
            source,
            warehouse_path=warehouse,
            input_root=input_root,
            results_root=results_root,
            mode=mode,
        )
    except QtrosError as exc:
        _fail(exc, ctx)
        return
    typer.echo(f"source        {report.source_id}   mode {report.mode}")
    typer.echo(
        f"files         {len(report.files_processed)}   rows read {report.rows_read}"
        f"   written {report.rows_written}"
    )
    typer.echo(
        f"skipped       {report.rows_skipped_duplicate}   rejected {report.rows_rejected}"
        f"   deleted {report.rows_deleted}"
    )
    typer.echo(f"range         {report.first_ts_utc} -> {report.last_ts_utc}")


@app.command()
def check(
    config_root: ConfigRoot = None,
    warehouse: Annotated[
        Path, typer.Option("--warehouse", help="DuckDB file to inspect (read-only).")
    ] = Path("./data_lake/warehouse/qtros.duckdb"),
    input_root: Annotated[Path, typer.Option("--input-root")] = Path("./data_lake/raw"),
) -> None:
    """Check that the install, configs and data are ready, and say how to fix what is not."""
    from qtros.setup_check import Status, run_setup_check

    configure_logging("WARNING", "console")
    report = run_setup_check(
        config_root=config_root or DEFAULT_CONFIG_ROOT,
        warehouse_path=warehouse,
        input_root=input_root,
    )
    colours = {
        Status.OK: typer.colors.GREEN,
        Status.WARN: typer.colors.YELLOW,
        Status.PROBLEM: typer.colors.RED,
    }
    for item in report.checks:
        typer.secho(f"[{item.status:<7}] {item.name}: {item.found}", fg=colours[item.status])
        if item.fix:
            typer.echo(f"          fix: {item.fix}")
    if report.backtests:
        typer.echo("")
        typer.echo("Backtests")
        for entry in report.backtests:
            if entry.ready:
                typer.secho(f"  Ready to run      {entry.backtest_id}", fg=typer.colors.GREEN)
            else:
                typer.secho(
                    f"  Not ready         {entry.backtest_id}, because {entry.reason}",
                    fg=typer.colors.RED,
                )
    typer.echo("")
    typer.echo(f"Next step: {report.next_step}")
    raise typer.Exit(code=report.exit_code)


@app.command()
def registry(
    results_root: Annotated[Path, typer.Option("--results-root")] = Path("./results"),
    output: Annotated[Path, typer.Option("--output", help="Markdown destination.")] = Path(
        "docs/registry.md"
    ),
    decisions: Annotated[
        Path, typer.Option("--decisions", help="Hand-authored decisions YAML.")
    ] = Path("config/registry/decisions.yaml"),
    log_level: LogLevel = "WARNING",
    log_format: LogFormat = "console",
) -> None:
    """Rebuild the derived strategy registry from results/."""
    from qtros.persistence.registry import export_registry

    try:
        _setup_logging(log_level, log_format)
        exported = export_registry(results_root, output, decisions_path=decisions)
    except QtrosError as exc:
        _fail(exc)
        return
    if exported.dropped_run_ids:
        typer.secho(
            dropped_runs_warning(len(exported.dropped_run_ids), results_root),
            err=True,
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"runs          {len(exported.entries)}")
    typer.echo(f"markdown      {exported.markdown_path}")
    typer.echo(f"json          {exported.json_path}")


@app.command()
def compare(
    runs: Annotated[
        list[str] | None,
        typer.Argument(help="Two or more runs: a run id, the last 8 characters of one, or a path."),
    ] = None,
    results_root: Annotated[Path, typer.Option("--results-root", help="Results tree.")] = Path(
        "./results"
    ),
) -> None:
    """Show saved runs side by side and warn when they are not a fair comparison."""
    from qtros.persistence.compare import (
        compare_runs,
        list_runs,
        load_runs,
        render_comparison,
        render_listing,
    )

    try:
        if not runs:
            typer.echo(render_listing(list_runs(results_root), results_root))
            return
        typer.echo(render_comparison(compare_runs(load_runs(runs, results_root))))
    except QtrosError as exc:
        _fail(exc)


@app.command("new-strategy")
def new_strategy(
    name: Annotated[str, typer.Argument(help="snake_case name, e.g. my_idea.")],
    project_root: Annotated[
        Path, typer.Option("--project-root", help="QTROS folder (default: current folder).")
    ] = Path(),
) -> None:
    """Create a small working example strategy, its configs and tests, to edit into your own."""
    from qtros.scaffold import TEACHING_NOTICE, ScaffoldError, create_strategy

    try:
        result = create_strategy(name, project_root)
    except ScaffoldError as exc:  # its message already says what to do
        typer.secho(f"error: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc
    except QtrosError as exc:
        _fail(exc)
        return
    typer.echo(f"Created strategy '{result.name}'.")
    typer.secho(TEACHING_NOTICE, fg=typer.colors.YELLOW)
    typer.echo("")
    width = max(len(f.path.as_posix()) for f in result.files)
    for item in result.files:
        typer.echo(f"  {item.action:<8} {item.path.as_posix():<{width}}  {item.purpose}")
    typer.echo("")
    typer.echo("Next:")
    labels = (
        "check the configs fit together",
        "run the example's tests",
        "backtest it on your AUD/JPY data",
    )
    command_width = max(len(command) for command in result.next_commands)
    for number, (command, label) in enumerate(zip(result.next_commands, labels, strict=True), 1):
        typer.echo(f"  {number}. {command:<{command_width}}  {label}")
    typer.echo("")
    typer.echo(
        "Before a run you want to keep, save your files: git add -A, then "
        'git commit -m "Add my strategy". Otherwise the result is stamped untrusted.'
    )


def main() -> None:
    """Console-script entry point."""
    app()


if __name__ == "__main__":
    main()
