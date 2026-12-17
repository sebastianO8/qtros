"""``qtros compare``: side-by-side runs and fairness warnings.

Run directories are written by hand here (small JSON and YAML files), so each test can
change exactly one thing and see exactly one warning.
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from typer.testing import CliRunner

from qtros.cli import app
from qtros.persistence.compare import (
    CompareError,
    compare_runs,
    list_runs,
    load_run,
    load_runs,
    render_comparison,
    render_listing,
    resolve_run,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from qtros.persistence.compare import Comparison

DATA_HASH = "d" * 64


def _base_config() -> dict[str, Any]:
    return {
        "backtest": {
            "date_range": {"start": "2023-01-01", "end": "2026-01-01"},
            "initial_cash": "100000",
            "instrument_id": "AUDJPY",
            "execution": {"timing": "NEXT_BAR_OPEN"},
        },
        "friction": {"commission_value": "6", "slippage_value": "0.5", "friction_id": "f"},
        "instrument": {"commission_per_lot": "6", "typical_spread_ticks": "1.8"},
        "risk": {"max_drawdown_pct": "10", "risk_per_trade_pct": "1", "risk_limits_id": "r"},
        "reporting": {"gates": {"min_sharpe": "1.3"}, "reporting_id": "c"},
        "source": {"aggregate_to": "M5"},
        "strategy": {"parameters": {"rr_multiple": "2"}},
    }


def make_run(
    root: Path,
    suffix: str,
    *,
    date: str = "20261214",
    strategy: str = "alpha",
    version: str = "1.0.0",
    run_hash: str | None = None,
    trades: int | None = 100,
    net: str = "1000.00",
    trusted: bool = True,
    watermarks: tuple[str, ...] = (),
    data_hash: str = DATA_HASH,
    timeframe: str = "M5",
    events: list[dict[str, Any]] | None = None,
    config: Callable[[dict[str, Any]], None] | None = None,
    with_config: bool = True,
) -> Path:
    """Write one fake run directory and return it."""
    run_id = f"{date}-EXP-{suffix}"
    directory = root / run_id
    directory.mkdir(parents=True)
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "strategy_id": strategy,
        "strategy_version": version,
        "run_hash": run_hash or (suffix * 8)[:64],
        "trusted": trusted,
        "watermarks": list(watermarks),
        "dataset_fingerprint": {
            "content_hash": data_hash,
            "timeframe": timeframe,
            "instrument_id": "AUDJPY",
            "first_ts_utc": "2023-01-01T22:30:00+00:00",
            "last_ts_utc": "2025-12-31T21:55:00+00:00",
        },
    }
    if trades is not None:
        manifest["trade_count"] = trades
    performance = {
        "trades": {
            "trade_count": trades,
            "net_pnl": net,
            "winners": 40,
            "profit_factor": "1.25",
        },
        "drawdown": {"max_drawdown_pct": "8.5", "max_drawdown": "8500.00"},
        "sharpe": {"sharpe": "0.9"},
        "gates": {"overall": "PASS", "checks": []},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest))
    (directory / "performance.json").write_text(json.dumps(performance))
    (directory / "coverage.json").write_text(json.dumps({"accepted_without_watermark": True}))
    (directory / "risk_events.json").write_text(json.dumps(events or []))
    if with_config:
        cfg = _base_config()
        if config:
            config(cfg)
        (directory / "config_resolved.yaml").write_text(yaml.safe_dump(cfg))
    return directory


def compare(root: Path, *suffixes: str) -> Comparison:
    return compare_runs(load_runs(list(suffixes), root))


def warning_text(comparison: Comparison) -> str:
    return "\n".join(comparison.warnings)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "results"


class TestIdMatching:
    def test_last_eight_characters_find_the_run(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        assert resolve_run("aaaa1111", root).name == "20261214-EXP-aaaa1111"

    def test_full_id_and_path_work(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111")
        assert resolve_run("20261214-EXP-aaaa1111", root) == directory
        assert resolve_run(str(directory), root) == directory

    def test_ambiguous_part_lists_the_matches(self, root: Path) -> None:
        make_run(root, "aaaa1111", date="20261012")
        make_run(root, "aaaa1111", date="20261214")
        make_run(root, "bbbb2222")
        with pytest.raises(CompareError) as caught:
            resolve_run("aaaa1111", root)
        message = str(caught.value)
        assert "matches 2 runs" in message
        assert "20261012-EXP-aaaa1111" in message and "20261214-EXP-aaaa1111" in message
        assert "bbbb2222" not in message

    def test_unknown_run_lists_available_runs(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        with pytest.raises(CompareError) as caught:
            resolve_run("ffffffff", root)
        assert "no run matches" in str(caught.value) and "20261214-EXP-aaaa1111" in str(
            caught.value
        )

    def test_same_run_twice_is_refused(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        with pytest.raises(CompareError, match="named twice"):
            load_runs(["aaaa1111", "20261214-EXP-aaaa1111"], root)

    def test_one_run_is_refused(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        with pytest.raises(CompareError, match="at least two"):
            load_runs(["aaaa1111"], root)

    def test_listing_shows_runs_and_an_example(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        text = render_listing(list_runs(root), root)
        assert "20261214-EXP-aaaa1111" in text
        assert "qtros compare aaaa1111 bbbb2222" in text

    def test_listing_example_never_uses_an_ambiguous_ending(self, root: Path) -> None:
        make_run(root, "aaaa1111", date="20261012")
        make_run(root, "aaaa1111", date="20261214")
        make_run(root, "bbbb2222")
        make_run(root, "cccc3333")
        text = render_listing(list_runs(root), root)
        assert "qtros compare bbbb2222 cccc3333" in text

    def test_listing_an_empty_tree_says_so(self, root: Path) -> None:
        assert "No saved runs" in render_listing(list_runs(root), root)


class TestWarnings:
    def test_identical_setup_has_no_warnings_and_names_no_winner(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        comparison = compare(root, "aaaa1111", "bbbb2222")
        assert comparison.warnings == ()
        assert "never picks a winner" in render_comparison(comparison)

    def test_different_dates(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(
            root,
            "bbbb2222",
            config=lambda c: c["backtest"]["date_range"].update(end="2025-01-01"),
        )
        assert "Different dates" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_different_instrument(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", config=lambda c: c["backtest"].update(instrument_id="EURUSD"))
        assert "Different instrument" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_different_bar_size(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", timeframe="M15")
        assert "Different bar size" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_different_data_fingerprint(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", data_hash="e" * 64)
        assert "Different price data" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_different_starting_money(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", config=lambda c: c["backtest"].update(initial_cash="50000"))
        assert "Different starting money" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_different_costs_name_the_setting(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", config=lambda c: c["friction"].update(commission_value="9"))
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "Different costs" in text and "commission_value" in text

    def test_different_risk_settings_name_the_setting(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", config=lambda c: c["risk"].update(max_drawdown_pct="100"))
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "Different risk settings" in text and "max_drawdown_pct" in text

    def test_different_scoring_rules(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(
            root, "bbbb2222", config=lambda c: c["reporting"]["gates"].update(min_sharpe="0.5")
        )
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "Different scoring rules" in text and "gates.min_sharpe" in text

    def test_untrusted_run(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", trusted=False)
        assert "Not trusted: B" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_data_warning(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(
            root, "bbbb2222", watermarks=("data coverage not clean (gaps or anomalies allowed)",)
        )
        assert "Data warning: B" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_stopped_early_from_risk_events(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        halt = {"kind": "DRAWDOWN_HALT", "ts_utc": "2023-03-31T18:00:00+00:00"}
        make_run(root, "bbbb2222", events=[halt])
        comparison = compare(root, "aaaa1111", "bbbb2222")
        assert "Stopped early" in warning_text(comparison)
        assert "2023-03-31" in warning_text(comparison)
        assert "YES (2023-03-31)" in render_comparison(comparison)

    def test_stopped_early_from_watermark_alone(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", watermarks=("risk halt active at end of run",))
        assert "Stopped early" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_small_trade_counts(self, root: Path) -> None:
        make_run(root, "aaaa1111", trades=10)
        make_run(root, "bbbb2222", trades=12)
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "Few trades" in text and "Very different" not in text

    def test_very_different_trade_counts(self, root: Path) -> None:
        make_run(root, "aaaa1111", trades=100)
        make_run(root, "bbbb2222", trades=400)
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "Very different trade counts" in text and "Few trades" not in text

    def test_overlap_with_development_period(self, root: Path) -> None:
        def declare(cfg: dict[str, Any]) -> None:
            cfg["strategy"]["development_period"] = {"start": "2023-01-01", "end": "2024-01-01"}

        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", config=declare)
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "Designed on these dates: the tested dates of B" in text

    def test_overlap_also_covers_a_run_that_never_recorded_its_design_dates(
        self, root: Path
    ) -> None:
        def declare(cfg: dict[str, Any]) -> None:
            cfg["strategy"]["development_period"] = {"start": "2023-01-01", "end": "2024-01-01"}

        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", config=declare)
        make_run(root, "cccc3333", strategy="other")
        text = warning_text(compare(root, "aaaa1111", "bbbb2222", "cccc3333"))
        assert "A tested the same strategy without recording those dates" in text

    def test_trades_below_the_strategys_own_minimum_are_noted(self, root: Path) -> None:
        def floor(cfg: dict[str, Any]) -> None:
            cfg["strategy"]["significance"] = {"min_trades": 400}

        make_run(root, "aaaa1111", trades=212, config=floor)
        make_run(root, "bbbb2222", trades=450, config=floor)
        notes = "\n".join(compare(root, "aaaa1111", "bbbb2222").notes)
        assert "Too few trades to judge: A made 212 of the 400 trades" in notes
        assert "B made" not in notes

    def test_pass_is_not_described_as_proven(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        text = " ".join(render_comparison(compare(root, "aaaa1111", "bbbb2222")).split())
        assert "every check that was run passed" in text
        assert "not proven" in text

    def test_no_overlap_when_dates_are_outside(self, root: Path) -> None:
        def declare(cfg: dict[str, Any]) -> None:
            cfg["strategy"]["development_period"] = {"start": "2020-01-01", "end": "2021-01-01"}

        make_run(root, "aaaa1111", config=declare)
        make_run(root, "bbbb2222", config=declare)
        assert "Designed on" not in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_same_hash_means_same_experiment_repeated(self, root: Path) -> None:
        make_run(root, "aaaa1111", run_hash="1" * 64)
        make_run(root, "bbbb2222", run_hash="1" * 64)
        text = warning_text(compare(root, "aaaa1111", "bbbb2222"))
        assert "same experiment run more than once" in text
        assert "should not happen" not in text

    def test_same_hash_with_different_results_is_flagged(self, root: Path) -> None:
        make_run(root, "aaaa1111", run_hash="1" * 64, net="10.00")
        make_run(root, "bbbb2222", run_hash="1" * 64, net="20.00")
        assert "should not happen" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_only_strategy_differs_is_like_for_like(self, root: Path) -> None:
        make_run(root, "aaaa1111", strategy="alpha")
        make_run(root, "bbbb2222", strategy="beta")
        comparison = compare(root, "aaaa1111", "bbbb2222")
        assert comparison.warnings == ()
        assert "Like for like" in comparison.verdict
        assert "does not show which strategy will do better in future" in comparison.verdict

    def test_same_strategy_with_changed_parameters_is_flagged(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(
            root, "bbbb2222", config=lambda c: c["strategy"]["parameters"].update(rr_multiple="3")
        )
        assert "its own settings differ" in warning_text(compare(root, "aaaa1111", "bbbb2222"))

    def test_several_warnings_say_not_to_rank(self, root: Path) -> None:
        make_run(root, "aaaa1111", trades=10)
        make_run(root, "bbbb2222", trades=500, trusted=False)
        comparison = compare(root, "aaaa1111", "bbbb2222")
        assert len(comparison.warnings) >= 2
        assert "Do not rank them" in comparison.verdict

    def test_no_text_ever_declares_a_winner(self, root: Path) -> None:
        make_run(root, "aaaa1111", net="5000.00")
        make_run(root, "bbbb2222", net="-5000.00")
        text = render_comparison(compare(root, "aaaa1111", "bbbb2222")).lower()
        assert "better strategy" not in text and "wins" not in text and "best run" not in text


class TestOlderAndDamagedRuns:
    def test_missing_config_reads_as_na_not_zero(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222", with_config=False)
        comparison = compare(root, "aaaa1111", "bbbb2222")
        text = render_comparison(comparison)
        assert "no config_resolved.yaml" in "\n".join(comparison.notes)
        assert load_run(root / "20261214-EXP-bbbb2222").starting_cash is None
        net_line = next(line for line in text.splitlines() if line.startswith("Net result"))
        assert net_line.count("+1,000.00") == 2 and net_line.count("(+1.00%)") == 1

    def test_missing_values_print_na(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111", trades=None, with_config=False)
        (directory / "performance.json").write_text(json.dumps({"trades": {}}))
        (directory / "risk_events.json").unlink()
        make_run(root, "bbbb2222")
        text = render_comparison(compare(root, "aaaa1111", "bbbb2222"))
        for label in ("Trades", "Net result", "Biggest fall", "Sharpe", "Stopped early"):
            line = next(ln for ln in text.splitlines() if ln.startswith(label))
            assert "n/a" in line
        assert "Trades                    n/a" in text

    def test_manifest_missing_is_reported_as_damaged(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        (directory / "manifest.json").unlink()
        with pytest.raises(CompareError, match=r"20261214-EXP-aaaa1111 is damaged: manifest.json"):
            load_runs([str(directory), "bbbb2222"], root)

    def test_corrupt_json_is_reported_as_damaged(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111")
        (directory / "performance.json").write_text("{not json")
        with pytest.raises(CompareError, match=r"performance\.json cannot be read"):
            load_run(directory)

    def test_corrupt_optional_file_is_reported_as_damaged(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111")
        (directory / "risk_events.json").write_text("][")
        with pytest.raises(CompareError, match=r"risk_events\.json"):
            load_run(directory)

    def test_manifest_without_required_field_is_damaged(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111")
        manifest = json.loads((directory / "manifest.json").read_text())
        del manifest["run_hash"]
        (directory / "manifest.json").write_text(json.dumps(manifest))
        with pytest.raises(CompareError, match="has no run_hash"):
            load_run(directory)

    def test_garbled_number_is_damaged_not_zero(self, root: Path) -> None:
        directory = make_run(root, "aaaa1111", net="lots")
        with pytest.raises(CompareError, match="number that cannot be read"):
            load_run(directory)

    def test_damaged_run_is_marked_in_the_listing(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        (make_run(root, "bbbb2222") / "manifest.json").unlink()
        assert "damaged" in render_listing(list_runs(root), root)

    def test_directory_without_manifest_given_as_path_is_damaged(self, tmp_path: Path) -> None:
        empty = tmp_path / "somewhere"
        empty.mkdir()
        with pytest.raises(CompareError, match="damaged"):
            load_runs([str(empty), str(empty / "..")], tmp_path / "results")


class TestRendering:
    def test_two_and_three_runs_fit_in_100_columns(self, root: Path) -> None:
        for suffix in ("aaaa1111", "bbbb2222", "cccc3333"):
            make_run(root, suffix, net="-18146.10", trades=212)
        for chosen in (("aaaa1111", "bbbb2222"), ("aaaa1111", "bbbb2222", "cccc3333")):
            text = render_comparison(compare(root, *chosen))
            assert max(len(line) for line in text.splitlines()) <= 100
            assert "Strategy and version" in text and "Profit factor (won/lost)" in text

    def test_many_runs_stay_readable(self, root: Path) -> None:
        suffixes = [f"{chr(97 + i) * 8}" for i in range(5)]
        for suffix in suffixes:
            make_run(root, suffix)
        text = render_comparison(compare(root, *suffixes))
        assert max(len(line) for line in text.splitlines()) <= 100
        assert "\n  E  " in text

    def test_money_and_percent_of_starting_money(self, root: Path) -> None:
        make_run(root, "aaaa1111", net="-4794.46")
        make_run(root, "bbbb2222")
        assert "-4,794.46 (-4.79%)" in render_comparison(compare(root, "aaaa1111", "bbbb2222"))

    def test_comparison_is_read_only(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        before = sorted((p, p.stat().st_mtime_ns) for p in root.rglob("*"))
        render_comparison(compare(root, "aaaa1111", "bbbb2222"))
        assert before == sorted((p, p.stat().st_mtime_ns) for p in root.rglob("*"))

    def test_inputs_are_not_mutated(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        runs = load_runs(["aaaa1111", "bbbb2222"], root)
        snapshot = copy.deepcopy(runs)
        compare_runs(runs)
        assert runs == snapshot


class TestCommand:
    runner = CliRunner()

    def test_compares_two_runs(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        result = self.runner.invoke(
            app, ["compare", "aaaa1111", "bbbb2222", "--results-root", str(root)]
        )
        assert result.exit_code == 0, result.output
        assert "QTROS run comparison" in result.output

    def test_no_arguments_lists_runs(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        make_run(root, "bbbb2222")
        result = self.runner.invoke(app, ["compare", "--results-root", str(root)])
        assert result.exit_code == 0
        assert "qtros compare aaaa1111 bbbb2222" in result.output

    def test_bad_run_is_one_line_error_and_nonzero(self, root: Path) -> None:
        make_run(root, "aaaa1111")
        result = self.runner.invoke(
            app, ["compare", "aaaa1111", "ffffffff", "--results-root", str(root)]
        )
        assert result.exit_code == 1
        assert "no run matches" in result.output
