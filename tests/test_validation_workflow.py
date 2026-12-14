"""Validation end to end: warehouse -> parent run, segment runs, scoring, artifacts, registry.

Uses the synthetic-warehouse pattern of ``test_cli_workflow``. The plan is the one the
segment and scoring tests use: one in-sample day, an out-of-sample span, and one
walk-forward window per day, so ``N = 3`` windows and ``N + 2 = 5`` child runs.
"""

from __future__ import annotations

import json
import shutil
from typing import TYPE_CHECKING, Any

import polars as pl
import pytest
import yaml
from typer.testing import CliRunner

from qtros.analytics.validation import WATERMARK_DEVELOPMENT_UNDECLARED
from qtros.cli import app
from qtros.configuration import ConfigLoader, ResolvedBacktestConfig
from qtros.persistence.registry import render_registry_markdown, scan_results
from qtros.workflow import SEGMENTS_DIRECTORY, RunOutcome, execute
from tests.test_builder import CONFIG_ROOT, synthetic_bars
from tests.test_cli_workflow import RUN_AT, populate
from tests.test_segments import SINE_DAYS, plan_over, with_plan

if TYPE_CHECKING:
    from pathlib import Path

WINDOWS = len(SINE_DAYS) - 1
CHILDREN = WINDOWS + 2
DECAY = "oos_sharpe_decay_max_pct"
WFO = "wfo_min_profit_factor"
NORMAL_ARTIFACTS = {
    "manifest.json",
    "config_resolved.yaml",
    "fills.parquet",
    "trades.parquet",
    "equity.parquet",
    "rejected_intents.parquet",
    "risk_events.json",
    "reconciliation.json",
    "performance.json",
    "lag_audit.json",
    "coverage.json",
    "report.html",
}


@pytest.fixture(scope="module")
def base() -> ResolvedBacktestConfig:
    import qtros.alpha.strategies.vwap_pullback  # noqa: F401

    return ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp")


@pytest.fixture(scope="module")
def planned(base: ResolvedBacktestConfig) -> ResolvedBacktestConfig:
    return with_plan(base, plan_over(SINE_DAYS))


@pytest.fixture
def warehouse(tmp_path: Path) -> Path:
    path = tmp_path / "warehouse" / "qtros.duckdb"
    populate(path, synthetic_bars())
    return path


def run(
    resolved: ResolvedBacktestConfig, warehouse: Path, results: Path, **kwargs: Any
) -> RunOutcome:
    return execute(
        resolved, warehouse_path=warehouse, results_root=results, run_at_utc=RUN_AT, **kwargs
    )


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def check(performance: Any, name: str) -> Any:
    return next(c for c in performance["gates"]["checks"] if c["name"] == name)


class TestValidationRun:
    def test_parent_directory_holds_validation_json_and_segment_children(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(planned, warehouse, tmp_path / "results")
        assert outcome.written is not None
        parent = outcome.written.directory
        assert (parent / "validation.json").is_file()
        children = sorted((parent / SEGMENTS_DIRECTORY).iterdir())
        assert len(children) == CHILDREN == len(outcome.segments_written)
        for child in children:
            assert {p.name for p in child.iterdir()} >= NORMAL_ARTIFACTS
            assert not (child / SEGMENTS_DIRECTORY).exists()
            config = yaml.safe_load((child / "config_resolved.yaml").read_text(encoding="utf-8"))
            assert config["backtest"]["segment"]["label"]
            assert config["backtest"].get("validation") is None
            assert read_json(child / "reconciliation.json")["passed"] is True
        parent_config = yaml.safe_load(
            (parent / "config_resolved.yaml").read_text(encoding="utf-8")
        )
        assert parent_config["backtest"].get("segment") is None
        assert parent_config["backtest"]["validation"] is not None

    def test_validation_json_matches_the_directories(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(planned, warehouse, tmp_path / "results")
        assert outcome.written is not None
        parent = outcome.written.directory
        document = read_json(parent / "validation.json")
        directories = {p.name for p in (parent / SEGMENTS_DIRECTORY).iterdir()}
        ids = [s["child_run_id"] for s in document["segments"]]
        assert set(ids) == directories and len(ids) == CHILDREN
        assert [s["label"] for s in document["segments"]] == [
            "in_sample",
            "out_of_sample",
            *(f"wf_{i:02d}" for i in range(1, WINDOWS + 1)),
        ]
        assert document["parent_run_id"] == str(outcome.run_id)
        for entry in document["segments"]:
            manifest = read_json(
                parent / SEGMENTS_DIRECTORY / entry["child_run_id"] / "manifest.json"
            )
            assert manifest["run_hash"] == entry["child_run_hash"]
            assert manifest["trade_count"] == entry["trade_count"]
            assert manifest["bars_processed"] == entry["bars_processed"]
            assert entry["reconciled"] is True
            assert isinstance(entry["net_pnl"], str)
            assert {"thin", "open_at_end", "halted_at_end", "overlaps_development"} <= set(entry)
        assert document["plan"]["min_segment_trades"] == 1
        assert len(document["plan"]["walk_forward"]["windows"]) == WINDOWS
        assert document["wfo_trade_count"] == sum(
            s["trade_count"] for s in document["segments"] if s["label"].startswith("wf_")
        )
        assert document["watermarks"] == [WATERMARK_DEVELOPMENT_UNDECLARED]

    def test_both_gates_are_evaluated_and_the_run_is_watermarked(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(planned, warehouse, tmp_path / "results")
        assert outcome.written is not None
        performance = read_json(outcome.written.directory / "performance.json")
        assert check(performance, DECAY)["verdict"] != "NOT_EVALUATED"
        assert check(performance, WFO)["verdict"] != "NOT_EVALUATED"
        assert performance["gates"]["not_evaluated"] == []
        assert WATERMARK_DEVELOPMENT_UNDECLARED in performance["gates"]["watermarks"]
        assert not outcome.report.gates.publishable
        assert outcome.report.gates.fully_evaluated

    def test_children_are_scored_without_validation(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(planned, warehouse, tmp_path / "results")
        for written in outcome.segments_written:
            performance = read_json(written.directory / "performance.json")
            assert performance["validation"] is None
            assert check(performance, DECAY)["verdict"] == "NOT_EVALUATED"

    def test_coverage_watermark_reaches_every_child(
        self, planned: ResolvedBacktestConfig, tmp_path: Path
    ) -> None:
        bars = synthetic_bars()
        gapped = pl.concat([bars.head(400), bars.tail(450)])  # 50 bars missing on day two
        path = tmp_path / "gap" / "qtros.duckdb"
        populate(path, gapped)
        outcome = run(planned, path, tmp_path / "results", allow_gaps=True)
        assert outcome.written is not None
        assert any("coverage" in w for w in outcome.report.gates.watermarks)
        assert len(outcome.segments_written) == CHILDREN
        for written in outcome.segments_written:
            performance = read_json(written.directory / "performance.json")
            assert any("coverage" in w for w in performance["gates"]["watermarks"])
            assert any("coverage" in w for w in written.manifest.watermarks)

    def test_no_write_runs_and_scores_everything_but_writes_nothing(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        results = tmp_path / "results"
        outcome = run(planned, warehouse, results, write=False)
        assert outcome.written is None and outcome.segments_written == ()
        assert len(outcome.segment_runs) == CHILDREN and outcome.validation is not None
        assert not results.exists() or not list(results.iterdir())

    def test_rerun_is_identical_apart_from_timestamps(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        first = run(planned, warehouse, tmp_path / "a")
        second = run(planned, warehouse, tmp_path / "b")
        assert first.written is not None and second.written is not None
        assert first.written.directory.name == second.written.directory.name
        text_a = (first.written.directory / "validation.json").read_text(encoding="utf-8")
        text_b = (second.written.directory / "validation.json").read_text(encoding="utf-8")
        assert text_a == text_b


class TestWithoutValidation:
    def test_a_run_without_a_plan_is_unchanged(
        self, base: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(base, warehouse, tmp_path / "results")
        assert outcome.written is not None and outcome.validation is None
        assert outcome.segment_runs == () and outcome.segments_written == ()
        directory = outcome.written.directory
        assert not (directory / "validation.json").exists()
        assert not (directory / SEGMENTS_DIRECTORY).exists()
        performance = read_json(directory / "performance.json")
        assert performance["validation"] is None
        assert performance["gates"]["not_evaluated"] == [DECAY, WFO]
        assert check(performance, DECAY)["verdict"] == "NOT_EVALUATED"
        assert check(performance, WFO)["verdict"] == "NOT_EVALUATED"
        assert WATERMARK_DEVELOPMENT_UNDECLARED not in performance["gates"]["watermarks"]


class TestReport:
    def test_validation_section_appears_only_when_validation_ran(
        self,
        base: ResolvedBacktestConfig,
        planned: ResolvedBacktestConfig,
        warehouse: Path,
        tmp_path: Path,
    ) -> None:
        with_validation = run(planned, warehouse, tmp_path / "a")
        without = run(base, warehouse, tmp_path / "b")
        assert with_validation.html is not None and without.html is not None
        assert "<h2>Validation" in with_validation.html
        assert "independent run on a fresh account" in with_validation.html
        for label in ("in_sample", "out_of_sample", "wf_01"):
            assert label in with_validation.html
        assert "<script" not in with_validation.html
        assert "http://" not in with_validation.html and "https://" not in with_validation.html
        assert "<h2>Validation" not in without.html
        assert "OOS decay and walk-forward remain NOT_EVALUATED" in without.html or (
            not without.report.gates.publishable
        )

    def test_children_get_their_own_report(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(planned, warehouse, tmp_path / "results")
        for written in outcome.segments_written:
            html = (written.directory / "report.html").read_text(encoding="utf-8")
            assert "<h2>Validation" not in html

    def test_render_can_be_skipped(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        outcome = run(planned, warehouse, tmp_path / "results", render=False)
        assert outcome.written is not None
        assert not (outcome.written.directory / "report.html").exists()
        assert all(not (w.directory / "report.html").exists() for w in outcome.segments_written)


class TestRegistry:
    def test_one_row_per_top_level_run_with_the_validation_fields(
        self, planned: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        results = tmp_path / "results"
        outcome = run(planned, warehouse, results)
        entries = scan_results(results)
        assert [e.run_id for e in entries] == [str(outcome.run_id)]
        entry = entries[0]
        assert entry.fully_evaluated
        assert entry.oos_sharpe_decay is not None and "(" in entry.oos_sharpe_decay
        assert entry.wfo_profit_factor is not None and "(" in entry.wfo_profit_factor
        markdown = render_registry_markdown(entries)
        header = next(line for line in markdown.splitlines() if line.startswith("| Run |"))
        assert header.endswith("| Decision | OOS Decay % | WFO PF |")
        row = next(line for line in markdown.splitlines() if str(outcome.run_id) in line)
        assert row.count("|") == header.count("|")

    def test_old_result_directories_still_load(
        self, base: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        results = tmp_path / "results"
        outcome = run(base, warehouse, results)
        assert outcome.written is not None
        path = outcome.written.directory / "performance.json"
        performance = read_json(path)
        performance.pop("validation")  # a directory from before validation existed
        performance["gates"]["checks"] = [
            c for c in performance["gates"]["checks"] if c["name"] not in {DECAY, WFO}
        ]
        path.write_text(json.dumps(performance), encoding="utf-8")
        (entry,) = scan_results(results)
        assert entry.oos_sharpe_decay is None and entry.wfo_profit_factor is None
        assert not entry.fully_evaluated

    def test_plain_run_reads_not_evaluated_as_none(
        self, base: ResolvedBacktestConfig, warehouse: Path, tmp_path: Path
    ) -> None:
        results = tmp_path / "results"
        run(base, warehouse, results)
        (entry,) = scan_results(results)
        assert entry.oos_sharpe_decay is None and entry.wfo_profit_factor is None
        assert not entry.fully_evaluated
        assert "| n/a | n/a |" in render_registry_markdown((entry,))


class TestCli:
    runner = CliRunner()

    @pytest.fixture
    def config_root(self, tmp_path: Path) -> Path:
        root = tmp_path / "config"
        shutil.copytree(CONFIG_ROOT, root)
        document = yaml.safe_load((root / "backtest" / "phase1_mvp.yaml").read_text("utf-8"))
        document["run_label"] = "phase1-mvp-validation"
        document["validation"] = {
            "in_sample": {"start": "2024-01-08", "end": "2024-01-09"},
            "out_of_sample": {"start": "2024-01-09", "end": "2024-01-11"},
            "min_segment_trades": 1,
            "walk_forward": {
                "windows": [
                    {"start": "2024-01-08", "end": "2024-01-09"},
                    {"start": "2024-01-09", "end": "2024-01-10"},
                    {"start": "2024-01-10", "end": "2024-01-11"},
                ]
            },
        }
        (root / "backtest" / "phase1_mvp_validation.yaml").write_text(
            yaml.safe_dump(document), encoding="utf-8"
        )
        return root

    def invoke(self, target: str, config_root: Path, warehouse: Path, results: Path) -> Any:
        return self.runner.invoke(
            app,
            [
                "run",
                target,
                "--config-root",
                str(config_root),
                "--warehouse",
                str(warehouse),
                "--results-root",
                str(results),
                "--repo-root",
                str(CONFIG_ROOT.parent),
                "--log-level",
                "WARNING",
            ],
        )

    def test_run_echoes_the_validation_summary(
        self, config_root: Path, warehouse: Path, tmp_path: Path
    ) -> None:
        results = tmp_path / "results"
        result = self.invoke("phase1_mvp_validation", config_root, warehouse, results)
        assert result.exit_code == 0, result.output
        assert f"segments      {CHILDREN} run, {CHILDREN} written" in result.output
        assert "oos decay %" in result.output and "wfo pf" in result.output
        assert result.output.count(WATERMARK_DEVELOPMENT_UNDECLARED) == 1
        (parent,) = list(results.iterdir())
        assert len(list((parent / SEGMENTS_DIRECTORY).iterdir())) == CHILDREN

    def test_run_without_a_plan_prints_no_validation_lines(
        self, config_root: Path, warehouse: Path, tmp_path: Path
    ) -> None:
        result = self.invoke("phase1_mvp", config_root, warehouse, tmp_path / "results")
        assert result.exit_code == 0, result.output
        assert "segments" not in result.output and "oos decay" not in result.output
