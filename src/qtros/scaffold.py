"""``qtros new-strategy``: create a small working example strategy to edit into your own.

One call writes five new files (the strategy module, its strategy YAML, a feature set, a
backtest with an in-sample / out-of-sample and walk-forward plan, and a test file) and
makes the two registrations a new strategy needs: an import in
``src/qtros/alpha/strategies/__init__.py`` and an entry in the "Strategies are mutually
independent" import-linter contract in ``pyproject.toml``.

Everything is checked before the first byte is written: the name, every target path, both
edits, and the three generated configs, which are resolved by :class:`ConfigLoader` in a
throwaway copy of the config tree. New files are created exclusively, so nothing that
exists is ever overwritten; if a write fails part-way, every file already written is
removed and every edited file restored.

The example is a teaching example. The generated files and :data:`TEACHING_NOTICE` say
so: it is a starting point, not a strategy expected to make money.

``scripts/check_sources.py`` gets no entry for a generated strategy. That script detects
stale copies of modules the project delivered; a strategy the owner writes has no
delivered revision to be stale against, and its own tests cover it.
"""

from __future__ import annotations

import ast
import contextlib
import keyword
import re
import shutil
import tempfile
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING, Final

import yaml

from qtros.configuration.loader import ConfigLoader
from qtros.domain.errors import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Sequence

TEACHING_NOTICE: Final[str] = (
    "This is a TEACHING EXAMPLE: a small working strategy for you to edit into your own "
    "idea. It is not a strategy expected to make money."
)

STRATEGY_VERSION: Final[str] = "0.1.0"
MAX_NAME_LENGTH: Final[int] = 30
"""Long enough for a descriptive name; short enough that every generated line fits."""

INDEPENDENCE_CONTRACT: Final[str] = (
    "Strategies are mutually independent (protects the Phase 2 correlation check)"
)
STRATEGIES_PACKAGE: Final[str] = "qtros.alpha.strategies"

_NAME = re.compile(r"^[a-z]{2}[a-z0-9]*(?:_[a-z0-9]+)*$")
_RESERVED: Final[frozenset[str]] = frozenset(
    {
        *keyword.kwlist,
        *keyword.softkwlist,
        "base",
        "config",
        "init",
        "main",
        "qtros",
        "strategies",
        "strategy",
        "test",
        "tests",
    }
)
_LINE_LENGTH: Final[int] = 100
_TEMPLATES: Final[str] = "templates/new_strategy"


class ScaffoldError(ConfigurationError):
    """The example could not be created. Nothing was written."""


@dataclass(frozen=True, slots=True)
class ScaffoldFile:
    """One file the command created or changed.

    Attributes:
        path: Path relative to the project root.
        action: ``created`` or ``updated``.
        purpose: What the file is for, in plain words.
    """

    path: Path
    action: str
    purpose: str


@dataclass(frozen=True, slots=True)
class ScaffoldResult:
    """What :func:`create_strategy` did.

    Attributes:
        name: The strategy name.
        backtest_id: The backtest to validate and run.
        files: Every file created or changed, in the order written.
        next_commands: The validate, test, and run commands, in that order.
    """

    name: str
    backtest_id: str
    files: tuple[ScaffoldFile, ...]
    next_commands: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Plan:
    """Everything to write, computed and checked before writing."""

    new_files: tuple[tuple[Path, str, str], ...]
    edits: tuple[tuple[Path, str, str, str], ...]


# --------------------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------------------


def suggest_name(raw: str) -> str:
    """Return the closest valid name to ``raw``: lowercase words joined by underscores.

    Args:
        raw: What the owner typed, e.g. ``"My Idea"``.

    Returns:
        A snake_case suggestion, e.g. ``"my_idea"``. May still be invalid (for example
        empty, or a reserved word); :func:`check_name` decides.
    """
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", raw.strip())
    words = re.findall(r"[a-z0-9]+", spaced.lower())
    name = "_".join(words)[:MAX_NAME_LENGTH].strip("_")
    if name and not name[0].isalpha():
        name = f"strategy_{name}"[:MAX_NAME_LENGTH].strip("_")
    return name


def check_name(name: str) -> None:
    """Refuse a name that is not usable as a strategy id, module, and file name.

    Args:
        name: The proposed name.

    Raises:
        ScaffoldError: With a plain-language reason and, where one exists, a corrected
            name to try.
    """
    if name in _RESERVED:
        raise ScaffoldError(
            f"'{name}' is a reserved word in Python or QTROS and cannot name a strategy. "
            "Pick a more descriptive name, for example 'audjpy_breakout'."
        )
    if _NAME.match(name) and len(name) <= MAX_NAME_LENGTH:
        return
    suggestion = suggest_name(name)
    rule = (
        f"Names use lowercase letters, digits and single underscores, start with two "
        f"letters, and are at most {MAX_NAME_LENGTH} characters."
    )
    usable = suggestion != name and _NAME.match(suggestion) and suggestion not in _RESERVED
    if usable:
        raise ScaffoldError(
            f"'{name}' is not a valid strategy name. {rule} Try: qtros new-strategy {suggestion}"
        )
    raise ScaffoldError(f"'{name}' is not a valid strategy name. {rule}")


def class_name_for(name: str) -> str:
    """Return the strategy class name: ``my_idea`` becomes ``MyIdeaStrategy``."""
    camel = "".join(word.capitalize() for word in name.split("_"))
    return camel if camel.endswith("Strategy") else f"{camel}Strategy"


# --------------------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Layout:
    """Where each generated file goes, relative to the project root."""

    name: str

    @property
    def feature_set_id(self) -> str:
        return f"{self.name}_v1"

    @property
    def strategy_file(self) -> str:
        major, minor, _ = STRATEGY_VERSION.split(".")
        return f"{self.name}_v{major}_{minor}"

    @property
    def backtest_id(self) -> str:
        return self.name

    @property
    def module(self) -> Path:
        return Path("src", "qtros", "alpha", "strategies", f"{self.name}.py")

    @property
    def strategy_yaml(self) -> Path:
        return Path("config", "strategies", f"{self.strategy_file}.yaml")

    @property
    def features_yaml(self) -> Path:
        return Path("config", "features", f"{self.feature_set_id}.yaml")

    @property
    def backtest_yaml(self) -> Path:
        return Path("config", "backtest", f"{self.backtest_id}.yaml")

    @property
    def test_file(self) -> Path:
        return Path("tests", f"test_{self.name}.py")

    @property
    def strategies_init(self) -> Path:
        return Path("src", "qtros", "alpha", "strategies", "__init__.py")

    @property
    def pyproject(self) -> Path:
        return Path("pyproject.toml")


def _check_project(root: Path, layout: _Layout) -> None:
    """Refuse to run outside a QTROS project folder."""
    needed = (
        layout.pyproject,
        layout.strategies_init,
        Path("config", "strategies"),
        Path("config", "features"),
        Path("config", "backtest"),
        Path("tests"),
    )
    missing = [str(part) for part in needed if not (root / part).exists()]
    if missing:
        raise ScaffoldError(
            f"{root} does not look like the QTROS project folder (missing: "
            f"{', '.join(missing)}). Run the command from the folder that holds "
            "pyproject.toml, or pass --project-root."
        )


def _existing_strategy_ids(root: Path) -> set[str]:
    """Return every strategy_id declared in ``config/strategies``."""
    ids: set[str] = set()
    for path in sorted((root / "config" / "strategies").glob("*.y*ml")):
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(document, dict) and isinstance(document.get("strategy_id"), str):
            ids.add(document["strategy_id"])
    return ids


def _check_free(root: Path, layout: _Layout) -> None:
    """Refuse a name that an existing strategy, config, or test already uses."""
    name = layout.name
    if name in _existing_strategy_ids(root) or (root / layout.module).exists():
        raise ScaffoldError(
            f"A strategy called '{name}' already exists. Pick another name; nothing was changed."
        )
    targets = (layout.strategy_yaml, layout.features_yaml, layout.backtest_yaml, layout.test_file)
    for path in targets:
        if (root / path).exists():
            raise ScaffoldError(
                f"{path} already exists, so '{name}' is taken. Pick another name; "
                "nothing was changed."
            )


# --------------------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------------------


def _render(template: str, values: dict[str, str]) -> str:
    """Fill one packaged template."""
    text = files("qtros").joinpath(f"{_TEMPLATES}/{template}").read_text(encoding="utf-8")
    return Template(text).substitute(values)


def _render_all(layout: _Layout, now: datetime) -> tuple[tuple[Path, str, str], ...]:
    """Return ``(path, text, purpose)`` for each new file."""
    values = {
        "strategy_id": layout.name,
        "class_name": class_name_for(layout.name),
        "feature_set_id": layout.feature_set_id,
        "strategy_file": layout.strategy_file,
        "backtest_id": layout.backtest_id,
        "experiment_id": layout.name.upper(),
        "declared_at_utc": now.strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        "created_date": now.date().isoformat(),
    }
    return (
        (
            layout.module,
            _render("strategy.py.tmpl", values),
            "the rule; edit the lines marked EDIT HERE",
        ),
        (
            layout.strategy_yaml,
            _render("strategy.yaml.tmpl", values),
            "its numbers, its reason, and its development period",
        ),
        (
            layout.features_yaml,
            _render("features.yaml.tmpl", values),
            "the indicators it reads (ATR and a z-score)",
        ),
        (
            layout.backtest_yaml,
            _render("backtest.yaml.tmpl", values),
            "the test run on AUD/JPY 2023-2025, with fair-testing segments",
        ),
        (layout.test_file, _render("test_strategy.py.tmpl", values), "tests of the rule"),
    )


def _wrap(head: str, items: Sequence[str], tail: str) -> str:
    """Return ``head + items + tail`` on one line, or one item per line if too long."""
    one_line = f"{head}{', '.join(items)}{tail}"
    if len(one_line) <= _LINE_LENGTH:
        return one_line
    body = "".join(f"    {item},\n" for item in items)
    return f"{head}\n{body}{tail}"


def _import_line(modules: Sequence[str]) -> str:
    """Return the ``from qtros.alpha.strategies import ...`` statement, ruff-formatted."""
    one_line = f"from {STRATEGIES_PACKAGE} import {', '.join(modules)}"
    if len(one_line) <= _LINE_LENGTH:
        return one_line
    body = "".join(f"    {module},\n" for module in modules)
    return f"from {STRATEGIES_PACKAGE} import (\n{body})"


def _registered_init(source: str, name: str) -> str:
    """Return the strategies ``__init__`` with ``name`` imported and listed in ``__all__``.

    Raises:
        ScaffoldError: If the file does not have the expected import and ``__all__``.
    """
    import_span: tuple[int, int] | None = None
    all_span: tuple[int, int] | None = None
    modules: set[str] = {name}
    exported: set[str] = {name}
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom) and node.module == STRATEGIES_PACKAGE:
            import_span = (node.lineno, node.end_lineno or node.lineno)
            modules.update(alias.name for alias in node.names)
        elif (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets)
            and isinstance(node.value, ast.List | ast.Tuple)
        ):
            all_span = (node.lineno, node.end_lineno or node.lineno)
            exported.update(
                e.value
                for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            )
    if import_span is None or all_span is None:
        raise ScaffoldError(
            "src/qtros/alpha/strategies/__init__.py does not have the expected "
            f"'from {STRATEGIES_PACKAGE} import ...' line and __all__ list. Restore it from "
            "git (git checkout -- src/qtros/alpha/strategies/__init__.py) and try again."
        )
    replacements = sorted(
        (
            (*import_span, _import_line(sorted(modules))),
            (*all_span, _wrap("__all__ = [", [f'"{m}"' for m in sorted(exported)], "]")),
        ),
        reverse=True,
    )
    lines = source.splitlines()
    for first, last, text in replacements:
        lines[first - 1 : last] = text.splitlines()
    return "\n".join(lines) + "\n"


def _contract_modules(document: dict[str, object]) -> list[str] | None:
    """Return the independence contract's module list from a parsed pyproject."""
    tool = document.get("tool")
    linter = tool.get("importlinter") if isinstance(tool, dict) else None
    contracts = linter.get("contracts") if isinstance(linter, dict) else None
    for contract in contracts if isinstance(contracts, list) else []:
        if isinstance(contract, dict) and contract.get("name") == INDEPENDENCE_CONTRACT:
            modules = contract.get("modules")
            return [str(m) for m in modules] if isinstance(modules, list) else None
    return None


def _registered_pyproject(source: str, name: str) -> str:
    """Return ``pyproject.toml`` with the new module added to the independence contract.

    The file is edited as text so its comments and layout survive, then parsed again to
    prove the edit landed where intended and nothing else changed.

    Raises:
        ScaffoldError: If the contract cannot be found or the edit does not verify.
    """
    module = f"{STRATEGIES_PACKAGE}.{name}"
    by_hand = (
        f"Could not find the '{INDEPENDENCE_CONTRACT}' contract in pyproject.toml. "
        "Restore the file from git and try again."
    )
    try:
        before = tomllib.loads(source)
    except tomllib.TOMLDecodeError as exc:
        raise ScaffoldError(f"pyproject.toml is not valid TOML: {exc}") from exc
    if _contract_modules(before) is None:
        raise ScaffoldError(by_hand)
    lines = source.splitlines(keepends=True)
    title = next((i for i, line in enumerate(lines) if INDEPENDENCE_CONTRACT in line), None)
    if title is None:
        raise ScaffoldError(by_hand)
    opening = next(
        (i for i in range(title, len(lines)) if lines[i].strip().startswith("modules = [")), None
    )
    if opening is None:
        raise ScaffoldError(by_hand)
    closing = next((i for i in range(opening, len(lines)) if lines[i].strip() == "]"), None)
    if closing is None:
        raise ScaffoldError(by_hand)
    lines.insert(closing, f'    "{module}",\n')
    edited = "".join(lines)
    after = tomllib.loads(edited)
    expected = [*(_contract_modules(before) or []), module]
    if _contract_modules(after) != expected:
        raise ScaffoldError(by_hand)
    return edited


# --------------------------------------------------------------------------------------
# Checking and writing
# --------------------------------------------------------------------------------------


def _check_configs(root: Path, new_files: Sequence[tuple[Path, str, str]], backtest: str) -> None:
    """Resolve the generated backtest in a throwaway copy of the config tree.

    Raises:
        ScaffoldError: If the generated configs do not resolve together.
    """
    with tempfile.TemporaryDirectory(prefix="qtros-new-strategy-") as scratch:
        config = Path(scratch) / "config"
        shutil.copytree(root / "config", config)
        for path, text, _ in new_files:
            if path.parts[0] == "config":
                (Path(scratch) / path).write_text(text, encoding="utf-8")
        try:
            ConfigLoader(config).load_backtest(backtest)
        except ConfigurationError as exc:
            raise ScaffoldError(
                f"The generated configuration did not validate against your config folder: {exc}"
            ) from exc


def _plan(root: Path, name: str, now: datetime) -> _Plan:
    """Check everything and compute every byte to write. Writes nothing."""
    check_name(name)
    layout = _Layout(name)
    _check_project(root, layout)
    _check_free(root, layout)

    new_files = _render_all(layout, now)
    for path, text, _ in new_files:
        if path.suffix == ".py":
            compile(text, str(path), "exec")

    init_path, pyproject_path = layout.strategies_init, layout.pyproject
    init_before = (root / init_path).read_text(encoding="utf-8")
    pyproject_before = (root / pyproject_path).read_text(encoding="utf-8")
    module = f"{STRATEGIES_PACKAGE}.{name}"
    if module in pyproject_before or re.search(rf"\b{name}\b", init_before):
        raise ScaffoldError(
            f"'{name}' is already registered in {init_path} or {pyproject_path}. Pick "
            "another name; nothing was changed."
        )
    edits = (
        (
            init_path,
            init_before,
            _registered_init(init_before, name),
            "imports the strategy so QTROS can find it by name",
        ),
        (
            pyproject_path,
            pyproject_before,
            _registered_pyproject(pyproject_before, name),
            "keeps strategies from importing each other (import-linter)",
        ),
    )
    _check_configs(root, new_files, layout.backtest_id)
    return _Plan(new_files=new_files, edits=edits)


def _write(root: Path, plan: _Plan) -> tuple[ScaffoldFile, ...]:
    """Write the plan; on any failure, undo every write already made."""
    created: list[Path] = []
    edited: list[tuple[Path, str]] = []
    done: list[ScaffoldFile] = []
    try:
        for path, text, purpose in plan.new_files:
            target = root / path
            with target.open("x", encoding="utf-8") as handle:
                created.append(target)
                handle.write(text)
            done.append(ScaffoldFile(path, "created", purpose))
        for path, before, after, purpose in plan.edits:
            target = root / path
            if target.read_text(encoding="utf-8") != before:
                raise ScaffoldError(f"{path} changed while the example was being created.")
            edited.append((target, before))
            target.write_text(after, encoding="utf-8")
            done.append(ScaffoldFile(path, "updated", purpose))
    except BaseException:
        # Undo as much as possible; one failed undo must not stop the others.
        for target in reversed(created):
            with contextlib.suppress(OSError):
                target.unlink(missing_ok=True)
        for target, before in reversed(edited):
            with contextlib.suppress(OSError):
                target.write_text(before, encoding="utf-8")
        raise
    return tuple(done)


def create_strategy(
    name: str, project_root: Path, *, now: datetime | None = None
) -> ScaffoldResult:
    """Create the example strategy ``name`` under ``project_root``.

    Args:
        name: snake_case strategy name; also the module, backtest, and test file name.
        project_root: The QTROS project folder (the one holding ``pyproject.toml``).
        now: Creation time, stamped as the strategy's ``declared_at_utc``. Defaults to
            the current time. Must be timezone-aware.

    Returns:
        What was created and changed, and the next three commands to run.

    Raises:
        ScaffoldError: If the name is invalid, reserved or taken, the folder is not a
            QTROS project, or the generated files do not check out. Nothing is written.
        ValueError: If ``now`` is naive.
    """
    stamp = now or datetime.now(UTC)
    if stamp.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    stamp = stamp.astimezone(UTC).replace(microsecond=0)
    root = project_root.resolve()
    plan = _plan(root, name, stamp)
    written = _write(root, plan)
    layout = _Layout(name)
    return ScaffoldResult(
        name=name,
        backtest_id=layout.backtest_id,
        files=written,
        next_commands=(
            f"qtros validate {layout.backtest_id}",
            f"python -m pytest -q {layout.test_file.as_posix()}",
            f"qtros run {layout.backtest_id}",
        ),
    )


__all__ = [
    "INDEPENDENCE_CONTRACT",
    "MAX_NAME_LENGTH",
    "TEACHING_NOTICE",
    "ScaffoldError",
    "ScaffoldFile",
    "ScaffoldResult",
    "check_name",
    "class_name_for",
    "create_strategy",
    "suggest_name",
]
