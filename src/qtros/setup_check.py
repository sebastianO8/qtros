"""Preflight check behind ``qtros check``: is this install ready to run a backtest?

The functions here only read. They never create a warehouse, a folder or a file, and they
never print: they return frozen dataclasses that the command-line shell renders. Every
problem is reported with what was found and the exact thing to do about it, because the
reader is assumed to be new to both the code and to trading.

What is deliberately *not* done: no coverage audit and no backtest. "Ready" here means the
install is sound and the warehouse holds bars across each backtest's date range. Whether
those bars have gaps is decided by ``qtros run``, which refuses a run on unclean data.
"""

from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qtros.configuration.loader import ConfigLoader, ResolvedBacktestConfig
from qtros.configuration.models.backtest import BacktestConfig
from qtros.configuration.models.calendar import CalendarConfig
from qtros.configuration.models.features import FeatureSetConfig
from qtros.configuration.models.friction import FrictionConfig
from qtros.configuration.models.instrument import InstrumentConfig
from qtros.configuration.models.reporting import ReportingConfig
from qtros.configuration.models.risk import RiskLimitsConfig
from qtros.configuration.models.source import DataSourceConfig
from qtros.configuration.models.strategy import StrategyConfig
from qtros.data.store import WarehouseStore
from qtros.domain.enums import Timeframe
from qtros.domain.errors import QtrosError, WarehouseError
from qtros.domain.identifiers import InstrumentId
from qtros.persistence.writer import git_state

if TYPE_CHECKING:
    from qtros.configuration.models.base import QtrosConfig

MIN_PYTHON: Final[tuple[int, int]] = (3, 11)
"""Oldest supported Python (``requires-python`` in pyproject.toml)."""

EDGE_TOLERANCE: Final[timedelta] = timedelta(days=7)
"""Slack at each end of a date range: markets are closed over weekends and holidays, so
the first and last stored bar sit a few days inside a range that is still fully loaded."""

DEFAULT_WAREHOUSE: Final[Path] = Path("./data_lake/warehouse/qtros.duckdb")
DEFAULT_INPUT_ROOT: Final[Path] = Path("./data_lake/raw")

_MAX_DETAIL: Final[int] = 400

_MODELS: Final[tuple[tuple[str, str, type[QtrosConfig]], ...]] = (
    ("instrument", "instruments", InstrumentConfig),
    ("source", "sources", DataSourceConfig),
    ("strategy", "strategies", StrategyConfig),
    ("risk", "risk", RiskLimitsConfig),
    ("friction", "friction", FrictionConfig),
    ("reporting", "reporting", ReportingConfig),
    ("calendar", "calendars", CalendarConfig),
    ("features", "features", FeatureSetConfig),
)
"""Config families other than ``backtest``: (loader family, folder, model)."""


class Status(StrEnum):
    """How one check came out."""

    OK = "OK"
    WARN = "WARN"
    PROBLEM = "PROBLEM"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One line of the report.

    Attributes:
        name: What was checked, in a few words.
        status: ``OK``, ``WARN`` (works, but read this) or ``PROBLEM`` (must be fixed).
        found: What the check saw, in plain words.
        fix: What to do about it; empty when ``status`` is ``OK``.
    """

    name: str
    status: Status
    found: str
    fix: str = ""


@dataclass(frozen=True, slots=True)
class BacktestReadiness:
    """Whether one backtest can be run right now.

    Attributes:
        backtest_id: The backtest's file name without ``.yaml``.
        ready: ``True`` when ``qtros run <backtest_id>`` can start.
        reason: Why it is not ready; empty when it is.
        fix: The exact next step when it is not ready; empty when it is.
        needs_download: ``True`` when the raw files are missing, so loading comes after
            downloading.
        fair_test: ``True`` when the backtest carries a validation plan, so its result
            includes the out-of-sample and walk-forward checks.
    """

    backtest_id: str
    ready: bool
    reason: str = ""
    fix: str = ""
    needs_download: bool = False
    fair_test: bool = False


@dataclass(frozen=True, slots=True)
class SetupReport:
    """Everything ``qtros check`` found.

    Attributes:
        checks: The install, configuration, data and git checks, in display order.
        backtests: One entry per backtest found, sorted by id.
        next_step: The single most useful command or action.
    """

    checks: tuple[CheckResult, ...]
    backtests: tuple[BacktestReadiness, ...]
    next_step: str

    @property
    def has_problem(self) -> bool:
        """Return whether any check is a ``PROBLEM``."""
        return any(check.status is Status.PROBLEM for check in self.checks)

    @property
    def exit_code(self) -> int:
        """Return 0 when the install is sound and a backtest is ready, otherwise 1."""
        return 0 if not self.has_problem and any(b.ready for b in self.backtests) else 1


def _short(text: str) -> str:
    """Return ``text`` on one line, cut to a readable length."""
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= _MAX_DETAIL else one_line[: _MAX_DETAIL - 3] + "..."


def check_python(version: tuple[int, int, int] | None = None) -> CheckResult:
    """Check the Python version against the supported range.

    Args:
        version: ``(major, minor, micro)``; defaults to the running interpreter.

    Returns:
        ``OK`` on 3.11 or newer, otherwise ``PROBLEM``.
    """
    current = version or (sys.version_info[0], sys.version_info[1], sys.version_info[2])
    text = ".".join(str(part) for part in current)
    if current[:2] >= MIN_PYTHON:
        return CheckResult("Python", Status.OK, f"Python {text} (3.11 or newer is required)")
    return CheckResult(
        "Python",
        Status.PROBLEM,
        f"Python {text} is too old; QTROS needs 3.11 or newer",
        "Install Python 3.12, then recreate the environment: "
        'python3.12 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"',
    )


def check_project_folder(config_root: Path, cwd: Path) -> CheckResult:
    """Check that the config folder is where the commands expect it.

    Args:
        config_root: The config root being used.
        cwd: The current working directory, for the message.

    Returns:
        ``OK`` if ``config_root`` is a directory, otherwise ``PROBLEM``.
    """
    if config_root.is_dir():
        return CheckResult("Project folder", Status.OK, f"config folder found: {config_root}")
    return CheckResult(
        "Project folder",
        Status.PROBLEM,
        f"no config folder at {config_root.resolve()}; you are in {cwd}",
        "Move into the QTROS project folder (the one that contains config/ and README.md), "
        "for example: cd ~/qtros   then run: qtros check",
    )


def _config_files(config_root: Path, folder: str) -> list[Path]:
    """Return the YAML files directly inside one config family folder."""
    directory = config_root / folder
    return sorted(directory.glob("*.yaml")) if directory.is_dir() else []


def check_config_files(config_root: Path) -> tuple[CheckResult, ...]:
    """Load every config file and report each broken one separately.

    Args:
        config_root: An existing config root.

    Returns:
        One ``PROBLEM`` per file that fails to load, or a single ``OK`` summary.
    """
    importlib.import_module("qtros.alpha.strategies")  # registers every strategy
    loader = ConfigLoader(config_root)
    problems: list[CheckResult] = []
    loaded = 0
    for family, folder, model in _MODELS:
        for path in _config_files(config_root, folder):
            try:
                loader.load_one(family, path.stem, model)
            except QtrosError as exc:
                problems.append(_broken_file(config_root, path, exc))
            else:
                loaded += 1
    for path in _config_files(config_root, "backtest"):
        try:
            loader.load_one("backtest", path.stem, BacktestConfig)
        except QtrosError as exc:
            problems.append(_broken_file(config_root, path, exc))
        else:
            loaded += 1
    if problems:
        return tuple(problems)
    return (CheckResult("Config files", Status.OK, f"all {loaded} config files load"),)


def _broken_file(config_root: Path, path: Path, exc: QtrosError) -> CheckResult:
    """Describe one config file that failed to load."""
    try:
        shown = path.relative_to(config_root.parent)
    except ValueError:
        shown = path
    return CheckResult(
        f"Config file {shown}",
        Status.PROBLEM,
        _short(str(exc)),
        f"Open {shown} and correct the setting named above. If you have not edited it, "
        "restore the original with: git checkout -- " + str(shown),
    )


def check_raw_files(
    sources: dict[str, DataSourceConfig], input_root: Path
) -> tuple[CheckResult, ...]:
    """Check that each source's raw files are on disk.

    Args:
        sources: Source id to its config.
        input_root: The raw-data tree ``qtros ingest`` will accept files from.

    Returns:
        One result per source. Files that are simply not downloaded yet are ``WARN``:
        that is a missing ingredient, not a broken install.
    """
    results: list[CheckResult] = []
    for source_id, source in sorted(sources.items()):
        folder = source.root_path
        name = f"Raw data: {source_id}"
        if source.recursive_glob:
            files = list(folder.rglob(source.glob_pattern)) if folder.is_dir() else []
        else:
            files = list(folder.glob(source.glob_pattern)) if folder.is_dir() else []
        files = [f for f in files if f.is_file()]
        if not files:
            results.append(
                CheckResult(
                    name,
                    Status.WARN,
                    f"no files matching {source.glob_pattern} in {folder}"
                    + ("" if folder.is_dir() else " (the folder does not exist)"),
                    f"Download the data, unzip it, and put the {source.glob_pattern} files "
                    f"in {folder} (see 'Run on real data' in the README). "
                    "Skip this if you do not use this source.",
                )
            )
            continue
        if not _is_within(folder, input_root):
            results.append(
                CheckResult(
                    name,
                    Status.PROBLEM,
                    f"{len(files)} file(s) found in {folder}, but that folder is not inside "
                    f"the input root {input_root}, so 'qtros ingest' will refuse them",
                    f"Move the files under {input_root}, or pass --input-root "
                    f"{folder.parent} to qtros check and qtros ingest.",
                )
            )
            continue
        results.append(CheckResult(name, Status.OK, f"{len(files)} file(s) found in {folder}"))
    return tuple(results)


def _is_within(folder: Path, root: Path) -> bool:
    """Return whether ``folder`` is ``root`` or lies beneath it."""
    resolved = folder.resolve()
    base = root.resolve()
    return resolved == base or base in resolved.parents


def _window(start: date, end: date) -> tuple[datetime, datetime]:
    """Return the half-open UTC window a date range describes."""
    return (
        datetime.combine(start, time.min, tzinfo=UTC),
        datetime.combine(end, time.min, tzinfo=UTC),
    )


def _warehouse_failure(exc: WarehouseError, path: Path) -> CheckResult:
    """Turn an unopenable or unusable warehouse into a PROBLEM with a fix."""
    detail = str(exc.__cause__ or exc)
    if "lock" in detail.lower():
        return CheckResult(
            "Warehouse",
            Status.PROBLEM,
            f"{path} is locked by another program",
            "Close any other qtros command or notebook that is using it, then run qtros "
            "check again.",
        )
    return CheckResult(
        "Warehouse",
        Status.PROBLEM,
        f"{path} cannot be read: {_short(detail)}",
        f"The file is damaged or is not a QTROS warehouse. Move it aside with: mv {path} "
        f"{path}.bad   then rebuild it from the raw files with: qtros ingest <source id>",
    )


@dataclass(frozen=True, slots=True)
class _Need:
    """What one backtest asks of the warehouse."""

    backtest_id: str
    source_id: str
    instrument: InstrumentId
    timeframe_text: str
    start: date
    end: date
    fair_test: bool


def _judge(need: _Need, store: WarehouseStore, *, raw_present: bool) -> BacktestReadiness:
    """Decide whether the stored bars cover one backtest's needs."""
    start, end = _window(need.start, need.end)
    stored = store.window_extent(need.instrument, Timeframe(need.timeframe_text), start, end)
    wanted = f"{need.instrument} {need.timeframe_text} bars for {need.start} to {need.end}"
    load = f"qtros ingest {need.source_id}"
    if stored.row_count == 0 or stored.first_ts_utc is None or stored.last_ts_utc is None:
        return BacktestReadiness(
            need.backtest_id,
            ready=False,
            reason=f"nothing is loaded: the warehouse has no {wanted}",
            fix=load if raw_present else _download_first(need.source_id, load),
            needs_download=not raw_present,
        )
    if stored.first_ts_utc > start + EDGE_TOLERANCE or stored.last_ts_utc < end - EDGE_TOLERANCE:
        have = f"{stored.first_ts_utc:%Y-%m-%d} to {stored.last_ts_utc:%Y-%m-%d}"
        return BacktestReadiness(
            need.backtest_id,
            ready=False,
            reason=f"only part of the range is loaded: the warehouse has {have}, "
            f"the backtest needs {need.start} to {need.end}",
            fix=load if raw_present else _download_first(need.source_id, load),
            needs_download=not raw_present,
        )
    return BacktestReadiness(need.backtest_id, ready=True, fair_test=need.fair_test)


def _download_first(source_id: str, load: str) -> str:
    """Return the fix for data that is neither loaded nor downloaded."""
    return f"download the raw files for {source_id} (see the README), then run: {load}"


def check_git(repo_root: Path) -> CheckResult:
    """Warn when results would be stamped untrusted.

    Args:
        repo_root: Repository to inspect.

    Returns:
        ``OK`` on a clean tree, ``WARN`` when there are uncommitted changes or no git.
    """
    sha, dirty = git_state(repo_root)
    if sha is None:
        return CheckResult(
            "Git",
            Status.WARN,
            "this folder is not a git repository (or git is missing)",
            "Results will carry no commit stamp. Clone the repository with git if you want "
            "every result tied to an exact version of the code.",
        )
    if dirty:
        return CheckResult(
            "Git",
            Status.WARN,
            f"uncommitted changes on top of commit {sha[:7]}",
            "Results from this state are stamped untrusted, because the saved record could "
            "not be matched to an exact version of the code. Commit or undo your changes "
            "first (git status shows them).",
        )
    return CheckResult("Git", Status.OK, f"clean working tree at commit {sha[:7]}")


def run_setup_check(
    *,
    config_root: Path,
    warehouse_path: Path = DEFAULT_WAREHOUSE,
    input_root: Path = DEFAULT_INPUT_ROOT,
    repo_root: Path | None = None,
    cwd: Path | None = None,
    python_version: tuple[int, int, int] | None = None,
) -> SetupReport:
    """Inspect the install, configs, data and warehouse without changing anything.

    Args:
        config_root: Config tree root.
        warehouse_path: DuckDB file to inspect (opened read-only, never created).
        input_root: Raw-data tree ``qtros ingest`` reads from.
        repo_root: Git repository to inspect; defaults to the current directory.
        cwd: Current directory, for messages; defaults to the real one.
        python_version: Override for tests.

    Returns:
        The full report, including a per-backtest verdict and one next step.
    """
    here = cwd or Path.cwd()
    checks: list[CheckResult] = [check_python(python_version)]
    folder = check_project_folder(config_root, here)
    checks.append(folder)
    if folder.status is Status.PROBLEM:
        return SetupReport(tuple(checks), (), folder.fix)

    checks.extend(check_config_files(config_root))
    resolved, broken = _resolve_backtests(config_root)

    sources = _distinct_sources(config_root, resolved)
    raw_checks = check_raw_files(sources, input_root)
    checks.extend(raw_checks)
    raw_present = {
        source_id: result.status is Status.OK
        for source_id, result in zip(sorted(sources), raw_checks, strict=True)
    }

    warehouse_check, readiness = _check_warehouse(warehouse_path, resolved, raw_present)
    checks.append(warehouse_check)
    checks.append(check_git(repo_root or here))

    backtests = tuple(
        sorted([*readiness, *broken.values()], key=lambda item: item.backtest_id),
    )
    return SetupReport(tuple(checks), backtests, _next_step(checks, backtests))


def _resolve_backtests(
    config_root: Path,
) -> tuple[dict[str, ResolvedBacktestConfig], dict[str, BacktestReadiness]]:
    """Resolve every backtest, keeping the ones that fail instead of stopping."""
    loader = ConfigLoader(config_root)
    resolved: dict[str, ResolvedBacktestConfig] = {}
    broken: dict[str, BacktestReadiness] = {}
    for path in _config_files(config_root, "backtest"):
        try:
            resolved[path.stem] = loader.load_backtest(path.stem)
        except QtrosError as exc:
            broken[path.stem] = BacktestReadiness(
                path.stem,
                ready=False,
                reason=f"its configuration does not resolve: {_short(str(exc))}",
                fix=f"fix config/backtest/{path.name} or the file it names "
                "(see the Config file lines above)",
            )
    return resolved, broken


def _distinct_sources(
    config_root: Path, resolved: dict[str, ResolvedBacktestConfig]
) -> dict[str, DataSourceConfig]:
    """Return every source config that loads, keyed by id."""
    loader = ConfigLoader(config_root)
    sources: dict[str, DataSourceConfig] = {}
    for path in _config_files(config_root, "sources"):
        try:
            sources[path.stem] = loader.load_one("source", path.stem, DataSourceConfig)
        except QtrosError:
            continue  # already reported as a broken config file
    for item in resolved.values():
        sources.setdefault(item.source.source_id, item.source)
    return dict(sorted(sources.items()))


def _check_warehouse(
    warehouse_path: Path,
    resolved: dict[str, ResolvedBacktestConfig],
    raw_present: dict[str, bool],
) -> tuple[CheckResult, list[BacktestReadiness]]:
    """Open the warehouse read-only and judge every resolved backtest against it."""
    needs = [
        _Need(
            backtest_id=backtest_id,
            source_id=item.source.source_id,
            instrument=InstrumentId(item.instrument.instrument_id),
            timeframe_text=str(item.source.stored_timeframe),
            start=item.backtest.date_range.start,
            end=item.backtest.date_range.end,
            fair_test=item.backtest.validation is not None,
        )
        for backtest_id, item in sorted(resolved.items())
    ]
    if not warehouse_path.is_file():
        check = CheckResult(
            "Warehouse",
            Status.WARN,
            f"no warehouse yet at {warehouse_path}: no data has been loaded",
            "It is created by qtros ingest, after you have put the raw files in place.",
        )
        return check, [
            BacktestReadiness(
                need.backtest_id,
                ready=False,
                reason="nothing is loaded: there is no warehouse yet",
                fix=f"qtros ingest {need.source_id}"
                if raw_present.get(need.source_id, False)
                else _download_first(need.source_id, f"qtros ingest {need.source_id}"),
                needs_download=not raw_present.get(need.source_id, False),
            )
            for need in needs
        ]
    try:
        with WarehouseStore(warehouse_path, read_only=True) as store:
            readiness = [
                _judge(need, store, raw_present=raw_present.get(need.source_id, False))
                for need in needs
            ]
    except WarehouseError as exc:
        check = _warehouse_failure(exc, warehouse_path)
        return check, [
            BacktestReadiness(
                need.backtest_id,
                ready=False,
                reason="the warehouse cannot be read (see the Warehouse line above)",
                fix=check.fix,
            )
            for need in needs
        ]
    check = CheckResult("Warehouse", Status.OK, f"opens read-only: {warehouse_path}")
    return check, readiness


def _next_step(checks: list[CheckResult], backtests: tuple[BacktestReadiness, ...]) -> str:
    """Pick the single most useful next action.

    Among backtests that are ready, one with a validation plan comes first: it is the one
    whose result says the most about a strategy.
    """
    for check in checks:
        if check.status is Status.PROBLEM:
            return check.fix
    ready = [item for item in backtests if item.ready]
    if ready:
        chosen = next((item for item in ready if item.fair_test), ready[0])
        return f"qtros run {chosen.backtest_id}"
    loadable = [b for b in backtests if b.fix and not b.needs_download]
    if loadable:
        return loadable[0].fix
    for item in backtests:
        if item.fix:
            return item.fix
    return "Add a backtest file under config/backtest/ (see the README)."
