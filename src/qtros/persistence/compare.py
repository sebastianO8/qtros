"""Side-by-side comparison of saved runs, with fairness warnings (``qtros compare``).

Read-only: this module opens the files inside run directories and writes nothing. A
comparison is only meaningful when the runs were tested the same way, so alongside the
numbers it reports every difference that could make the numbers misleading. It never
names a winner: that is a judgement for the owner, and one period of data cannot make it.

Older run directories lack newer files and fields. Anything missing reads as ``None``
and prints as ``n/a``, never as zero. A directory that cannot be read at all raises
:class:`CompareError` with a message saying which file is the problem.
"""

from __future__ import annotations

import json
import textwrap
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import yaml

from qtros.domain.errors import QtrosError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

NOT_AVAILABLE: Final = "n/a"
TERMINAL_WIDTH: Final = 100
LABEL_WIDTH: Final = 24
SMALL_TRADE_COUNT: Final = 30
TRADE_COUNT_RATIO: Final = 3
MAX_LISTED_SETTINGS: Final = 6
SHORT_ID_LENGTH: Final = 8

_CONFIG_NAME: Final = "config_resolved.yaml"
_HALT_KINDS: Final = ("DRAWDOWN_HALT",)
_IGNORED_KEYS: Final = frozenset({"schema_version"})
_CHEAP_SECTIONS: Final = ("risk", "friction", "reporting")
_EXPECTED_TO_DIFFER: Final = ("backtest.run_label",)

_VERDICT_NOTES: Final[Mapping[str, str]] = {
    "INSUFFICIENT_SAMPLE": "too few trades (or too little data) to judge the result",
    "FAIL": "at least one check failed",
    "PASS": "every check that was run passed. Look at the two fair-testing rows (OOS and "
    "walk-forward): if they were not run, the result is not proven",
}


class CompareError(QtrosError):
    """A run could not be found, chosen unambiguously, or read."""


@dataclass(frozen=True, slots=True)
class RunListing:
    """One saved run, for the "available runs" list.

    Attributes:
        run_id: Directory name.
        strategy: Strategy and version, or ``n/a`` when the manifest is unreadable.
        trade_count: Closed trades, or ``None``.
        damaged: Whether the directory could not be read.
    """

    run_id: str
    strategy: str
    trade_count: int | None
    damaged: bool


@dataclass(frozen=True, slots=True)
class RunSummary:
    """Everything the comparison needs from one run directory.

    Attributes:
        run_id: The run id.
        strategy_id: Strategy.
        strategy_version: Version.
        run_hash: Digest of the run-affecting settings.
        data_hash: Content hash of the price data, or ``None``.
        instrument: Instrument id, or ``None``.
        bar_size: Bar size such as ``M5``, or ``None``.
        date_start: First day tested, or ``None``.
        date_end: End of the tested range (exclusive), or ``None``.
        trade_count: Closed trades, or ``None``.
        net_pnl: Net result in money, or ``None``.
        starting_cash: Starting money, or ``None``.
        max_drawdown_pct: Biggest fall in percent, or ``None``.
        max_drawdown: Biggest fall in money, or ``None``.
        winners: Winning trades, or ``None``.
        profit_factor: Total won divided by total lost, or ``None``.
        sharpe: Sharpe ratio, or ``None``.
        overall: Overall verdict, or ``None``.
        trusted: Manifest trust flag, or ``None``.
        watermarks: Recorded reasons the result is not publishable.
        data_warning: Whether the price data had a recorded problem.
        stopped_early: Whether a risk limit halted the run; ``None`` when unknown.
        stopped_at: When it halted, if known.
        oos_decay: Out-of-sample Sharpe drop result as text, or ``None`` if not run.
        wfo_profit_factor: Walk-forward profit factor result as text, or ``None``.
        development_start: Start of the period the strategy was designed on, if declared.
        development_end: End of that period (exclusive), if declared.
        settings: Flattened configuration sections, ``dotted.key -> text``; ``None`` when
            the run has no ``config_resolved.yaml``.
        missing_files: Optional files this directory lacks.
    """

    run_id: str
    strategy_id: str
    strategy_version: str
    run_hash: str
    data_hash: str | None
    instrument: str | None
    bar_size: str | None
    date_start: str | None
    date_end: str | None
    trade_count: int | None
    net_pnl: Decimal | None
    starting_cash: Decimal | None
    max_drawdown_pct: Decimal | None
    max_drawdown: Decimal | None
    winners: int | None
    profit_factor: Decimal | None
    sharpe: Decimal | None
    overall: str | None
    trusted: bool | None
    watermarks: tuple[str, ...]
    data_warning: bool
    stopped_early: bool | None
    stopped_at: str | None
    oos_decay: str | None
    wfo_profit_factor: str | None
    development_start: str | None
    development_end: str | None
    settings: Mapping[str, str] | None
    missing_files: tuple[str, ...]

    @property
    def strategy(self) -> str:
        """Return ``"id version"``."""
        return f"{self.strategy_id} {self.strategy_version}"

    @property
    def net_pct(self) -> Decimal | None:
        """Return the net result as a percent of starting money."""
        if self.net_pnl is None or not self.starting_cash:
            return None
        return self.net_pnl / self.starting_cash * 100


@dataclass(frozen=True, slots=True)
class Comparison:
    """Two or more runs plus what makes the comparison unfair.

    Attributes:
        runs: The runs, in the order given.
        warnings: Differences that can make the numbers misleading.
        notes: Things that could not be checked, or other context.
        verdict: The closing guidance, never a winner.
    """

    runs: tuple[RunSummary, ...]
    warnings: tuple[str, ...]
    notes: tuple[str, ...]
    verdict: str


# --------------------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------------------


def _damaged(directory: Path, filename: str, problem: str) -> CompareError:
    return CompareError(
        f"run directory {directory.name} is damaged: {filename} {problem}. "
        "It cannot be compared. Re-run the backtest or remove that directory."
    )


def _read_json(directory: Path, filename: str, *, required: bool) -> Mapping[str, Any] | None:
    path = directory / filename
    if not path.is_file():
        if required:
            raise _damaged(directory, filename, "is missing")
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _damaged(directory, filename, f"cannot be read ({type(exc).__name__})") from exc
    if filename == "risk_events.json" and isinstance(payload, list):
        return {"events": payload}
    if not isinstance(payload, dict):
        raise _damaged(directory, filename, "is not a JSON object")
    result: Mapping[str, Any] = payload
    return result


def _dig(mapping: object, *keys: str) -> object:
    """Return a nested value, or ``None`` if any step is missing or not a mapping."""
    current = mapping
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _decimal(directory: Path, filename: str, value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise _damaged(
            directory, filename, f"holds a number that cannot be read: {value!r}"
        ) from exc


def _integer(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: object) -> str | None:
    return None if value is None or value == "" else str(value)


def _flatten(prefix: str, value: object, out: dict[str, str]) -> None:
    if isinstance(value, dict):
        for key in sorted(value):
            if key not in _IGNORED_KEYS:
                _flatten(f"{prefix}.{key}" if prefix else str(key), value[key], out)
    elif isinstance(value, list):
        out[prefix] = json.dumps(value, sort_keys=True, default=str)
    else:
        out[prefix] = "n/a" if value is None else str(value)


def _read_config(directory: Path) -> Mapping[str, Any] | None:
    path = directory / _CONFIG_NAME
    if not path.is_file():
        return None
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise _damaged(directory, _CONFIG_NAME, f"cannot be read ({type(exc).__name__})") from exc
    if not isinstance(document, dict):
        raise _damaged(directory, _CONFIG_NAME, "is not a configuration mapping")
    return document


def _gate_text(gates: object, name: str) -> str | None:
    """Return ``"observed (VERDICT)"`` for a gate, or ``None`` when it was not run."""
    checks = _dig(gates, "checks")
    for check in checks if isinstance(checks, list) else ():
        if not isinstance(check, dict) or check.get("name") != name:
            continue
        verdict = str(check.get("verdict", ""))
        if verdict in {"", "NOT_EVALUATED"}:
            return None
        observed = check.get("observed")
        return f"{NOT_AVAILABLE if observed is None else observed} ({verdict})"
    return None


def _halt(events: Mapping[str, Any] | None) -> tuple[bool | None, str | None]:
    """Return ``(stopped, when)`` from ``risk_events.json``; ``(None, None)`` if absent."""
    if events is None:
        return None, None
    raw = events.get("events")
    for event in raw if isinstance(raw, list) else ():
        if isinstance(event, dict) and event.get("kind") in _HALT_KINDS:
            return True, _text(event.get("ts_utc"))
    return False, None


def load_run(directory: Path) -> RunSummary:
    """Read one run directory.

    Args:
        directory: A ``results/{run_id}`` directory.

    Returns:
        The summary; fields the directory does not carry are ``None``.

    Raises:
        CompareError: If the directory is missing, or ``manifest.json`` /
            ``performance.json`` is missing or unreadable.
    """
    if not directory.is_dir():
        raise CompareError(f"{directory} is not a run directory")
    manifest = _read_json(directory, "manifest.json", required=True) or {}
    performance = _read_json(directory, "performance.json", required=True) or {}
    for key in ("run_id", "strategy_id", "strategy_version", "run_hash"):
        if not manifest.get(key):
            raise _damaged(directory, "manifest.json", f"has no {key}")
    coverage = _read_json(directory, "coverage.json", required=False)
    events = _read_json(directory, "risk_events.json", required=False)
    config = _read_config(directory)
    missing = tuple(
        name
        for name, present in (
            (_CONFIG_NAME, config is not None),
            ("coverage.json", coverage is not None),
            ("risk_events.json", events is not None),
        )
        if not present
    )

    watermarks = tuple(str(w) for w in manifest.get("watermarks") or ())
    stopped, stopped_at = _halt(events)
    if stopped is not True and any("risk halt" in w for w in watermarks):
        stopped = True
    gates = performance.get("gates")
    trades = _dig(performance, "trades")
    trade_count = _integer(manifest.get("trade_count"))
    if trade_count is None:
        trade_count = _integer(_dig(trades, "trade_count"))
    trusted = manifest.get("trusted")
    development = _dig(config, "strategy", "development_period")
    fingerprint = manifest.get("dataset_fingerprint")
    settings: dict[str, str] | None = None
    if config is not None:
        settings = {}
        _flatten("", config, settings)
    date_range = _dig(config, "backtest", "date_range")
    first_ts = _text(_dig(fingerprint, "first_ts_utc"))
    last_ts = _text(_dig(fingerprint, "last_ts_utc"))
    bar_size = (
        _text(_dig(fingerprint, "timeframe"))
        or _text(_dig(config, "source", "aggregate_to"))
        or _text(_dig(config, "source", "timeframe"))
    )
    return RunSummary(
        run_id=str(manifest["run_id"]),
        strategy_id=str(manifest["strategy_id"]),
        strategy_version=str(manifest["strategy_version"]),
        run_hash=str(manifest["run_hash"]),
        data_hash=_text(_dig(fingerprint, "content_hash")),
        instrument=_text(_dig(config, "backtest", "instrument_id"))
        or _text(_dig(fingerprint, "instrument_id")),
        bar_size=bar_size,
        date_start=_text(_dig(date_range, "start")) or (first_ts[:10] if first_ts else None),
        date_end=_text(_dig(date_range, "end")) or (last_ts[:10] if last_ts else None),
        trade_count=trade_count,
        net_pnl=_decimal(directory, "performance.json", _dig(trades, "net_pnl")),
        starting_cash=_decimal(
            directory, "config_resolved.yaml", _dig(config, "backtest", "initial_cash")
        ),
        max_drawdown_pct=_decimal(
            directory, "performance.json", _dig(performance, "drawdown", "max_drawdown_pct")
        ),
        max_drawdown=_decimal(
            directory, "performance.json", _dig(performance, "drawdown", "max_drawdown")
        ),
        winners=_integer(_dig(trades, "winners")),
        profit_factor=_decimal(directory, "performance.json", _dig(trades, "profit_factor")),
        sharpe=_decimal(directory, "performance.json", _dig(performance, "sharpe", "sharpe")),
        overall=_text(_dig(gates, "overall")),
        trusted=trusted if isinstance(trusted, bool) else None,
        watermarks=watermarks,
        data_warning=any("coverage" in w or "gaps" in w for w in watermarks)
        or _dig(coverage, "accepted_without_watermark") is False,
        stopped_early=stopped,
        stopped_at=stopped_at,
        oos_decay=_gate_text(gates, "oos_sharpe_decay_max_pct"),
        wfo_profit_factor=_gate_text(gates, "wfo_min_profit_factor"),
        development_start=_text(_dig(development, "start")),
        development_end=_text(_dig(development, "end")),
        settings=settings,
        missing_files=missing,
    )


# --------------------------------------------------------------------------------------
# Choosing runs
# --------------------------------------------------------------------------------------


def _run_directories(results_root: Path) -> tuple[Path, ...]:
    if not results_root.is_dir():
        return ()
    return tuple(sorted(p for p in results_root.iterdir() if p.is_dir()))


def list_runs(results_root: Path) -> tuple[RunListing, ...]:
    """List every run directory under ``results_root``, damaged ones included.

    Args:
        results_root: The results tree.

    Returns:
        One listing per directory, in name order.
    """
    listings = []
    for directory in _run_directories(results_root):
        try:
            run = load_run(directory)
        except CompareError:
            listings.append(RunListing(directory.name, NOT_AVAILABLE, None, damaged=True))
        else:
            listings.append(
                RunListing(directory.name, run.strategy, run.trade_count, damaged=False)
            )
    return tuple(listings)


def render_listing(listings: Sequence[RunListing], results_root: Path) -> str:
    """Render the available runs and an example command.

    Args:
        listings: Runs from :func:`list_runs`.
        results_root: Shown in the empty case.

    Returns:
        Plain text.
    """
    if not listings:
        return f"No saved runs found in {results_root}. Run a backtest first: qtros run <backtest>."
    width = max(len(item.run_id) for item in listings)
    lines = ["Saved runs:"]
    for item in listings:
        trades = NOT_AVAILABLE if item.trade_count is None else f"{item.trade_count} trades"
        note = "  (damaged: cannot be read)" if item.damaged else f"  {item.strategy}, {trades}"
        lines.append(f"  {item.run_id:<{width}}{note}")
    ids = [item.run_id for item in listings if not item.damaged]
    endings = [run_id.rsplit("-", 1)[-1] for run_id in ids]
    unique = [run_id for run_id, e in zip(ids, endings, strict=True) if endings.count(e) == 1]
    if len(unique) >= 2:
        first, second = (run_id.rsplit("-", 1)[-1] for run_id in unique[:2])
        lines += [
            "",
            "Compare two or more by typing the last 8 characters of each id, for example:",
            f"  qtros compare {first} {second}",
        ]
    elif len(ids) >= 2:
        lines += ["", "Compare two or more by typing their full ids, for example:"]
        lines.append(f"  qtros compare {ids[0]} {ids[1]}")
    return "\n".join(lines)


def resolve_run(spec: str, results_root: Path) -> Path:
    """Turn what the user typed into one run directory.

    Args:
        spec: A run id, any unique part of one, or a path to a run directory.
        results_root: Where run ids are looked up.

    Returns:
        The run directory.

    Raises:
        CompareError: If nothing matches or more than one run matches, naming the
            candidates.
    """
    candidate = Path(spec)
    if candidate.is_dir() and (candidate / "manifest.json").exists():
        return candidate
    directories = _run_directories(results_root)
    exact = [d for d in directories if d.name == spec]
    matches = exact or [d for d in directories if spec and spec in d.name]
    if len(matches) == 1:
        return matches[0]
    if candidate.is_dir() and not matches:
        return candidate  # a directory without a manifest: let load_run report it as damaged
    if matches:
        names = "\n".join(f"  {d.name}" for d in matches)
        raise CompareError(
            f"'{spec}' matches {len(matches)} runs. Type more of the id, or the full id:\n{names}"
        )
    available = "\n".join(f"  {d.name}" for d in directories) or "  (none)"
    raise CompareError(f"no run matches '{spec}' in {results_root}. Available runs:\n{available}")


def load_runs(specs: Sequence[str], results_root: Path) -> tuple[RunSummary, ...]:
    """Resolve and read each requested run.

    Args:
        specs: Two or more run ids, partial ids, or paths.
        results_root: Where run ids are looked up.

    Returns:
        The runs, in the order given.

    Raises:
        CompareError: If fewer than two runs are named, the same run is named twice, or
            any run is unknown, ambiguous, or damaged.
    """
    if len(specs) < 2:
        raise CompareError(
            "name at least two runs to compare, for example: qtros compare 79a48a4b d489f900"
        )
    directories: list[Path] = []
    for spec in specs:
        directory = resolve_run(spec, results_root)
        if any(directory.resolve() == seen.resolve() for seen in directories):
            raise CompareError(
                f"run {directory.name} was named twice. Comparing a run with itself shows nothing; "
                "give two different runs."
            )
        directories.append(directory)
    return tuple(load_run(directory) for directory in directories)


# --------------------------------------------------------------------------------------
# Comparing
# --------------------------------------------------------------------------------------


def _letters(runs: Sequence[RunSummary]) -> list[str]:
    return [chr(ord("A") + i) for i in range(len(runs))]


def _names(runs: Sequence[RunSummary], picks: Sequence[int]) -> str:
    letters = _letters(runs)
    chosen = [letters[i] for i in picks]
    if len(chosen) <= 1:
        return " ".join(chosen)
    return ", ".join(chosen[:-1]) + " and " + chosen[-1]


def _distinct(values: Sequence[str | None]) -> bool:
    known = {v for v in values if v is not None}
    return len(known) > 1 or (bool(known) and None in values)


def _clip(value: str | None, limit: int = 40) -> str | None:
    return value if value is None or len(value) <= limit else value[: limit - 3] + "..."


def _per_run(runs: Sequence[RunSummary], values: Sequence[str | None]) -> str:
    return "; ".join(
        f"{letter} {_clip(value) or NOT_AVAILABLE}"
        for letter, value in zip(_letters(runs), values, strict=True)
    )


def _parse_day(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


def _overlaps(run: RunSummary) -> bool:
    if any("development period" in mark for mark in run.watermarks):
        return True
    start = _parse_day(run.date_start)
    end = _parse_day(run.date_end)
    dev_start = _parse_day(run.development_start)
    dev_end = _parse_day(run.development_end)
    if start is None or end is None or dev_start is None or dev_end is None:
        return False
    return start < dev_end and dev_start < end


def _section_differences(
    runs: Sequence[RunSummary], prefixes: Sequence[str], *, skip_ids: bool = True
) -> list[str]:
    """Return ``key: A x, B y`` lines for config keys under ``prefixes`` that differ."""
    settings = [r.settings for r in runs if r.settings is not None]
    if len(settings) < 2:
        return []
    keys = sorted(
        {k for s in settings for k in s if any(k == p or k.startswith(p + ".") for p in prefixes)}
    )
    lines = []
    for key in keys:
        if skip_ids and key.endswith("_id"):
            continue
        values = [r.settings.get(key) if r.settings is not None else None for r in runs]
        if len({v for v in values if v is not None}) > 1 or (None in values and any(values)):
            shown = key.split(".", 1)[1] if "." in key else key
            lines.append(f"{shown} ({_per_run(runs, values)})")
    return lines


def _list_settings(lines: Sequence[str]) -> str:
    shown = list(lines[:MAX_LISTED_SETTINGS])
    if len(lines) > MAX_LISTED_SETTINGS:
        shown.append(f"and {len(lines) - MAX_LISTED_SETTINGS} more")
    return "; ".join(shown)


def _setting_warning(
    runs: Sequence[RunSummary], title: str, prefixes: Sequence[str], why: str
) -> str | None:
    lines = _section_differences(runs, prefixes)
    if not lines:
        return None
    return f"{title}: {_list_settings(lines)}. {why}"


def _warn_same_hash(runs: Sequence[RunSummary]) -> list[str]:
    out = []
    seen: set[str] = set()
    for run in runs:
        if run.run_hash in seen:
            continue
        twins = [j for j, other in enumerate(runs) if other.run_hash == run.run_hash]
        if len(twins) < 2:
            continue
        seen.add(run.run_hash)
        text = (
            f"{_names(runs, twins)} have the same run hash ({run.run_hash[:SHORT_ID_LENGTH]}): "
            "they are the same experiment run more than once, not different tests. "
            "They should give identical results."
        )
        results = {(runs[j].trade_count, runs[j].net_pnl) for j in twins}
        if len(results) > 1:
            text += " Their results differ here, which should not happen: report it."
        out.append(text)
    return out


def _warn_trade_counts(runs: Sequence[RunSummary]) -> list[str]:
    counts = [r.trade_count for r in runs]
    letters = _letters(runs)
    out = []
    small = [i for i, c in enumerate(counts) if c is not None and c < SMALL_TRADE_COUNT]
    if small:
        out.append(
            f"Few trades: {_names(runs, small)} made fewer than {SMALL_TRADE_COUNT} trades "
            f"({_per_run(runs, [None if c is None else str(c) for c in counts])}). "
            "Ratios such as Sharpe and profit factor from so few trades are mostly luck."
        )
    known = [c for c in counts if c is not None]
    if (
        len(known) >= 2
        and max(known) >= TRADE_COUNT_RATIO * max(min(known), 1)
        and max(known) != min(known)
    ):
        out.append(
            "Very different trade counts: "
            + ", ".join(f"{letters[i]} {c}" for i, c in enumerate(counts) if c is not None)
            + ". The runs traded at very different rates, so they rest on very different "
            "amounts of evidence."
        )
    return out


def _warn_stops(runs: Sequence[RunSummary]) -> list[str]:
    stopped = [i for i, r in enumerate(runs) if r.stopped_early]
    if not stopped:
        return []
    details = ", ".join(
        f"{_letters(runs)[i]} on {(runs[i].stopped_at or NOT_AVAILABLE)[:10]}" for i in stopped
    )
    return [
        f"Stopped early: the drawdown limit halted {details}, so no new trades were opened after "
        "that point. Its result covers only part of the period and cannot be compared with a run "
        "that traded the whole period."
    ]


def _warn_trust(runs: Sequence[RunSummary]) -> list[str]:
    untrusted = [i for i, r in enumerate(runs) if r.trusted is False]
    data = [i for i, r in enumerate(runs) if r.data_warning]
    out = []
    if untrusted:
        out.append(
            f"Not trusted: {_names(runs, untrusted)} could not be fully "
            "verified (for example the code had uncommitted changes or the books did not "
            "reconcile). Treat its numbers as exploratory."
        )
    if data:
        out.append(
            f"Data warning: {_names(runs, data)} ran on price data with recorded gaps or problems. "
            "Missing bars can change which trades happen."
        )
    return out


def _with_shared_design_dates(runs: Sequence[RunSummary]) -> tuple[RunSummary, ...]:
    """Give runs that lack design dates the ones another run of the same strategy declares.

    An older run of the same strategy version may predate the declaration. Leaving it
    unflagged would make it look like a fairer test than the newer run, which it is not.
    """
    declared = {
        (r.strategy_id, r.strategy_version): (r.development_start, r.development_end)
        for r in runs
        if r.development_start and r.development_end
    }
    out = []
    for run in runs:
        dates = declared.get((run.strategy_id, run.strategy_version))
        if run.development_start is None and dates is not None:
            out.append(replace(run, development_start=dates[0], development_end=dates[1]))
        else:
            out.append(run)
    return tuple(out)


def _sample_notes(runs: Sequence[RunSummary]) -> list[str]:
    """Return a note naming runs with fewer trades than their own rules require."""
    short = []
    for i, run in enumerate(runs):
        floor = (run.settings or {}).get("strategy.significance.min_trades", "")
        if run.trade_count is not None and floor.isdigit() and run.trade_count < int(floor):
            short.append(f"{_letters(runs)[i]} made {run.trade_count} of the {floor} trades")
    if not short:
        return []
    return [
        f"Too few trades to judge: {'; '.join(short)} its own rules require. "
        "Neither a good nor a bad result from it settles anything yet."
    ]


def _warn_overlap(runs: Sequence[RunSummary]) -> list[str]:
    hit = [i for i, r in enumerate(runs) if _overlaps(r)]
    if not hit:
        return []
    shared = _with_shared_design_dates(runs)
    silent = [i for i, r in enumerate(shared) if i not in hit and _overlaps(r)]
    text = (
        f"Designed on these dates: the tested dates of {_names(runs, hit)} overlap the dates the "
        "strategy's rules were designed on. The rules were shaped to fit that period, so a good "
        "result there is not a fair test and a weak one is a bad sign."
    )
    if silent:
        text += (
            f" {_names(runs, silent)} tested the same strategy without recording those dates, so "
            "the same applies there."
        )
    return [text]


def _warn_other_settings(runs: Sequence[RunSummary]) -> tuple[list[str], list[str]]:
    """Return ``(warnings, notes)`` for same-strategy runs whose other settings differ."""
    if len({(r.strategy_id, r.strategy_version) for r in runs}) != 1:
        return [], []
    handled = (
        "backtest.initial_cash",
        "backtest.date_range",
        "backtest.execution",
        *_CHEAP_SECTIONS,
    )
    settings = [r.settings for r in runs if r.settings is not None]
    if len(settings) < 2:
        return [], []
    keys = sorted({k for s in settings for k in s})
    strategy_diff: list[str] = []
    other: list[str] = []
    for key in keys:
        if key in _EXPECTED_TO_DIFFER or key.endswith("_id") or key.endswith("_ref"):
            continue
        if any(
            key == p or key.startswith(p + ".")
            for p in (*handled, "source", "instrument", "friction")
        ):
            continue
        values = [r.settings.get(key) if r.settings is not None else None for r in runs]
        if len({v for v in values if v is not None}) <= 1 and None not in values:
            continue
        if key.startswith(("strategy.parameters", "features.")):
            strategy_diff.append(f"{key} ({_per_run(runs, values)})")
        else:
            group = ".".join(key.split(".")[:2])
            if group not in other:
                other.append(group)
    warnings = []
    notes = []
    if strategy_diff:
        warnings.append(
            "Same strategy and version, but its own settings differ: "
            f"{_list_settings(strategy_diff)}. Different settings are, in practice, a "
            "different strategy."
        )
    if other:
        notes.append(f"Other recorded settings also differ: {_list_settings(other)}.")
    return warnings, notes


def compare_runs(runs: Sequence[RunSummary]) -> Comparison:
    """Compare runs and list everything that makes the comparison unfair.

    Args:
        runs: Two or more runs.

    Returns:
        The comparison. It never names a winner.
    """
    runs = tuple(runs)
    warnings: list[str] = []
    notes: list[str] = []
    warnings += _warn_same_hash(runs)

    if _distinct([f"{r.date_start} to {r.date_end}" if r.date_start else None for r in runs]):
        warnings.append(
            "Different dates: "
            + _per_run(
                runs, [f"{r.date_start} to {r.date_end}" if r.date_start else None for r in runs]
            )
            + ". Markets behave differently in different periods, so a gap in results may "
            "come from the period rather than the strategy."
        )
    if _distinct([r.instrument for r in runs]):
        warnings.append(
            "Different instrument: "
            + _per_run(runs, [r.instrument for r in runs])
            + ". Each market has its own behaviour and costs."
        )
    if _distinct([r.bar_size for r in runs]):
        warnings.append(
            "Different bar size: "
            + _per_run(runs, [r.bar_size for r in runs])
            + ". A strategy built on one bar size can behave very differently on another."
        )
    if _distinct([r.data_hash for r in runs]):
        warnings.append(
            "Different price data: the data fingerprint (a hash of every bar) differs: "
            + _per_run(runs, [(r.data_hash or "")[:SHORT_ID_LENGTH] or None for r in runs])
            + ". The runs did not see the same prices, so they are not the same test."
        )
    if _distinct([None if r.starting_cash is None else str(r.starting_cash) for r in runs]):
        warnings.append(
            "Different starting money: "
            + _per_run(
                runs, [None if r.starting_cash is None else f"{r.starting_cash:,}" for r in runs]
            )
            + ". Money results are not comparable; look at the percent results only."
        )
    for text in (
        _setting_warning(
            runs,
            "Different costs",
            ("friction", "instrument.commission_per_lot", "instrument.typical_spread_ticks"),
            "Higher costs lower results by themselves.",
        ),
        _setting_warning(
            runs,
            "Different risk settings",
            ("risk",),
            "Risk settings set the size of bets and when trading stops, so they change results.",
        ),
        _setting_warning(
            runs,
            "Different scoring rules",
            ("reporting",),
            "The runs were judged by different thresholds, so their verdicts differ in meaning.",
        ),
        _setting_warning(
            runs,
            "Different order-fill assumptions",
            ("backtest.execution",),
            "Optimistic fill assumptions flatter a result.",
        ),
    ):
        if text:
            warnings.append(text)
    warnings += _warn_trust(runs)
    warnings += _warn_stops(runs)
    warnings += _warn_trade_counts(runs)
    warnings += _warn_overlap(runs)
    other_warnings, other_notes = _warn_other_settings(runs)
    warnings += other_warnings
    notes += other_notes
    notes += _sample_notes(runs)

    for run in runs:
        if run.settings is None:
            notes.append(
                f"{run.run_id} has no {_CONFIG_NAME} (an older run), so its dates, starting money, "
                "costs, risk and scoring settings could not be checked."
            )
        elif run.starting_cash is None:
            notes.append(f"{run.run_id} does not record its starting money.")
        if run.stopped_early is None:
            notes.append(
                f"{run.run_id} has no risk_events.json, so whether it stopped early is unknown."
            )

    distinct_strategies = len({(r.strategy_id, r.strategy_version) for r in runs}) > 1
    if len(warnings) >= 2:
        verdict = (
            f"There are {len(warnings)} warnings above. Do not rank them against each "
            "other: a difference in results could come from any of those, not from the "
            "strategies themselves."
        )
    elif warnings:
        verdict = "Read the warning above before drawing any conclusion from the numbers."
    elif distinct_strategies:
        verdict = (
            "Like for like: the dates, data, starting money, costs, risk and scoring rules "
            "all match, and only the strategy differs. That makes this a fair side-by-side, "
            "but one run on one period does not show which strategy will do better in future."
        )
    else:
        verdict = "No fairness problems found in the settings checked."
    return Comparison(runs=runs, warnings=tuple(warnings), notes=tuple(notes), verdict=verdict)


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


def _money(value: Decimal | None) -> str:
    return NOT_AVAILABLE if value is None else f"{value:,.2f}"


def _signed_percent(value: Decimal | None) -> str:
    return NOT_AVAILABLE if value is None else f"{value:+,.2f}%"


def _result(run: RunSummary) -> str:
    if run.net_pnl is None:
        return NOT_AVAILABLE
    pct = run.net_pct
    return (
        f"{run.net_pnl:+,.2f} ({_signed_percent(pct)})"
        if pct is not None
        else f"{run.net_pnl:+,.2f}"
    )


def _fall(run: RunSummary) -> str:
    if run.max_drawdown_pct is None:
        return NOT_AVAILABLE
    return f"{run.max_drawdown_pct:.2f}% ({_money(run.max_drawdown)})"


def _share_won(run: RunSummary) -> str:
    if not run.trade_count or run.winners is None:
        return NOT_AVAILABLE
    share = Decimal(run.winners) / Decimal(run.trade_count) * 100
    return f"{share:.1f}% ({run.winners}/{run.trade_count})"


def _two_places(value: Decimal | None) -> str:
    return NOT_AVAILABLE if value is None else f"{value:.2f}"


def _stopped(run: RunSummary) -> str:
    if run.stopped_early is None:
        return NOT_AVAILABLE
    if not run.stopped_early:
        return "no"
    return f"YES ({run.stopped_at[:10]})" if run.stopped_at else "YES"


def _trusted(run: RunSummary) -> str:
    if run.trusted is None:
        return NOT_AVAILABLE
    return "yes" if run.trusted else "NO"


def _rows(runs: Sequence[RunSummary]) -> list[tuple[str, list[str]]]:
    def col(fn: Callable[[RunSummary], str]) -> list[str]:
        return [fn(r) for r in runs]

    return [
        ("Strategy and version", col(lambda r: r.strategy)),
        (
            "Dates tested",
            col(
                lambda r: (
                    f"{r.date_start} to {r.date_end}"
                    if r.date_start and r.date_end
                    else NOT_AVAILABLE
                )
            ),
        ),
        ("Trades", col(lambda r: NOT_AVAILABLE if r.trade_count is None else str(r.trade_count))),
        ("Net result", col(_result)),
        ("Biggest fall", col(_fall)),
        ("Share won", col(_share_won)),
        ("Profit factor (won/lost)", col(lambda r: _two_places(r.profit_factor))),
        ("Sharpe", col(lambda r: _two_places(r.sharpe))),
        ("Overall verdict", col(lambda r: r.overall or NOT_AVAILABLE)),
        ("Trusted", col(_trusted)),
        ("Stopped early", col(_stopped)),
        ("OOS Sharpe drop %", col(lambda r: r.oos_decay or f"{NOT_AVAILABLE} (not run)")),
        ("Walk-forward PF", col(lambda r: r.wfo_profit_factor or f"{NOT_AVAILABLE} (not run)")),
    ]


def _short(run: RunSummary) -> str:
    parts = run.run_id.split("-")
    return f"{parts[0]}-{parts[-1]}" if len(parts) >= 3 and parts[0].isdigit() else run.run_id


def _wrap(text: str, prefix: str) -> str:
    return textwrap.fill(
        text, width=TERMINAL_WIDTH, initial_indent=prefix, subsequent_indent=" " * len(prefix)
    )


def render_comparison(comparison: Comparison) -> str:
    """Render a comparison as plain text of about 100 columns.

    Args:
        comparison: From :func:`compare_runs`.

    Returns:
        The text. Runs are columns when they fit in 100 columns; otherwise each row lists
        its runs underneath, so four or more runs stay readable.
    """
    runs = comparison.runs
    letters = _letters(runs)
    rows = _rows(runs)
    headers = [f"{letter} {_short(run)}" for letter, run in zip(letters, runs, strict=True)]
    widths = [
        max(len(headers[i]), *(len(values[i]) for _, values in rows)) for i in range(len(runs))
    ]
    table_width = LABEL_WIDTH + sum(w + 2 for w in widths)

    lines = ["QTROS run comparison", ""]
    if table_width <= TERMINAL_WIDTH:
        lines.append(
            "".ljust(LABEL_WIDTH)
            + "".join(f"  {h:<{w}}" for h, w in zip(headers, widths, strict=True))
        )
        lines.append("-" * min(table_width, TERMINAL_WIDTH))
        for label, values in rows:
            lines.append(
                f"{label:<{LABEL_WIDTH}}"
                + "".join(f"  {v:<{w}}" for v, w in zip(values, widths, strict=True))
            )
    else:
        for label, values in rows:
            lines.append(label)
            lines += [f"  {letter}  {value}" for letter, value in zip(letters, values, strict=True)]
    lines += ["", "Runs:"]
    lines += [f"  {letter}  {run.run_id}" for letter, run in zip(letters, runs, strict=True)]

    explanations = [
        "Net result: money, then percent of starting money.",
        "Profit factor: total won divided by total lost. Under 1.00 means the run lost money.",
        "Sharpe: return compared with how bumpy the ride was. Below 0 means it lost money.",
    ]
    for verdict, meaning in _VERDICT_NOTES.items():
        if any(r.overall == verdict for r in runs):
            explanations.append(f"{verdict}: {meaning}.")
    explanations.append(
        "OOS = out of sample: how much Sharpe fell on dates not used to design the rules."
    )
    lines += [""] + [_wrap(e, "  ") for e in explanations]

    lines += ["", "Fairness check"]
    if comparison.warnings:
        lines += [_wrap(w, "  ! ") for w in comparison.warnings]
    else:
        lines.append("  No warnings.")
    if comparison.notes:
        lines += ["", "Could not check / also noted"]
        lines += [_wrap(n, "  - ") for n in comparison.notes]
    lines += ["", _wrap(comparison.verdict, ""), "This tool never picks a winner."]
    return "\n".join(lines)


__all__ = [
    "CompareError",
    "Comparison",
    "RunListing",
    "RunSummary",
    "compare_runs",
    "list_runs",
    "load_run",
    "load_runs",
    "render_comparison",
    "render_listing",
    "resolve_run",
]
