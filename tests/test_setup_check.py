"""``qtros check``: the preflight report a beginner reads before the first run.

Each test builds a throwaway project folder (a copy of ``config/`` plus a synthetic
warehouse) so the real data lake is never touched.
"""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from qtros.cli import app
from qtros.data.store import WarehouseStore
from qtros.domain.enums import Timeframe
from qtros.domain.identifiers import InstrumentId
from qtros.setup_check import SetupReport, Status, run_setup_check
from tests.test_builder import CONFIG_ROOT, synthetic_bars
from tests.test_cli_workflow import populate

if TYPE_CHECKING:
    from pathlib import Path

BACKTEST_TEMPLATE = """\
schema_version: 1
run_label: {label}
instrument_id: AUDJPY
source_id: dukascopy_m5
date_range:
  start: {start}
  end: {end}
feature_set_id: baseline_v1
strategy_ref:
  strategy_id: vwap_pullback
  strategy_version: "1.0.0"
risk_ref: phase1_baseline
friction_ref: retail_fx_typical
execution:
  timing: NEXT_BAR_OPEN
  path_assumption: ADVERSE_FIRST
  zero_volume_policy: REJECT_FILL
  sub_min_lot_policy: REJECT_ORDER
reporting_ref: constitution_v3_2
rng_seed: 0
initial_cash: "100000"
paths:
  results_root: ./results
  warehouse: ./data_lake/warehouse/qtros.duckdb
runtime:
  log_level: INFO
  log_format: json
"""

# The synthetic bars start Monday 2024-01-08 and run for a little over three days.
RANGES = {
    "covered": ("2024-01-08", "2024-01-12"),
    "partial": ("2024-01-08", "2024-03-01"),
    "absent": ("2022-01-03", "2022-02-01"),
}


def snapshot(root: Path) -> dict[str, int | None]:
    """Return every path under ``root`` with its size, to detect any change."""
    return {
        str(p.relative_to(root)): (p.stat().st_size if p.is_file() else None)
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project folder with config, a three-day warehouse and raw files in place."""
    root = tmp_path / "proj"
    shutil.copytree(CONFIG_ROOT, root / "config")
    for old in (root / "config" / "backtest").glob("*.yaml"):
        old.unlink()
    for name, (start, end) in RANGES.items():
        text = BACKTEST_TEMPLATE.format(label=f"label-{name}", start=start, end=end)
        (root / "config" / "backtest" / f"{name}.yaml").write_text(text, encoding="utf-8")
    raw = root / "data_lake" / "raw"
    for source_dir in ("audjpy_m5", "histdata_audjpy_m1"):
        (raw / source_dir).mkdir(parents=True)
    (raw / "audjpy_m5" / "bars.csv").write_text("x\n", encoding="utf-8")
    (raw / "histdata_audjpy_m1" / "DAT_ASCII_AUDJPY_M1_2024.csv").write_text("x\n")
    populate(root / "data_lake" / "warehouse" / "qtros.duckdb", synthetic_bars())
    monkeypatch.chdir(root)
    return root


def check(project: Path) -> SetupReport:
    return run_setup_check(
        config_root=project / "config",
        warehouse_path=project / "data_lake" / "warehouse" / "qtros.duckdb",
        input_root=project / "data_lake" / "raw",
        repo_root=project,
        cwd=project,
    )


def verdicts(report: SetupReport) -> dict[str, bool]:
    return {b.backtest_id: b.ready for b in report.backtests}


def status_of(report: SetupReport, name_part: str) -> Status:
    return next(c.status for c in report.checks if name_part in c.name)


class TestReady:
    def test_covered_backtest_is_ready_and_exit_is_zero(self, project: Path) -> None:
        report = check(project)
        assert verdicts(report)["covered"] is True
        assert report.has_problem is False
        assert report.exit_code == 0
        assert report.next_step == "qtros run covered"

    def test_only_the_loaded_range_is_ready(self, project: Path) -> None:
        report = check(project)
        assert verdicts(report) == {"absent": False, "covered": True, "partial": False}

    def test_partial_range_is_distinguished_from_nothing_loaded(self, project: Path) -> None:
        by_id = {b.backtest_id: b for b in check(project).backtests}
        assert "only part of the range" in by_id["partial"].reason
        assert "2024-01-08" in by_id["partial"].reason
        assert "nothing is loaded" in by_id["absent"].reason
        assert by_id["partial"].fix == "qtros ingest dukascopy_m5"

    def test_a_fair_test_backtest_is_suggested_first(self, project: Path) -> None:
        plan = """validation:
  in_sample: {start: 2024-01-08, end: 2024-01-10}
  out_of_sample: {start: 2024-01-10, end: 2024-01-12}
  min_segment_trades: 1
  walk_forward:
    windows:
      - {start: 2024-01-08, end: 2024-01-10}
      - {start: 2024-01-10, end: 2024-01-12}
"""
        text = BACKTEST_TEMPLATE.format(label="fair", start="2024-01-08", end="2024-01-12")
        target = project / "config" / "backtest" / "zz_fair.yaml"
        target.write_text(text + plan, encoding="utf-8")
        assert check(project).next_step == "qtros run zz_fair"


class TestStoredRange:
    def test_returns_bounds_without_the_optional_pytz_package(self, project: Path) -> None:
        warehouse = project / "data_lake" / "warehouse" / "qtros.duckdb"
        with WarehouseStore(warehouse, read_only=True) as store:
            stored = store.stored_range(InstrumentId("AUDJPY"), Timeframe.M5)
            empty = store.stored_range(InstrumentId("CADJPY"), Timeframe.M5)
        assert stored.row_count > 0
        assert stored.first_ts_utc is not None and stored.last_ts_utc is not None
        assert stored.first_ts_utc < stored.last_ts_utc
        assert (empty.row_count, empty.first_ts_utc, empty.last_ts_utc) == (0, None, None)


class TestNoData:
    def test_no_warehouse_is_a_warning_not_a_problem(self, project: Path) -> None:
        (project / "data_lake" / "warehouse" / "qtros.duckdb").unlink()
        report = check(project)
        assert status_of(report, "Warehouse") is Status.WARN
        assert report.has_problem is False
        assert not any(verdicts(report).values())
        assert report.exit_code == 1
        assert report.next_step == "qtros ingest dukascopy_m5"

    def test_missing_raw_files_say_to_download_first(self, project: Path) -> None:
        (project / "data_lake" / "warehouse" / "qtros.duckdb").unlink()
        shutil.rmtree(project / "data_lake" / "raw" / "audjpy_m5")
        report = check(project)
        assert status_of(report, "Raw data: dukascopy_m5") is Status.WARN
        assert report.has_problem is False
        assert "download" in report.next_step
        assert all(b.needs_download for b in report.backtests)

    def test_unused_source_not_downloaded_does_not_block_a_ready_backtest(
        self, project: Path
    ) -> None:
        shutil.rmtree(project / "data_lake" / "raw" / "histdata_audjpy_m1")
        report = check(project)
        assert status_of(report, "Raw data: histdata_audjpy_m1") is Status.WARN
        assert report.exit_code == 0


class TestBrokenConfig:
    def test_each_broken_file_is_reported_separately(self, project: Path) -> None:
        (project / "config" / "risk" / "phase1_baseline.yaml").write_text("not: [valid", "utf-8")
        (project / "config" / "friction" / "retail_fx_typical.yaml").write_text("{}", "utf-8")
        report = check(project)
        names = [c.name for c in report.checks if c.status is Status.PROBLEM]
        assert any("phase1_baseline.yaml" in n for n in names)
        assert any("retail_fx_typical.yaml" in n for n in names)
        assert report.exit_code == 1
        assert not any(verdicts(report).values())
        assert "phase1_baseline" in report.next_step or "retail_fx_typical" in report.next_step

    def test_one_broken_backtest_does_not_hide_the_others(self, project: Path) -> None:
        (project / "config" / "backtest" / "absent.yaml").write_text("schema_version: 1\n", "utf-8")
        report = check(project)
        assert verdicts(report)["covered"] is True
        assert verdicts(report)["absent"] is False
        assert report.has_problem is True


class TestWrongFolder:
    def test_missing_config_says_to_change_directory(self, tmp_path: Path) -> None:
        report = run_setup_check(config_root=tmp_path / "config", cwd=tmp_path)
        assert status_of(report, "Project folder") is Status.PROBLEM
        assert "cd " in report.next_step
        assert report.backtests == ()
        assert report.exit_code == 1


class TestWarehouseProblems:
    def test_corrupt_file_is_a_problem_with_a_fix_not_a_traceback(self, project: Path) -> None:
        path = project / "data_lake" / "warehouse" / "qtros.duckdb"
        path.write_bytes(b"this is not a database" * 100)
        report = check(project)
        assert status_of(report, "Warehouse") is Status.PROBLEM
        assert "mv " in report.next_step
        assert not any(verdicts(report).values())
        assert report.exit_code == 1

    def test_valid_database_without_bars_table_is_a_problem(self, project: Path) -> None:
        import duckdb

        path = project / "data_lake" / "warehouse" / "qtros.duckdb"
        path.unlink()
        duckdb.connect(str(path)).close()
        report = check(project)
        assert status_of(report, "Warehouse") is Status.PROBLEM


class TestGit:
    @staticmethod
    def git(project: Path, *args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=project,
            check=True,
            capture_output=True,
        )

    def test_clean_tree_is_ok(self, project: Path) -> None:
        self.git(project, "init", "-q")
        self.git(project, "add", "config")
        self.git(project, "commit", "-q", "-m", "init")
        (project / ".gitignore").write_text("data_lake/\n", "utf-8")
        self.git(project, "add", ".gitignore")
        self.git(project, "commit", "-q", "-m", "ignore")
        assert status_of(check(project), "Git") is Status.OK

    def test_uncommitted_changes_warn_that_results_are_untrusted(self, project: Path) -> None:
        self.git(project, "init", "-q")
        self.git(project, "add", "config")
        self.git(project, "commit", "-q", "-m", "init")
        edited = project / "config" / "risk" / "phase1_baseline.yaml"
        edited.write_text(edited.read_text("utf-8") + "# edit\n", "utf-8")
        report = check(project)
        git = next(c for c in report.checks if c.name == "Git")
        assert git.status is Status.WARN
        assert "untrusted" in git.fix
        assert report.exit_code == 0  # a warning never blocks a ready backtest

    def test_not_a_repository_warns(self, project: Path) -> None:
        assert status_of(check(project), "Git") is Status.WARN


class TestPython:
    def test_old_python_is_a_problem(self, project: Path) -> None:
        report = run_setup_check(
            config_root=project / "config",
            warehouse_path=project / "data_lake" / "warehouse" / "qtros.duckdb",
            input_root=project / "data_lake" / "raw",
            repo_root=project,
            cwd=project,
            python_version=(3, 10, 4),
        )
        assert status_of(report, "Python") is Status.PROBLEM
        assert report.exit_code == 1


class TestReadOnly:
    def test_check_creates_and_changes_nothing(self, project: Path, tmp_path: Path) -> None:
        before = snapshot(tmp_path)
        check(project)
        assert snapshot(tmp_path) == before

    def test_check_does_not_create_a_missing_warehouse_or_folders(self, tmp_path: Path) -> None:
        shutil.copytree(CONFIG_ROOT, tmp_path / "config")
        before = snapshot(tmp_path)
        report = run_setup_check(
            config_root=tmp_path / "config",
            warehouse_path=tmp_path / "data_lake" / "warehouse" / "qtros.duckdb",
            input_root=tmp_path / "data_lake" / "raw",
            repo_root=tmp_path,
            cwd=tmp_path,
        )
        assert report.exit_code == 1
        assert snapshot(tmp_path) == before
        assert not (tmp_path / "data_lake").exists()


class TestCommand:
    def test_ready_project_exits_zero_and_prints_the_next_command(self, project: Path) -> None:
        result = CliRunner().invoke(
            app,
            [
                "check",
                "--config-root",
                str(project / "config"),
                "--warehouse",
                str(project / "data_lake" / "warehouse" / "qtros.duckdb"),
                "--input-root",
                str(project / "data_lake" / "raw"),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "Ready to run      covered" in result.output
        assert "Not ready         partial, because only part of the range" in result.output
        assert "Next step: qtros run covered" in result.output

    def test_wrong_folder_exits_one(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(tmp_path)
        result = CliRunner().invoke(app, ["check"])
        assert result.exit_code == 1
        assert "cd " in result.output
