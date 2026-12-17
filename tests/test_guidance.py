"""Beginner guidance for CLI errors: each common mistake says what went wrong and what next.

Every case runs the real ``qtros`` command (through Typer's runner) against a copy of the
shipped ``config/`` in a temporary folder, and checks the three-line shape
(``error:``, ``what to do:``, ``detail:``) and the specific advice.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

import qtros
from qtros.cli import app
from qtros.data.store import WarehouseStore
from qtros.domain.errors import QtrosError
from qtros.guidance import GuidanceContext, render_error
from tests.test_builder import CONFIG_ROOT, synthetic_bars
from tests.test_cli_workflow import populate

runner = CliRunner()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project folder holding a copy of ``config/``; the working folder is moved into it."""
    folder = tmp_path / "project"
    folder.mkdir()
    shutil.copytree(CONFIG_ROOT, folder / "config")
    monkeypatch.chdir(folder)
    return folder


def edit_backtest(project: Path, name: str, old: str, new: str) -> None:
    """Write ``config/backtest/<name>.yaml``: ``phase1_mvp`` with one line changed."""
    text = (project / "config" / "backtest" / "phase1_mvp.yaml").read_text()
    assert old in text
    (project / "config" / "backtest" / f"{name}.yaml").write_text(text.replace(old, new))


def fail(*args: str) -> str:
    """Run the CLI, expect exit code 1, and return everything it printed."""
    result = runner.invoke(app, list(args))
    assert result.exit_code == 1, result.output
    return result.output


def assert_shape(output: str) -> list[str]:
    """Check the error / what to do / detail layout and return the lines."""
    lines = output.strip().splitlines()
    assert lines[0].startswith("error: ")
    assert any(line.startswith("what to do: ") for line in lines)
    assert lines[-1].startswith("detail: ")
    return lines


class TestCase1TypoInAName:
    def test_run_typo_suggests_and_lists_without_running_it(self, project: Path) -> None:
        out = fail("run", "histdata_audjpy_sweep", "--no-write")
        assert_shape(out)
        assert "If you meant histdata_audjpy_sweep_2023_2025, run: qtros run " in out
        assert "phase1_mvp" in out  # the list of available backtests
        assert not (project / "results").exists()  # a typo never runs another backtest

    def test_validate_typo(self, project: Path) -> None:
        out = fail("validate", "phase1_mv")
        assert_shape(out)
        assert "If you meant phase1_mvp, run: qtros validate phase1_mvp" in out

    def test_wrong_yaml_path(self, project: Path) -> None:
        out = fail("validate", "config/backtest/nope.yaml")
        assert_shape(out)
        assert "nope.yaml" in out and "phase1_mvp" in out

    def test_ingest_unknown_source_lists_sources(self, project: Path) -> None:
        out = fail("ingest", "histdata")
        assert_shape(out)
        assert "If you meant histdata_audjpy_m1, run: qtros ingest histdata_audjpy_m1" in out
        assert "dukascopy_m5" in out


class TestCase2BadReference:
    def test_names_the_file_the_setting_and_the_alternatives(self, project: Path) -> None:
        edit_backtest(project, "badref", "risk_ref: phase1_baseline", "risk_ref: phase1_baselin")
        out = fail("validate", "badref")
        assert_shape(out)
        assert "config/backtest/badref.yaml sets risk_ref to" in out
        assert "Closest match: phase1_baseline" in out
        assert "propfirm_eval" in out

    def test_other_id_settings_are_covered_too(self, project: Path) -> None:
        edit_backtest(project, "badfeat", "feature_set_id: baseline_v1", "feature_set_id: nope")
        out = fail("validate", "badfeat")
        assert "sets feature_set_id to" in out and "asian_sweep_v1" in out


class TestCase3MissingData:
    def test_no_warehouse_points_to_check_and_ingest(self, project: Path) -> None:
        out = fail("run", "histdata_audjpy_2023_2025", "--no-write", "--log-level", "ERROR")
        assert_shape(out)
        assert "There is no warehouse file" in out
        assert "qtros check" in out and "qtros ingest histdata_audjpy_m1" in out

    def test_range_without_bars(self, project: Path) -> None:
        empty = project / "empty.duckdb"
        with WarehouseStore(empty) as store:
            store.initialize_schema()
        out = fail(
            "run", "phase1_mvp", "--warehouse", str(empty), "--no-write", "--log-level", "ERROR"
        )
        assert_shape(out)
        assert "holds no AUDJPY M5 bars between 2022-01-01 and 2024-12-31" in out
        assert "qtros check" in out and "qtros ingest dukascopy_m5" in out
        assert "no bars stored" in out  # the technical detail is still there


class TestCase4Warehouse:
    def test_damaged_file_says_how_to_rebuild(self, project: Path) -> None:
        bad = project / "bad.duckdb"
        bad.write_text("this is not a database")
        out = fail("run", "phase1_mvp", "--warehouse", str(bad), "--log-level", "ERROR")
        assert_shape(out)
        assert "damaged" in out
        assert f"mv {bad} {bad}.bad" in out
        assert "qtros ingest dukascopy_m5" in out

    def test_locked_file_says_to_close_the_other_program(self, project: Path) -> None:
        path = project / "locked.duckdb"
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import duckdb, sys, time;"
                f"c = duckdb.connect({str(path)!r});"
                "print('ready', flush=True); time.sleep(60)",
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline().strip() == "ready"
            out = fail("run", "phase1_mvp", "--warehouse", str(path), "--log-level", "ERROR")
        finally:
            holder.kill()
            holder.wait()
            if holder.stdout is not None:
                holder.stdout.close()
        assert_shape(out)
        assert "locked by another program" in out
        assert "Close any other qtros command or notebook" in out


class TestCase5Ingest:
    def ingest(self, project: Path) -> str:
        return fail(
            "ingest",
            "histdata_audjpy_m1",
            "--warehouse",
            str(project / "data_lake" / "warehouse" / "qtros.duckdb"),
            "--input-root",
            str(project / "data_lake" / "raw"),
            "--log-level",
            "ERROR",
        )

    def raw_folder(self, project: Path) -> Path:
        folder = project / "data_lake" / "raw" / "histdata_audjpy_m1"
        folder.mkdir(parents=True)
        return folder

    def test_missing_raw_folder(self, project: Path) -> None:
        out = self.ingest(project)
        assert_shape(out)
        assert "raw-data folder for histdata_audjpy_m1 does not exist" in out
        assert "mkdir -p" in out

    def test_folder_holding_only_a_zip_says_to_unzip(self, project: Path) -> None:
        (self.raw_folder(project) / "DAT_ASCII_AUDJPY_M1_2023.zip").write_bytes(b"PK")
        out = self.ingest(project)
        assert_shape(out)
        assert "1 .zip file(s)" in out and "Unzip" in out

    def test_wrong_format_says_which_layout_is_expected(self, project: Path) -> None:
        (self.raw_folder(project) / "DAT_ASCII_AUDJPY_M1_2023.csv").write_text(
            "Date,Open,High,Low,Close\n2023-01-02,1,2,3,4,5\n"
        )
        out = self.ingest(project)
        assert_shape(out)
        assert "not in the format this data source expects" in out
        assert "separated by `;`" in out and "no header row" in out
        assert "time, open, high, low, close" in out


class TestCase6ConfigMistakes:
    def test_unquoted_decimal(self, project: Path) -> None:
        edit_backtest(project, "b", 'initial_cash: "100000"', "initial_cash: 100000.5")
        out = fail("validate", "b")
        assert_shape(out)
        assert 'initial_cash: "100000.5"' in out and "quotes" in out

    def test_end_date_before_start(self, project: Path) -> None:
        edit_backtest(project, "b", "start: 2022-01-01", "start: 2025-01-01")
        out = fail("validate", "b")
        assert_shape(out)
        assert "`date_range` ends on or before the day it starts" in out
        assert "date_range.end" in out

    def test_misspelled_key_suggests_the_valid_one(self, project: Path) -> None:
        edit_backtest(project, "b", "\nrisk_ref:", "\nrisk_reff:")
        out = fail("validate", "b")
        assert_shape(out)
        assert "rename `risk_reff` to `risk_ref`" in out
        assert "`risk_ref` is missing" not in out  # the misspelling already explains it

    def test_broken_yaml_shows_line_and_column(self, project: Path) -> None:
        edit_backtest(project, "b", "run_label: phase1-mvp-audjpy-baseline", "run_label: [oops")
        out = fail("validate", "b")
        assert_shape(out)
        assert "line 4, column" in out
        assert "run_label: [oops" in out  # the line above, where the slip really is

    def test_unknown_strategy_id_lists_the_known_ones(self, project: Path) -> None:
        edit_backtest(project, "b", "strategy_id: vwap_pullback", "strategy_id: vwap_pullbak")
        out = fail("validate", "b")
        assert_shape(out)
        assert "Closest match: vwap_pullback" in out
        assert "audjpy_asian_sweep" in out


class TestCase7WrongFolder:
    def test_says_to_change_into_the_project_folder(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        out = fail("run", "phase1_mvp", "--log-level", "ERROR")
        assert_shape(out)
        assert "cd" in out and "project folder" in out
        assert "--config-root" in out


class TestCase8LogOptions:
    def test_bad_level_is_one_clean_error_not_a_traceback(self, project: Path) -> None:
        out = fail("validate", "phase1_mvp", "--log-level", "LOUD")
        assert_shape(out)
        assert "Traceback" not in out
        assert "Use one of: DEBUG, INFO, WARNING, ERROR" in out

    def test_bad_format(self, project: Path) -> None:
        out = fail("validate", "phase1_mvp", "--log-format", "xml")
        assert "Use one of: console, json" in out

    def test_lowercase_level_is_pointed_out(self, project: Path) -> None:
        out = fail("run", "phase1_mvp", "--log-level", "info")
        assert "Did you mean INFO?" in out


class TestCase9LoggingOrder:
    @pytest.mark.parametrize("command", ["run", "ingest"])
    def test_no_internal_debug_lines_at_the_default_level(
        self, project: Path, command: str
    ) -> None:
        """A fresh process: strategies register at import, so order matters."""
        package_parent = Path(qtros.__file__).resolve().parent.parent
        target = "phase1_mvp" if command == "run" else "dukascopy_m5"
        proc = subprocess.run(
            [sys.executable, "-m", "qtros.cli", command, target, "--warehouse", "nothing.duckdb"],
            capture_output=True,
            text=True,
            cwd=project,
            env={"PYTHONPATH": str(package_parent), "PATH": ""},
            check=False,
        )
        assert "transform_registered" not in proc.stdout + proc.stderr
        assert "Traceback" not in proc.stderr


class TestCase10Registry:
    def make_results(self, project: Path) -> Path:
        warehouse = project / "wh.duckdb"
        populate(warehouse, synthetic_bars())
        result = runner.invoke(
            app,
            [
                "run",
                "phase1_mvp",
                "--warehouse",
                str(warehouse),
                "--results-root",
                str(project / "results"),
                "--no-render",
                "--repo-root",
                str(project),
                "--log-level",
                "ERROR",
            ],
        )
        assert result.exit_code == 0, result.output
        return project / "results"

    def test_refuses_to_replace_a_registry_with_an_empty_one(self, project: Path) -> None:
        (project / "docs").mkdir()
        (project / "docs" / "registry.json").write_text('[{"run_id": "a"}, {"run_id": "b"}]')
        (project / "docs" / "registry.md").write_text("old table")
        out = fail("registry")
        assert_shape(out)
        assert "lists 2" in out and "wrong folder" in out and "nothing was changed" in out
        assert (project / "docs" / "registry.md").read_text() == "old table"
        assert json.loads((project / "docs" / "registry.json").read_text())[0]["run_id"] == "a"

    def test_first_ever_build_with_no_runs_still_works(self, project: Path) -> None:
        result = runner.invoke(app, ["registry"])
        assert result.exit_code == 0, result.output
        assert "runs          0" in result.output

    def test_warns_when_runs_would_be_dropped(self, project: Path) -> None:
        results = self.make_results(project)
        (project / "docs").mkdir()
        (project / "docs" / "registry.json").write_text('[{"run_id": "gone_run"}]')
        result = runner.invoke(app, ["registry", "--results-root", str(results)])
        assert result.exit_code == 0, result.output
        assert "the old registry listed 1 run that" in result.output
        assert "runs          1" in result.output


class TestCase11CoverageRefusal:
    def test_names_the_flag_and_the_consequence(self, project: Path) -> None:
        gappy = project / "gappy.duckdb"
        populate(gappy, synthetic_bars(), with_gap=True)
        edit_backtest(project, "gap", "start: 2022-01-01", "start: 2024-01-08")
        text = (project / "config" / "backtest" / "gap.yaml").read_text()
        (project / "config" / "backtest" / "gap.yaml").write_text(
            text.replace("end: 2024-12-31", "end: 2024-01-12")
        )
        out = fail("run", "gap", "--warehouse", str(gappy), "--no-write", "--log-level", "ERROR")
        assert_shape(out)
        assert "--allow-gaps" in out
        assert "qtros run gap --allow-gaps" in out
        assert "not publishable" in out
        assert "re-run with gaps allowed" in out  # the original technical detail survives


class TestUnknownErrors:
    def test_an_unrecognised_error_keeps_its_text_and_points_to_check(self) -> None:
        lines = render_error(QtrosError("something odd", code=7), GuidanceContext())
        assert lines[0] == "error: something odd [code=7]"
        assert lines[1] == "what to do: Run `qtros check` to look for setup problems."
        assert len(lines) == 2


class TestRepeatedRun:
    def test_second_run_on_the_same_day_points_at_the_first(self, project: Path) -> None:
        bars = project / "bars.duckdb"
        populate(bars, synthetic_bars())
        edit_backtest(project, "again", "end: 2024-12-31", "end: 2024-12-30")
        command = ("run", "again", "--warehouse", str(bars), "--allow-gaps")
        assert runner.invoke(app, [*command]).exit_code == 0
        (saved,) = (project / "results").iterdir()
        out = fail(*command)
        assert_shape(out)
        assert "already run and saved today" in out and saved.name in out
        assert "--no-write" in out and "version number" in out
        assert len(list((project / "results").iterdir())) == 1
        assert runner.invoke(app, [*command, "--no-write"]).exit_code == 0
