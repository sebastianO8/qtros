"""``qtros new-strategy``: names, files, registrations, refusals, and rollback.

Every test works in a temporary copy of the parts of the project the command touches, so
the real tree is never written. The generated strategy module is executed only against a
fresh, local strategy registry, so no registration leaks into the global one.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

import qtros.alpha.base
from qtros.cli import app
from qtros.configuration import ConfigLoader, strategy_registry
from qtros.configuration.registry import StrategyRegistry
from qtros.domain.enums import Direction
from qtros.domain.market import BarData
from qtros.domain.signals import BarContext, FeatureRow, PortfolioView, SessionInfo, StrategyState
from qtros.scaffold import (
    INDEPENDENCE_CONTRACT,
    MAX_NAME_LENGTH,
    TEACHING_NOTICE,
    ScaffoldError,
    check_name,
    class_name_for,
    create_strategy,
    suggest_name,
)

if TYPE_CHECKING:
    from qtros.domain.instrument import InstrumentSpec

REPO = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 16, 9, 30, tzinfo=UTC)
TEMPLATES = ("strategy.py", "strategy.yaml", "features.yaml", "backtest.yaml", "test_strategy.py")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A copy of everything the command reads or writes: pyproject, config, strategies."""
    root = tmp_path / "project"
    root.mkdir()
    shutil.copy2(REPO / "pyproject.toml", root / "pyproject.toml")
    shutil.copytree(REPO / "config", root / "config")
    strategies = Path("src", "qtros", "alpha", "strategies")
    shutil.copytree(
        REPO / strategies, root / strategies, ignore=shutil.ignore_patterns("__pycache__")
    )
    (root / "tests").mkdir()
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def contract_modules(root: Path) -> list[str]:
    document = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = document["tool"]["importlinter"]["contracts"]
    (contract,) = (c for c in contracts if c["name"] == INDEPENDENCE_CONTRACT)
    return list(contract["modules"])


def registered_modules(init_source: str) -> tuple[list[str], list[str]]:
    """Return the names a strategies ``__init__`` imports and exports, in file order."""
    imported: list[str] = []
    exported: list[str] = []
    for node in ast.parse(init_source).body:
        if isinstance(node, ast.ImportFrom) and node.module == "qtros.alpha.strategies":
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.List):
            exported += [
                e.value
                for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)
            ]
    return imported, exported


# --------------------------------------------------------------------------------------
# Names
# --------------------------------------------------------------------------------------


class TestNames:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("My Idea", "my_idea"),
            ("MyIdea", "my_idea"),
            ("  breakout--v2 ", "breakout_v2"),
            ("2fast", "strategy_2fast"),
            ("Asian Range (Fade)", "asian_range_fade"),
        ],
    )
    def test_suggestion(self, raw: str, expected: str) -> None:
        assert suggest_name(raw) == expected

    def test_a_valid_name_passes(self) -> None:
        check_name("my_idea")
        check_name("breakout2_v3")

    def test_a_spaced_name_gets_a_corrected_command(self) -> None:
        with pytest.raises(ScaffoldError, match="Try: qtros new-strategy my_idea"):
            check_name("My Idea")

    @pytest.mark.parametrize("name", ["class", "import", "match", "strategy", "tests"])
    def test_reserved_words_are_refused(self, name: str) -> None:
        with pytest.raises(ScaffoldError, match="reserved word"):
            check_name(name)

    @pytest.mark.parametrize(
        "name", ["a", "a_b", "x1", "my__idea", "my_idea_", "_idea", "x" * (MAX_NAME_LENGTH + 1)]
    )
    def test_malformed_names_are_refused(self, name: str) -> None:
        with pytest.raises(ScaffoldError, match="not a valid strategy name"):
            check_name(name)

    def test_class_names(self) -> None:
        assert class_name_for("my_idea") == "MyIdeaStrategy"
        assert class_name_for("trend_strategy") == "TrendStrategy"
        assert class_name_for("breakout2_v3") == "Breakout2V3Strategy"


# --------------------------------------------------------------------------------------
# Creating
# --------------------------------------------------------------------------------------


EXPECTED_CREATED = (
    "src/qtros/alpha/strategies/scaffold_probe.py",
    "config/strategies/scaffold_probe_v0_1.yaml",
    "config/features/scaffold_probe_v1.yaml",
    "config/backtest/scaffold_probe.yaml",
    "tests/test_scaffold_probe.py",
)


def create_result_commands() -> tuple[str, ...]:
    return (
        "qtros validate scaffold_probe",
        "python -m pytest -q tests/test_scaffold_probe.py",
        "qtros run scaffold_probe",
    )


class TestCreate:
    def test_creates_five_files_and_two_registrations(self, project: Path) -> None:
        before = snapshot(project)
        result = create_strategy("scaffold_probe", project, now=NOW)

        created = [f.path.as_posix() for f in result.files if f.action == "created"]
        updated = [f.path.as_posix() for f in result.files if f.action == "updated"]
        assert created == list(EXPECTED_CREATED)
        assert updated == ["src/qtros/alpha/strategies/__init__.py", "pyproject.toml"]
        after = snapshot(project)
        assert set(after) - set(before) == set(EXPECTED_CREATED)
        changed = {k for k in before if before[k] != after[k]}
        assert changed == set(updated)

        assert result.next_commands == create_result_commands()

    def test_registrations(self, project: Path) -> None:
        init_path = project / "src/qtros/alpha/strategies/__init__.py"
        modules_before = contract_modules(project)
        imported_before = registered_modules(init_path.read_text(encoding="utf-8"))
        create_strategy("scaffold_probe", project, now=NOW)
        init = init_path.read_text(encoding="utf-8")
        assert registered_modules(init) == (
            sorted({*imported_before[0], "scaffold_probe"}),
            sorted({*imported_before[1], "scaffold_probe"}),
        )
        assert contract_modules(project) == [
            *modules_before,
            "qtros.alpha.strategies.scaffold_probe",
        ]

    def test_every_file_says_it_is_a_teaching_example(self, project: Path) -> None:
        create_strategy("scaffold_probe", project, now=NOW)
        for relative in EXPECTED_CREATED:
            text = (project / relative).read_text(encoding="utf-8")
            assert "TEACHING EXAMPLE" in text, relative
        assert "not a strategy expected to make money" in TEACHING_NOTICE

    def test_generated_configs_resolve_with_fair_testing_on(self, project: Path) -> None:
        create_strategy("scaffold_probe", project, now=NOW)
        resolved = ConfigLoader(project / "config").load_backtest("scaffold_probe")
        backtest, strategy = resolved.backtest, resolved.strategy
        assert (strategy.strategy_id, strategy.strategy_version) == ("scaffold_probe", "0.1.0")
        assert strategy.declared_at_utc == NOW
        plan = backtest.validation
        assert plan is not None and len(plan.walk_forward.windows) == 6
        # Honest default: the development period is every date of data, so the
        # out-of-sample segment overlaps it and the run is stamped "not a fresh test".
        development = strategy.development_period
        assert development is not None
        assert (development.start, development.end) == (date(2023, 1, 1), date(2026, 1, 1))
        assert (development.start, development.end) == (
            backtest.date_range.start,
            backtest.date_range.end,
        )
        assert development.start < plan.out_of_sample.end
        assert plan.out_of_sample.start < development.end
        features = {str(t.parameters.get("output_column")) for t in resolved.features.transforms}
        assert {"atr_14", "close_zscore_50"} <= features
        assert {t.transform for t in resolved.features.transforms}.isdisjoint({"anchored_vwap"})

    def test_cli_prints_files_notice_and_next_commands(self, project: Path) -> None:
        args = ["new-strategy", "scaffold_probe", "--project-root", str(project)]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        assert "TEACHING EXAMPLE" in result.output
        for relative in EXPECTED_CREATED:
            assert relative in result.output
        for command in create_result_commands():
            assert command in result.output

    def test_cli_suggests_a_name(self, project: Path) -> None:
        args = ["new-strategy", "My Idea", "--project-root", str(project)]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 1
        assert "qtros new-strategy my_idea" in result.output


# --------------------------------------------------------------------------------------
# Refusals leave nothing behind
# --------------------------------------------------------------------------------------


class TestRefusals:
    @pytest.mark.parametrize("name", ["vwap_pullback", "audjpy_asian_sweep"])
    def test_existing_strategies_are_refused(self, project: Path, name: str) -> None:
        before = snapshot(project)
        with pytest.raises(ScaffoldError, match="already exists"):
            create_strategy(name, project, now=NOW)
        assert snapshot(project) == before

    def test_never_overwrites_and_never_half_makes(self, project: Path) -> None:
        mine = project / "tests" / "test_scaffold_probe.py"
        mine.write_text("# my own work\n", encoding="utf-8")
        before = snapshot(project)
        with pytest.raises(ScaffoldError, match="already exists"):
            create_strategy("scaffold_probe", project, now=NOW)
        assert snapshot(project) == before

    def test_running_twice_is_refused(self, project: Path) -> None:
        create_strategy("scaffold_probe", project, now=NOW)
        before = snapshot(project)
        with pytest.raises(ScaffoldError, match="already exists"):
            create_strategy("scaffold_probe", project, now=NOW)
        assert snapshot(project) == before

    def test_not_a_project_folder(self, tmp_path: Path) -> None:
        with pytest.raises(ScaffoldError, match="does not look like the QTROS project"):
            create_strategy("scaffold_probe", tmp_path, now=NOW)
        assert list(tmp_path.iterdir()) == []

    def test_a_config_that_does_not_resolve_writes_nothing(self, project: Path) -> None:
        (project / "config" / "risk" / "research_no_halt.yaml").unlink()
        before = snapshot(project)
        with pytest.raises(ScaffoldError, match="did not validate"):
            create_strategy("scaffold_probe", project, now=NOW)
        assert snapshot(project) == before

    def test_an_unexpected_pyproject_writes_nothing(self, project: Path) -> None:
        pyproject = project / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8").replace("mutually independent", "unrelated")
        pyproject.write_text(text, encoding="utf-8")
        before = snapshot(project)
        with pytest.raises(ScaffoldError, match="Could not find"):
            create_strategy("scaffold_probe", project, now=NOW)
        assert snapshot(project) == before

    @pytest.mark.skipif(
        hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores file permissions"
    )
    def test_a_failed_write_is_rolled_back(self, project: Path) -> None:
        pyproject = project / "pyproject.toml"
        before = snapshot(project)
        pyproject.chmod(0o444)
        try:
            with pytest.raises(PermissionError):
                create_strategy("scaffold_probe", project, now=NOW)
        finally:
            pyproject.chmod(0o644)
        assert snapshot(project) == before


# --------------------------------------------------------------------------------------
# The generated code
# --------------------------------------------------------------------------------------


def bar_context(instrument: InstrumentSpec, zscore: float | None) -> BarContext:
    ts = datetime(2024, 1, 10, 12, 0, tzinfo=UTC)
    price, cash = Decimal("95.000"), Decimal("100000")
    return BarContext(
        bar=BarData(ts_utc=ts, open=price, high=price, low=price, close=price),
        features=FeatureRow(
            as_of_ts_utc=ts - timedelta(minutes=5),
            values={"close_zscore_50": zscore, "atr_14": 0.05},
        ),
        instrument=instrument,
        portfolio=PortfolioView(
            cash=cash,
            closed_equity=cash,
            mtm_equity=cash,
            open_position=None,
            realized_pnl_to_date=Decimal("0"),
            trade_count_to_date=0,
        ),
        session=SessionInfo(
            session_index=0, bar_index_in_session=0, is_session_open=False, is_session_close=False
        ),
        bar_index=10,
    )


class TestGeneratedCode:
    def test_strategy_runs_without_touching_the_global_registry(
        self, project: Path, instrument: InstrumentSpec, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        create_strategy("scaffold_probe", project, now=NOW)
        local = StrategyRegistry()
        monkeypatch.setattr(qtros.alpha.base, "strategy_registry", local)
        path = project / "src/qtros/alpha/strategies/scaffold_probe.py"
        spec = importlib.util.spec_from_file_location("scaffold_generated_scaffold_probe", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert ("scaffold_probe", "0.1.0") in local
        assert ("scaffold_probe", "0.1.0") not in strategy_registry

        resolved = ConfigLoader(project / "config").load_backtest("scaffold_probe")
        strategy = local.resolve("scaffold_probe", "0.1.0").factory(resolved.strategy.parameters)
        assert strategy.required_features == frozenset({"close_zscore_50", "atr_14"})
        (intent,) = strategy.evaluate(bar_context(instrument, -2.5), StrategyState()).intents
        assert intent.direction is Direction.LONG
        assert intent.stop_loss == Decimal("94.925")
        assert intent.take_profit == Decimal("95.075")
        assert not strategy.evaluate(bar_context(instrument, 1.0), StrategyState()).has_intents
        assert not strategy.evaluate(bar_context(instrument, None), StrategyState()).has_intents

    def test_generated_python_is_lint_and_format_clean(self, project: Path) -> None:
        # ruff sorts imports by whether each module exists, so give it the whole source tree.
        skip = shutil.ignore_patterns("__pycache__")
        for part in ("src", "tests"):
            shutil.copytree(REPO / part, project / part, ignore=skip, dirs_exist_ok=True)
        # Three maximum-length names push the registration import past one line.
        names = [f"{prefix}{'x' * (MAX_NAME_LENGTH - 3)}" for prefix in ("zx_", "zy_", "zz_")]
        paths = ["src/qtros/alpha/strategies/__init__.py"]
        for name in names:
            create_strategy(name, project, now=NOW)
            paths += [f"src/qtros/alpha/strategies/{name}.py", f"tests/test_{name}.py"]
        init = (project / paths[0]).read_text(encoding="utf-8")
        assert "import (\n" in init
        for command in (["check", "--no-cache"], ["format", "--check", "--no-cache"]):
            completed = subprocess.run(
                [sys.executable, "-m", "ruff", *command, *paths],
                cwd=project,
                capture_output=True,
                text=True,
                check=False,
            )
            assert completed.returncode == 0, completed.stdout + completed.stderr


def test_templates_ship_inside_the_package() -> None:
    # The wheel packages src/qtros whole, so a template under it is in the wheel.
    folder = files("qtros").joinpath("templates/new_strategy")
    for stem in TEMPLATES:
        assert folder.joinpath(f"{stem}.tmpl").is_file(), stem
    on_disk = REPO / "src" / "qtros" / "templates" / "new_strategy"
    assert sorted(p.name for p in on_disk.iterdir() if p.suffix == ".tmpl") == sorted(
        f"{stem}.tmpl" for stem in TEMPLATES
    )


def test_a_bad_name_gets_its_own_fix_and_no_unrelated_advice() -> None:
    outcome = CliRunner().invoke(app, ["new-strategy", "My Idea"])
    assert outcome.exit_code == 1
    assert "Try: qtros new-strategy my_idea" in outcome.output
    assert "qtros check" not in outcome.output
