"""End-to-end: the committed ``config/`` tree → features → run → reconciliation.

This is the first test that exercises the whole Phase 1 path from YAML to a reconciled
ledger. Bars are synthetic — a sine wave with noise-free structure — so the test asserts
on invariants (reconciliation, determinism, provenance) rather than on a PnL figure.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

import polars as pl
import pytest
import yaml

from qtros.configuration import ConfigLoader, ResolvedBacktestConfig, strategy_registry
from qtros.domain.enums import CommissionModel, Timeframe
from qtros.domain.errors import ConfigurationError
from qtros.engine.builder import (
    RunComponents,
    build_run,
    build_transforms,
    compute_features,
    run_from_config,
)

if TYPE_CHECKING:
    from qtros.analytics import PerformanceReport
    from qtros.engine.backtester import BacktestResult

CONFIG_ROOT = Path(__file__).resolve().parent.parent / "config"


class ScoredRun(NamedTuple):
    """A resolved config, its built run graph, the result, and the Layer 5 report."""

    resolved: ResolvedBacktestConfig
    components: RunComponents
    result: BacktestResult
    report: PerformanceReport


def with_test_costs(resolved: ResolvedBacktestConfig) -> ResolvedBacktestConfig:
    """Pin the trading costs, so tests that quote exact money do not move with ``config/``.

    The committed costs are meant to be edited: the owner replaces them with a real
    broker's figures. These are the values the quoted amounts were computed with.
    """
    return resolved.model_copy(
        update={
            "instrument": resolved.instrument.model_copy(
                update={"typical_spread_ticks": Decimal("1.8")}
            ),
            "friction": resolved.friction.model_copy(
                update={
                    "commission_model": CommissionModel.PER_LOT,
                    "commission_value": Decimal("6"),
                }
            ),
        }
    )


def scored_run(scored_at: datetime) -> ScoredRun:
    """Load phase1_mvp at fixed test costs, run it on synthetic bars, and score it."""
    import qtros.alpha.strategies.vwap_pullback  # noqa: F401
    from qtros.analytics import analyze

    resolved = with_test_costs(ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp"))
    components, result = run_from_config(resolved, synthetic_bars())
    return ScoredRun(
        resolved,
        components,
        result,
        analyze(result, resolved, components.calendar, scored_at_utc=scored_at),
    )


@pytest.fixture(scope="module")
def resolved() -> ResolvedBacktestConfig:
    return ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp")


def synthetic_bars(count: int = 900, start: datetime | None = None) -> pl.DataFrame:
    """M5 bars on a slow sine so the z-score strategy actually trades."""
    first = start or datetime(2024, 1, 8, 0, 0, tzinfo=UTC)  # Monday, inside the FX week
    step = Timeframe.M5.duration
    ts, o, h, lo, c, v = [], [], [], [], [], []
    # Amplitude and bar range are chosen so a 2xATR stop sizes to roughly the minimum
    # lot under 1% risk: a flat sine would size to several lots and the G-1 notional cap
    # would (correctly) reject every entry, leaving nothing to reconcile.
    for i in range(count):
        price = 95.0 + 2.0 * math.sin(i / 25.0) + 0.3 * math.sin(i / 3.0)
        nxt = 95.0 + 2.0 * math.sin((i + 1) / 25.0) + 0.3 * math.sin((i + 1) / 3.0)
        ts.append(first + step * i)
        o.append(round(price, 3))
        c.append(round(nxt, 3))
        h.append(round(max(price, nxt) + 0.15, 3))
        lo.append(round(min(price, nxt) - 0.15, 3))
        v.append(1000.0 + (i % 7) * 10)
    return pl.DataFrame(
        {"ts_utc": ts, "open": o, "high": h, "low": lo, "close": c, "volume": v}
    ).with_columns(pl.col("ts_utc").dt.replace_time_zone("UTC"))


class TestConfigTree:
    def test_every_committed_backtest_resolves(self) -> None:
        loader = ConfigLoader(CONFIG_ROOT)
        for path in sorted((CONFIG_ROOT / "backtest").glob("*.yaml")):
            resolved_config = loader.load_backtest(path.stem)
            assert resolved_config.hashes().run_hash

    def test_resolved_tree_is_internally_consistent(self, resolved: ResolvedBacktestConfig) -> None:
        assert resolved.calendar.calendar_id == resolved.instrument.calendar_id
        assert resolved.source.instrument_id == resolved.instrument.instrument_id
        assert resolved.source.timeframe in resolved.strategy.supported_timeframes
        feature_outputs = {
            str(ref.parameters.get("output_column", "")) for ref in resolved.features.transforms
        }
        for name in ("vwap_column", "zscore_column", "atr_column"):
            assert resolved.strategy.parameters[name] in feature_outputs

    def test_referenced_strategy_is_registered(self, resolved: ResolvedBacktestConfig) -> None:
        import qtros.alpha.strategies.vwap_pullback  # noqa: F401 — registration side effect

        assert (
            resolved.strategy.strategy_id,
            resolved.strategy.strategy_version,
        ) in strategy_registry

    def test_hashes_are_stable_across_loads(self, resolved: ResolvedBacktestConfig) -> None:
        again = ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp")
        assert again.hashes() == resolved.hashes()


class TestCommittedCosts:
    @pytest.mark.parametrize(
        "path", sorted((CONFIG_ROOT / "instruments").glob("*.yaml")), ids=lambda p: p.stem
    )
    def test_yen_pair_spreads_are_in_ticks_not_pips(self, path: Path) -> None:
        """A yen pair's pip is 10 ticks; a retail spread under half a pip is a units slip.

        Until 2026-12-17 AUD/JPY was configured at 1.8 ticks, which understated costs
        about tenfold and made every result look better than it was.
        """
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if raw["quote_currency"] != "JPY":
            pytest.skip("not a yen pair")
        pips = Decimal(raw["typical_spread_ticks"]) * Decimal(raw["tick_size"]) / Decimal("0.01")
        assert Decimal("0.5") <= pips <= Decimal("10")


class TestBuilder:
    def test_transforms_build_from_the_feature_set(self, resolved: ResolvedBacktestConfig) -> None:
        transforms = build_transforms(resolved.features)
        assert [t.spec.name for t in transforms] == [
            "true_range",
            "atr",
            "anchored_vwap",
            "rolling_zscore",
        ]

    def test_features_are_sealed_and_audited(self, resolved: ResolvedBacktestConfig) -> None:
        frame = compute_features(resolved, synthetic_bars())
        assert frame.sealed_features is not None
        assert frame.lag_audit is not None and frame.lag_audit.passed
        assert frame.availability_shift_applied == 0
        assert {"atr_14", "vwap_session", "close_zscore_50"} <= set(frame.feature_columns)

    def test_run_graph_is_a_function_of_the_config(self, resolved: ResolvedBacktestConfig) -> None:
        import qtros.alpha.strategies.vwap_pullback  # noqa: F401

        frame = compute_features(resolved, synthetic_bars())
        components = build_run(resolved, frame)
        assert components.strategy.strategy_id == "vwap_pullback"
        assert components.instrument.commission_per_lot == resolved.friction.commission_value
        assert components.ids.issued() == {}
        assert components.hashes == resolved.hashes()

    def test_wrong_strategy_identity_is_refused(self, resolved: ResolvedBacktestConfig) -> None:
        from qtros.alpha.strategies.vwap_pullback import VwapPullback
        from qtros.configuration import StrategyRegistry

        rogue = StrategyRegistry()
        rogue.register("vwap_pullback", "1.0.0", lambda params: VwapPullback(params))
        VwapPullback.strategy_version = "9.9.9"
        try:
            with pytest.raises(ConfigurationError, match="does not identify itself"):
                build_run(resolved, compute_features(resolved, synthetic_bars(300)), registry=rogue)
        finally:
            VwapPullback.strategy_version = "1.0.0"


@pytest.mark.integration
class TestEndToEnd:
    def test_phase1_mvp_runs_and_reconciles(self, resolved: ResolvedBacktestConfig) -> None:
        import qtros.alpha.strategies.vwap_pullback  # noqa: F401

        components, result = run_from_config(resolved, synthetic_bars())
        assert result.reconciliation.passed and result.trusted
        assert result.bars_processed == components.feature_frame.height
        assert result.decisions_taken == result.bars_processed - 2
        assert len(result.fills) > 0, "the reference strategy should trade on a sine wave"
        assert (
            sum((f.cash_delta or Decimal("0")) for f in result.fills)
            == result.final_cash - resolved.backtest.initial_cash
        )
        sealed = components.feature_frame.sealed_features
        assert sealed is not None
        assert result.sealed_columns == tuple(sorted(sealed.features))

    def test_two_runs_from_the_same_config_are_identical(
        self, resolved: ResolvedBacktestConfig
    ) -> None:
        import qtros.alpha.strategies.vwap_pullback  # noqa: F401

        _, first = run_from_config(resolved, synthetic_bars())
        _, second = run_from_config(resolved, synthetic_bars())
        assert [f.fill_id for f in first.fills] == [f.fill_id for f in second.fills]
        assert first.final_cash == second.final_cash
        assert first.equity_curve == second.equity_curve
        assert first.fills and first.fills[0].fill_id.startswith(resolved.hashes().run_id_fragment)

    def test_every_fill_is_adverse_to_its_reference(self, resolved: ResolvedBacktestConfig) -> None:
        import qtros.alpha.strategies.vwap_pullback  # noqa: F401

        _, result = run_from_config(resolved, synthetic_bars())
        for fill in result.fills:
            degradation = (fill.fill_price - fill.reference_price) * fill.direction.sign
            assert degradation >= 0
