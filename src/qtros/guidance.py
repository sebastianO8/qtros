"""Beginner guidance for command-line errors (used only by :mod:`qtros.cli`).

The lower layers raise :class:`~qtros.domain.errors.QtrosError` subclasses carrying
structured context; tests and logs depend on that and it is left alone. This module turns
such an error into three lines for a person who does not know the code:

* ``error:`` what went wrong, in a plain sentence;
* ``what to do:`` the next step, as an exact command or an exact edit;
* ``detail:`` the original technical message, so nothing is lost for debugging.

Matching is on the exception *type* and its *context*, never on message text. Suggestions
come from :mod:`difflib` and are only ever offered, never acted on: a typo never runs a
different backtest. An error this module does not recognise keeps its original one-line
form plus a pointer to ``qtros check``.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Final

from qtros.configuration.loader import CONFIG_FAMILIES
from qtros.configuration.registry import StrategyRegistryError
from qtros.domain.errors import (
    ConfigFileNotFoundError,
    ConfigRootNotFoundError,
    ConfigSyntaxError,
    ConfigValidationError,
    CoverageRefusedError,
    NoBarsStoredError,
    NoSourceFilesError,
    QtrosError,
    RegistryRefusedError,
    SourceFolderMissingError,
    SourceFormatError,
    SourceParseError,
    StrategyConfigNotFoundError,
    UsageError,
    WarehouseOpenError,
)
from qtros.persistence.writer import RunExistsError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

LOG_LEVELS: Final[tuple[str, ...]] = ("DEBUG", "INFO", "WARNING", "ERROR")
LOG_FORMATS: Final[tuple[str, ...]] = ("console", "json")

_UNKNOWN_TODO: Final[str] = "Run `qtros check` to look for setup problems."

_FAMILY_NAMES: Final[Mapping[str, str]] = {
    "backtest": "backtest",
    "instrument": "instrument",
    "source": "data source",
    "strategy": "strategy",
    "risk": "risk-limits",
    "friction": "trading-cost",
    "reporting": "reporting",
    "calendar": "market-hours",
    "features": "feature-set",
}


@dataclass(slots=True)
class GuidanceContext:
    """What the CLI knows about the command that failed.

    Attributes:
        command: The command name (``run``, ``validate``, ``ingest``, ...).
        target: The backtest or source the user named, as typed.
        config_root: The config folder in use, for listing what is available.
        source_id: The data source the command needs, once known.
    """

    command: str = ""
    target: str = ""
    config_root: Path | None = None
    source_id: str | None = None


@dataclass(frozen=True, slots=True)
class Explanation:
    """A plain-language reading of one error.

    Attributes:
        what: One sentence saying what went wrong.
        todo: The next step(s); more than one line when there is a sequence to follow.
    """

    what: str
    todo: tuple[str, ...]


def check_log_options(level: str, log_format: str) -> None:
    """Refuse an unknown ``--log-level`` or ``--log-format`` before logging is configured.

    Args:
        level: The ``--log-level`` value.
        log_format: The ``--log-format`` value.

    Raises:
        UsageError: If either is not one of the accepted values.
    """
    if level not in LOG_LEVELS:
        raise UsageError("unknown log level", option="--log-level", value=level, valid=LOG_LEVELS)
    if log_format not in LOG_FORMATS:
        raise UsageError(
            "unknown log format", option="--log-format", value=log_format, valid=LOG_FORMATS
        )


def render_error(exc: QtrosError, ctx: GuidanceContext) -> list[str]:
    """Return the lines to print for an error.

    Args:
        exc: The error raised by the system.
        ctx: What the CLI knows about the failing command.

    Returns:
        ``error:``, ``what to do:`` and (for recognised errors) ``detail:`` lines, in that
        order. Continuation lines of a multi-step ``what to do`` are indented.
    """
    explanation = explain(exc, ctx)
    if explanation is None:
        return [f"error: {exc}", f"what to do: {_UNKNOWN_TODO}"]
    first, *rest = explanation.todo
    lines = [f"error: {explanation.what}", f"what to do: {first}"]
    lines.extend(f"            {line}" for line in rest)
    lines.append(f"detail: {exc}")
    return lines


def explain(exc: QtrosError, ctx: GuidanceContext) -> Explanation | None:
    """Explain an error in plain language, or return ``None`` if it is not recognised.

    Args:
        exc: The error raised by the system.
        ctx: What the CLI knows about the failing command.

    Returns:
        The explanation, or ``None``.
    """
    for kind, handler in _HANDLERS:
        if isinstance(exc, kind):
            return handler(exc, ctx)
    return None


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------


def _text(exc: QtrosError, key: str, default: str = "") -> str:
    """Return one context value as text."""
    value = exc.context.get(key, default)
    return default if value is None else str(value)


def _names(exc: QtrosError, key: str) -> list[str]:
    """Return one context value as a list of names."""
    value = exc.context.get(key)
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return []


def _close(word: str, options: Iterable[str], limit: int = 3) -> list[str]:
    """Return the options that look like ``word``: near misses first, then prefixes."""
    pool = list(options)
    found = difflib.get_close_matches(word, pool, n=limit, cutoff=0.6)
    for option in pool:
        if option not in found and word and (option.startswith(word) or word.startswith(option)):
            found.append(option)
    return found[:limit]


def _quoted(names: Sequence[str]) -> str:
    """Join names for a sentence."""
    return ", ".join(names)


def _list_dir(config_root: Path | None, family: str) -> list[str]:
    """List the ids that exist in one config family under the config root."""
    if config_root is None:
        return []
    directory = config_root / CONFIG_FAMILIES[family]
    return sorted(p.stem for p in directory.glob("*.yaml")) if directory.is_dir() else []


def _ingest_hint(ctx: GuidanceContext) -> str:
    """Return the exact ingest command, or a template plus the sources that exist."""
    if ctx.source_id:
        return f"qtros ingest {ctx.source_id}"
    sources = _list_dir(ctx.config_root or Path("config"), "source")
    suffix = f" (sources you can load: {_quoted(sources)})" if sources else ""
    return f"qtros ingest <source id>{suffix}"


# --------------------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------------------


def _config_root_missing(exc: ConfigRootNotFoundError, ctx: GuidanceContext) -> Explanation:
    """Explain a missing config folder (usually the wrong working folder)."""
    root = Path(_text(exc, "root"))
    where = root.resolve()
    if ctx.config_root is not None and ctx.config_root != Path("config"):
        return Explanation(
            f"The config folder {where} does not exist.",
            (
                "Check the path you gave to --config-root. It must be the folder that "
                "contains backtest/, sources/ and the other settings folders.",
            ),
        )
    return Explanation(
        f"There is no folder called `{root}` here (looking in {Path.cwd()}), so this does "
        "not look like the QTROS project folder.",
        (
            "Use `cd` to go into the QTROS project folder (the one that contains the "
            f"`{root}` folder), then run the command again. If the config lives somewhere "
            "else, pass its location with --config-root <folder>.",
        ),
    )


def _file_not_found(exc: ConfigFileNotFoundError, ctx: GuidanceContext) -> Explanation:
    """Explain a missing settings file: a typo in a name, or a bad reference inside one."""
    path = _text(exc, "path")
    family = _text(exc, "family")
    identifier = _text(exc, "identifier")
    available = _names(exc, "available")
    setting = _text(exc, "setting")
    origin = _text(exc, "origin")
    kind = _FAMILY_NAMES.get(family, "settings")
    folder = Path(path).parent

    if not family:
        return Explanation(
            f"The settings file {path} does not exist.",
            ("Check the file name, and that you are in the QTROS project folder.",),
        )
    close = _close(identifier, available)
    have = (
        f"The {kind} files that exist are: {_quoted(available)}."
        if available
        else f"There are no {kind} files in {folder}."
    )
    guess = f"Closest match: {_quoted(close)}. " if close else ""

    if setting:
        return Explanation(
            f'{origin} sets {setting} to "{identifier}", but there is no file {path}.',
            (
                f"Open {origin} and change {setting} to a name that exists. {guess}{have}",
                f"Or create {path} if you meant to add a new {kind} file.",
            ),
        )
    if family == "backtest":
        asked = f"{identifier}.yaml" if Path(ctx.target).suffix in {".yaml", ".yml"} else identifier
        command = ctx.command if ctx.command in {"run", "validate"} else "run"
        steps = [f"Check the spelling. {have}"]
        if close:
            steps.append(f"If you meant {close[0]}, run: qtros {command} {close[0]}")
        steps.append("`qtros check` lists which backtests are ready to run.")
        return Explanation(
            f'There is no backtest called "{asked}" (looked for {path}).', tuple(steps)
        )
    if family == "source":
        steps = [f"Check the spelling. {have}"]
        if close:
            steps.append(f"If you meant {close[0]}, run: qtros ingest {close[0]}")
        return Explanation(f'There is no data source called "{identifier}".', tuple(steps))
    return Explanation(
        f'There is no {kind} file called "{identifier}" (looked for {path}).',
        (f"Check the spelling. {have}",),
    )


def _yaml_syntax(exc: ConfigSyntaxError, _ctx: GuidanceContext) -> Explanation:
    """Explain broken YAML, showing the line the parser stopped at."""
    path = _text(exc, "path")
    line = exc.context.get("line")
    column = exc.context.get("column")
    problem = _text(exc, "problem")
    if not isinstance(line, int):
        return Explanation(
            f"{path} is not valid YAML, so it could not be read.",
            (f"Open {path} and look for a missing quote, bracket or colon.",),
        )
    shown = ""
    try:
        text = Path(path).read_text(encoding="utf-8").splitlines()
        if 0 < line <= len(text):
            above = f'line {line - 1}: "{text[line - 2].strip()}", ' if line > 1 else ""
            shown = f' It reads {above}line {line}: "{text[line - 1].strip()}".'
    except OSError:
        pass
    reason = f" ({problem})" if problem else ""
    return Explanation(
        f"{path} is not valid YAML{reason}: the problem is at line {line}, column {column}.",
        (
            f"Open {path} at line {line} and fix it.{shown} Usual causes are a missing "
            "quote or bracket, or tab characters (YAML wants spaces). The real slip is "
            "often on the line just above.",
        ),
    )


def _validation(exc: ConfigValidationError, _ctx: GuidanceContext) -> Explanation:
    """Explain schema failures: unknown keys, unquoted decimals, bad dates, missing keys."""
    path = _text(exc, "path")
    raw = exc.context.get("errors")
    errors = [e for e in raw if isinstance(e, dict)] if isinstance(raw, list) else []
    missing = {str(e.get("loc")) for e in errors if e.get("type") == "missing"}
    for entry in errors:  # a misspelt key explains the "missing" setting it was meant to be
        if entry.get("type") == "extra_forbidden":
            loc = str(entry.get("loc", ""))
            parent = loc.rpartition(".")[0]
            valid = [str(v) for v in entry.get("valid_keys", []) if isinstance(v, str)]
            close = _close(loc.rsplit(".", 1)[-1], valid, limit=1)
            if close:
                missing.discard(f"{parent}.{close[0]}" if parent else close[0])
    sentences: list[str] = []
    steps: list[str] = []
    for entry in errors:
        loc = str(entry.get("loc", ""))
        kind = entry.get("type")
        cause = entry.get("cause")
        if cause == "FloatInputError":
            value = str(entry.get("input", "")).strip("'\"")
            sentences.append(f"`{loc}` is written as a plain number ({value}).")
            steps.append(
                f'In {path}, put quotes around the value of `{loc}`, for example {loc}: "{value}". '
                "Money and rates are kept exact, which a plain number cannot be."
            )
        elif cause == "DateOrderError":
            sentences.append(f"`{loc}` ends on or before the day it starts.")
            steps.append(
                f"In {path}, make `{loc}.end` a later date than `{loc}.start` (the end date "
                "is the first day not included)."
            )
        elif kind == "extra_forbidden":
            key = loc.rsplit(".", 1)[-1]
            parent = loc.rpartition(".")[0]
            valid = [str(v) for v in entry.get("valid_keys", []) if isinstance(v, str)]
            close = _close(key, valid, limit=1)
            sentences.append(f"`{loc}` is not a setting QTROS knows.")
            if close:
                steps.append(f"In {path}, rename `{key}` to `{close[0]}`.")
            else:
                known = f" The settings allowed here are: {_quoted(valid)}." if valid else ""
                steps.append(f"In {path}, remove `{key}` or check its spelling.{known}")
        elif kind == "missing":
            if loc not in missing:
                continue  # explained by a misspelt key
            sentences.append(f"`{loc}` is missing.")
            steps.append(f"In {path}, add a value for `{loc}`.")
        else:
            sentences.append(f"`{loc}`: {entry.get('msg', 'invalid value')}.")
            steps.append(f"In {path}, fix the value of `{loc}`.")
    if not sentences:
        return Explanation(
            f"{path} does not match the settings QTROS expects.",
            (f"Open {path} and compare it with a working file in the same folder.",),
        )
    count = len(sentences)
    head = f"{path} has a problem: " if count == 1 else f"{path} has {count} problems: "
    return Explanation(head + " ".join(sentences[:3]), tuple(steps[:5]))


def _strategy_missing(exc: StrategyConfigNotFoundError, _ctx: GuidanceContext) -> Explanation:
    """Explain a backtest naming a strategy no config file defines."""
    wanted = _text(exc, "strategy_id")
    version = _text(exc, "strategy_version")
    available = _names(exc, "available")
    where = _text(exc, "searched")
    if wanted in available:
        return Explanation(
            f'No strategy file in {where} has strategy "{wanted}" at version {version}.',
            (
                f"Make strategy_version in the backtest's strategy_ref match the "
                f"strategy_version inside the {wanted} file in {where}.",
            ),
        )
    close = _close(wanted, available)
    guess = f"Closest match: {_quoted(close)}. " if close else ""
    known = (
        f"The strategies defined are: {_quoted(available)}."
        if available
        else f"No strategy files were found in {where}."
    )
    return Explanation(
        f'No strategy called "{wanted}" is defined in {where}.',
        (f"Change strategy_ref.strategy_id in the backtest file. {guess}{known}",),
    )


def _strategy_unregistered(exc: StrategyRegistryError, _ctx: GuidanceContext) -> Explanation | None:
    """Explain a strategy id or version the code does not provide."""
    wanted = _text(exc, "strategy_id")
    known = _names(exc, "known")
    versions = _names(exc, "available")
    if versions:
        return Explanation(
            f'Strategy "{wanted}" exists, but not at version {_text(exc, "requested")}.',
            (f"Use one of the versions that exist: {_quoted(versions)}.",),
        )
    if known:
        close = _close(wanted, known)
        guess = f"Closest match: {_quoted(close)}. " if close else ""
        return Explanation(
            f'There is no strategy called "{wanted}" in the code.',
            (
                f"Change strategy_id in the backtest file. {guess}"
                f"Known strategies: {_quoted(known)}.",
            ),
        )
    return None


def _usage(exc: UsageError, _ctx: GuidanceContext) -> Explanation:
    """Explain a bad option value."""
    option = _text(exc, "option")
    value = _text(exc, "value")
    valid = _names(exc, "valid")
    same = [v for v in valid if v.lower() == value.lower()]
    hint = f" Did you mean {same[0]}?" if same else ""
    return Explanation(
        f'"{value}" is not a valid value for {option}.',
        (f"Use one of: {_quoted(valid)}, for example {option} {valid[0]}.{hint}",),
    )


# --------------------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------------------


def _warehouse_open(exc: WarehouseOpenError, ctx: GuidanceContext) -> Explanation:
    """Explain a warehouse that cannot be opened: missing, locked or damaged."""
    path = _text(exc, "path")
    reason = _text(exc, "reason")
    if reason == "missing":
        return Explanation(
            f"There is no warehouse file at {path}, so no data has been loaded yet.",
            (
                "Run `qtros check` to see what is missing.",
                f"Then put the raw files in place and load them with: {_ingest_hint(ctx)}",
            ),
        )
    if reason == "locked":
        return Explanation(
            f"{path} is locked by another program.",
            (
                "Close any other qtros command or notebook that is using it, then run "
                "the command again.",
            ),
        )
    return Explanation(
        f"{path} cannot be read: the file is damaged or is not a QTROS warehouse.",
        (
            f"Move it aside with: mv {path} {path}.bad",
            f"Then rebuild it from the raw files with: {_ingest_hint(ctx)}",
        ),
    )


def _no_bars(exc: NoBarsStoredError, ctx: GuidanceContext) -> Explanation:
    """Explain a window with no stored bars."""
    instrument = _text(exc, "instrument_id")
    timeframe = _text(exc, "timeframe")
    start = _text(exc, "start")[:10]
    end = _text(exc, "end")[:10]
    return Explanation(
        f"The warehouse holds no {instrument} {timeframe} bars between {start} and {end}.",
        (
            "Run `qtros check` to see what data is loaded and which backtests it covers.",
            f"If the data is not loaded yet, load it with: {_ingest_hint(ctx)}",
            "If it is loaded, the backtest's date_range is outside it: pick a backtest "
            "that `qtros check` lists as ready.",
        ),
    )


def _coverage_refused(exc: CoverageRefusedError, ctx: GuidanceContext) -> Explanation:
    """Explain a coverage refusal and name the flag that overrides it."""
    problems: list[str] = []
    try:
        fraction = Decimal(_text(exc, "missing_bar_fraction", "0"))
        pct = f"{fraction * 100:.1f}% of the expected bars are missing"
    except InvalidOperation:
        pct = ""
    gaps = _text(exc, "unexpected_gaps", "0")
    if gaps != "0":
        problems.append(f"{gaps} unexplained gap(s) ({pct})" if pct else f"{gaps} gap(s)")
    for key, label in (
        ("duplicates", "duplicate bar(s)"),
        ("ohlc_violations", "impossible bar(s)"),
        ("out_of_order_rows", "out-of-order row(s)"),
    ):
        count = _text(exc, key, "0")
        if count != "0":
            problems.append(f"{count} {label}")
    found = "; ".join(problems) if problems else "gaps or defects"
    target = ctx.target or "<backtest>"
    return Explanation(
        f"The stored data is too incomplete to trust: {found}.",
        (
            "If some raw files are missing, add them and run `qtros ingest` again. If they are "
            "all loaded, the gaps are in the vendor's own files.",
            f"To run anyway, add the --allow-gaps flag to the same command: "
            f"qtros run {target} --allow-gaps",
            "A run made that way is marked as not publishable (it carries a watermark), "
            "so it cannot count as evidence for a strategy.",
        ),
    )


def _source_folder_missing(exc: SourceFolderMissingError, _ctx: GuidanceContext) -> Explanation:
    """Explain a raw-data folder that does not exist."""
    root = _text(exc, "root_path")
    source = _text(exc, "source_id")
    return Explanation(
        f"The raw-data folder for {source} does not exist: {root}",
        (
            f"Create it and put the downloaded files in it: mkdir -p {root}",
            "If the files are in a .zip, unzip it first. `qtros check` shows what each "
            "source expects.",
        ),
    )


def _no_source_files(exc: NoSourceFilesError, _ctx: GuidanceContext) -> Explanation:
    """Explain a raw-data folder with no matching files, noting a .zip if one is there."""
    root = _text(exc, "root_path")
    pattern = _text(exc, "glob_pattern")
    zips = exc.context.get("zip_files")
    if isinstance(zips, int) and zips > 0:
        return Explanation(
            f"{root} holds {zips} .zip file(s) but no {pattern} files: QTROS reads the "
            "unzipped files.",
            (f"Unzip the .zip file(s) so the {pattern} files sit directly in {root}.",),
        )
    return Explanation(
        f"There are no files matching {pattern} in {root}.",
        (
            f"Download the data, unzip it, and put the {pattern} files in {root}. "
            "`qtros check` shows what each source expects.",
        ),
    )


def _wrong_format(exc: SourceFormatError | SourceParseError, ctx: GuidanceContext) -> Explanation:
    """Explain a raw file that is not in the layout the source's config describes."""
    path = _text(exc, "path")
    source_id = ctx.source_id or ctx.target
    expected = _describe_source_format(ctx, source_id)
    return Explanation(
        f"The file {path} is not in the format this data source expects.",
        (
            expected,
            "Download the file again from the vendor, in that exact format, and unzip it.",
        ),
    )


def _describe_source_format(ctx: GuidanceContext, source_id: str) -> str:
    """Describe the file layout a source's config expects, in plain words."""
    from qtros.configuration.loader import ConfigLoader
    from qtros.configuration.models.source import DataSourceConfig

    try:
        source = ConfigLoader(ctx.config_root or Path("config")).load_one(
            "source", source_id, DataSourceConfig
        )
    except QtrosError:
        return "Check the source's settings file in config/sources/ for the layout it expects."
    separator = f"separated by `{source.csv_separator}`"
    header = "with a header row" if source.has_header else "with no header row"
    cols = source.columns
    present = [
        name
        for name, column in (
            ("time", cols.timestamp),
            ("open", cols.open),
            ("high", cols.high),
            ("low", cols.low),
            ("close", cols.close),
            ("volume", cols.volume),
        )
        if column
    ]
    return (
        f"Source {source.source_id} expects {source.file_format} files {separator}, {header}, "
        f"with {len(present)} values per line in this order: {', '.join(present)}; the time "
        f"looks like {source.timestamp_format}. The comments at the top of "
        f"config/sources/{source.source_id}.yaml say which vendor download this is."
    )


def _registry_refused(exc: RegistryRefusedError, _ctx: GuidanceContext) -> Explanation:
    """Explain why the registry was not rebuilt."""
    runs = _text(exc, "recorded_runs")
    registry = _text(exc, "registry")
    root = _text(exc, "results_root")
    return Explanation(
        f"No saved runs were found in {root}, but {registry} lists {runs}. Rebuilding now "
        "would replace it with an empty list, so nothing was changed.",
        (
            "You are probably in the wrong folder. Use `cd` to go into the QTROS project "
            "folder (the one that has the results folder), then run `qtros registry` again.",
            "If the results were deleted on purpose, delete the registry files too, then "
            "run `qtros registry`.",
        ),
    )


def _run_exists(exc: RunExistsError, _ctx: GuidanceContext) -> Explanation:
    """Point at the saved result of an identical run."""
    directory = _text(exc, "directory")
    return Explanation(
        f"This exact test was already run and saved today, in {directory}. Saved results are "
        "never overwritten.",
        (
            f"To see the result, open {directory}/summary.txt or {directory}/report.html.",
            "To run it again without saving, add `--no-write` to the same command.",
            "If you changed the strategy's .py file since then, raise its version number in "
            "that file, its config/strategies file and the backtest file. Then the new result "
            "is saved separately.",
            "To replace the saved result (for example, it was UNTRUSTED because your work was "
            f"not saved in git), delete the folder {directory} yourself, then run again.",
        ),
    )


_Handler = Callable[..., "Explanation | None"]

# Order matters: subclasses before their parents.
_HANDLERS: Final[tuple[tuple[type[QtrosError], _Handler], ...]] = (
    (ConfigRootNotFoundError, _config_root_missing),
    (ConfigFileNotFoundError, _file_not_found),
    (ConfigSyntaxError, _yaml_syntax),
    (ConfigValidationError, _validation),
    (StrategyConfigNotFoundError, _strategy_missing),
    (StrategyRegistryError, _strategy_unregistered),
    (UsageError, _usage),
    (WarehouseOpenError, _warehouse_open),
    (NoBarsStoredError, _no_bars),
    (CoverageRefusedError, _coverage_refused),
    (SourceFolderMissingError, _source_folder_missing),
    (NoSourceFilesError, _no_source_files),
    (SourceFormatError, _wrong_format),
    (SourceParseError, _wrong_format),
    (RegistryRefusedError, _registry_refused),
    (RunExistsError, _run_exists),
)


def dropped_runs_warning(count: int, results_root: Path) -> str:
    """Return the warning for a registry rebuild that dropped runs.

    Args:
        count: Runs the old registry listed that the results folder no longer holds.
        results_root: The results folder that was scanned.

    Returns:
        One plain sentence.
    """
    noun = "run" if count == 1 else "runs"
    return (
        f"warning: the old registry listed {count} {noun} that {results_root} no longer "
        "has, so the rebuilt registry leaves them out. If that is not what you expected, "
        "restore the old docs/registry files from git before doing anything else."
    )
