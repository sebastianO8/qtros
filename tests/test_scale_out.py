"""Scale-outs: part off at a first target, then the stop to breakeven (ASS-012).

Prices are round so each expected fill is checkable on paper. Every entry is decided on bar
1 and filled at bar 2's open of 95.000; with a one-tick half-spread and half a tick of
slippage, rounded against the trader, a long's average entry is 95.002 and a short's 94.998.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from qtros.alpha import StrategyBase
from qtros.alpha.strategies.audjpy_asian_sweep import AudJpyAsianSweep, AudJpyAsianSweepScaleOut
from qtros.configuration import ConfigLoader
from qtros.domain.enums import Direction, ExitReason, PathAssumption
from qtros.domain.identifiers import SequentialIdFactory
from qtros.domain.orders import ScaleOut, TradeIntent
from qtros.domain.signals import BarContext, StrategyDecision, StrategyState
from qtros.engine import Backtester, BacktestResult, Portfolio
from qtros.engine.builder import run_from_config
from qtros.execution.broker import SimulatedBroker
from qtros.execution.friction import StandardFrictionModel
from qtros.risk import RiskEngine
from tests.conftest import INITIAL_CASH
from tests.test_asian_sweep import PARAMS, context, ny_winter
from tests.test_backtester import FEATURE, flat_bars, frame_from_bars, limits
from tests.test_builder import CONFIG_ROOT, synthetic_bars

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qtros.domain.instrument import InstrumentSpec

D = Decimal
Bar = tuple[str, str, str, str]
LONG_ENTRY = D("95.002")
MIRROR = D("190")  # Reflects a price around 95.000.


class OneEntry(StrategyBase):
    """Enters once, on bar 1, with the given levels."""

    strategy_id = "one_entry"
    strategy_version = "0.0.1"

    def __init__(self, entry: dict[str, object]) -> None:
        super().__init__({})
        self._entry = entry

    @property
    def required_features(self) -> frozenset[str]:
        return frozenset({FEATURE})

    def evaluate(self, ctx: BarContext, state: StrategyState) -> StrategyDecision:
        intents: tuple[TradeIntent, ...] = ()
        if ctx.bar_index == 1:
            intents = (
                TradeIntent(
                    intent_id="entry",
                    ts_utc=ctx.ts_utc,
                    instrument_id=ctx.instrument_id,
                    mechanism_tag="scripted",
                    **self._entry,  # type: ignore[arg-type]
                ),
            )
        return StrategyDecision(state=state.advanced(), intents=intents)


def flip(price: str | Decimal, direction: Direction) -> Decimal:
    """Return the price as written for a long, or reflected around 95 for a short."""
    return D(price) if direction is Direction.LONG else MIRROR - D(price)


def play(
    instrument: InstrumentSpec,
    bars: Sequence[Bar],
    *,
    direction: Direction = Direction.LONG,
    quantity: str = "0.10",
    stop: str | None = "94.800",
    first: str = "95.200",
    final: str | None = "95.400",
    fraction: str = "0.5",
    breakeven: bool = True,
    path: PathAssumption = PathAssumption.ADVERSE_FIRST,
) -> BacktestResult:
    """Enter at bar 2's open of 95.000, then play ``bars``. Prices are written for a long."""
    entry: dict[str, object] = {
        "direction": direction,
        "requested_quantity": D(quantity),
        "stop_loss": flip(stop, direction) if stop else None,
        "take_profit": flip(final, direction) if final else None,
        "scale_out": ScaleOut(flip(first, direction), D(fraction), breakeven),
    }
    played = []
    for bar in [*flat_bars(3), *bars]:
        o, h, lo, c = (str(flip(p, direction)) for p in bar)
        played.append((o, h, lo, c) if direction is Direction.LONG else (o, lo, h, c))
    ids = SequentialIdFactory("scale001")
    result = Backtester(
        feature_frame=frame_from_bars(played),
        strategy=OneEntry(entry),
        instrument=instrument,
        portfolio=Portfolio(instrument, INITIAL_CASH, ids),
        broker=SimulatedBroker(
            StandardFrictionModel(slippage_ticks=D("0.5")), ids, path_assumption=path
        ),
        risk=RiskEngine(limits(), instrument, ids, initial_equity=INITIAL_CASH),
        ids=ids,
    ).run()
    assert result.reconciliation.passed
    return result


def exits(
    result: BacktestResult, direction: Direction = Direction.LONG
) -> list[tuple[Decimal, Decimal, ExitReason | None]]:
    """Return (quantity, reference price written for a long, reason) for each exit."""
    return [
        (f.quantity, flip(f.reference_price, direction), f.exit_reason)
        for f in result.fills
        if not f.is_entry
    ]


STOP, TARGET = ExitReason.STOP_LOSS, ExitReason.TAKE_PROFIT
HALF = D("0.05")
QUIET: Bar = ("95.100", "95.150", "95.050", "95.100")
REACHES_FIRST: Bar = ("95.100", "95.250", "95.050", "95.200")
BOTH_SIDES = pytest.mark.parametrize("side", [Direction.LONG, Direction.SHORT])


class TestAcrossBars:
    @BOTH_SIDES
    def test_half_off_then_the_final_target(
        self, instrument: InstrumentSpec, side: Direction
    ) -> None:
        bars = [REACHES_FIRST, ("95.200", "95.450", "95.150", "95.400"), QUIET]
        result = play(instrument, bars, direction=side)
        assert exits(result, side) == [(HALF, D("95.200"), TARGET), (HALF, D("95.400"), TARGET)]
        assert len(result.closed_trades) == 1  # two exits, one trade

    @BOTH_SIDES
    def test_half_off_then_stopped_at_the_entry_price(
        self, instrument: InstrumentSpec, side: Direction
    ) -> None:
        bars = [REACHES_FIRST, ("95.200", "95.200", "94.900", "94.950"), QUIET]
        result = play(instrument, bars, direction=side)
        assert exits(result, side) == [(HALF, D("95.200"), TARGET), (HALF, LONG_ENTRY, STOP)]

    def test_the_old_stop_still_holds_before_the_first_target(
        self, instrument: InstrumentSpec
    ) -> None:
        result = play(instrument, [("95.000", "95.100", "94.700", "94.750"), QUIET])
        assert exits(result) == [(D("0.10"), D("94.800"), STOP)]

    def test_a_later_gap_through_breakeven_fills_at_the_open(
        self, instrument: InstrumentSpec
    ) -> None:
        bars: list[Bar] = [REACHES_FIRST, ("94.900", "94.950", "94.850", "94.900"), QUIET]
        assert exits(play(instrument, bars))[1] == (HALF, D("94.900"), STOP)

    def test_without_breakeven_the_old_stop_stays(self, instrument: InstrumentSpec) -> None:
        bars: list[Bar] = [REACHES_FIRST, ("95.100", "95.100", "94.750", "94.800"), QUIET]
        result = play(instrument, bars, breakeven=False)
        assert exits(result)[1] == (HALF, D("94.800"), STOP)

    def test_no_final_target_leaves_the_rest_running(self, instrument: InstrumentSpec) -> None:
        result = play(instrument, [REACHES_FIRST, QUIET], final=None)
        assert exits(result) == [(HALF, D("95.200"), TARGET)]
        assert result.open_trade_at_end is not None


class TestWithinOneBar:
    def test_stop_and_first_target_means_the_stop(self, instrument: InstrumentSpec) -> None:
        result = play(instrument, [("95.100", "95.250", "94.750", "95.100"), QUIET])
        assert exits(result) == [(D("0.10"), D("94.800"), STOP)]

    @BOTH_SIDES
    def test_first_target_and_entry_assumes_the_worse_order(
        self, instrument: InstrumentSpec, side: Direction
    ) -> None:
        bars: list[Bar] = [("95.100", "95.250", "94.950", "95.200"), QUIET]
        result = play(instrument, bars, direction=side)
        assert exits(result, side) == [(HALF, D("95.200"), TARGET), (HALF, LONG_ENTRY, STOP)]

    def test_both_targets_without_touching_the_entry_is_certain(
        self, instrument: InstrumentSpec
    ) -> None:
        result = play(instrument, [("95.100", "95.450", "95.050", "95.300"), QUIET])
        assert exits(result) == [(HALF, D("95.200"), TARGET), (HALF, D("95.400"), TARGET)]

    def test_both_targets_and_the_entry_means_breakeven(self, instrument: InstrumentSpec) -> None:
        result = play(instrument, [("95.100", "95.450", "94.950", "95.300"), QUIET])
        assert exits(result)[1] == (HALF, LONG_ENTRY, STOP)

    def test_open_beyond_both_targets_fills_both_at_the_open(
        self, instrument: InstrumentSpec
    ) -> None:
        result = play(instrument, [("95.500", "95.500", "94.900", "95.000"), QUIET])
        assert exits(result) == [(HALF, D("95.500"), TARGET), (HALF, D("95.500"), TARGET)]

    def test_breakeven_never_fills_above_the_market(self, instrument: InstrumentSpec) -> None:
        """A first target under the entry fill: the moved stop is already through."""
        result = play(instrument, [("95.001", "95.001", "95.001", "95.001")], first="95.001")
        assert exits(result) == [(HALF, D("95.001"), TARGET), (HALF, D("95.001"), STOP)]

    def test_favourable_path_keeps_the_rest_unless_the_close_is_through(
        self, instrument: InstrumentSpec
    ) -> None:
        kind = PathAssumption.FAVOURABLE_FIRST
        held = play(instrument, [("95.100", "95.250", "94.950", "95.200"), QUIET], path=kind)
        assert len(exits(held)) == 1
        through = play(instrument, [("95.100", "95.250", "94.950", "94.960"), QUIET], path=kind)
        assert exits(through)[1] == (HALF, LONG_ENTRY, STOP)


class TestLotSizes:
    def test_half_rounds_down_to_the_lot_grid(self, instrument: InstrumentSpec) -> None:
        result = play(instrument, [REACHES_FIRST, QUIET], quantity="0.05")
        assert exits(result)[0][0] == D("0.02")

    def test_too_small_to_split_still_moves_the_stop(self, instrument: InstrumentSpec) -> None:
        bars: list[Bar] = [REACHES_FIRST, ("95.200", "95.200", "94.900", "94.950"), QUIET]
        result = play(instrument, bars, quantity="0.01")
        assert exits(result) == [(D("0.01"), LONG_ENTRY, STOP)]

    def test_a_remainder_below_the_minimum_lot_is_never_left(
        self, instrument: InstrumentSpec
    ) -> None:
        coarse = replace(instrument, min_lot=D("0.05"))
        bars: list[Bar] = [REACHES_FIRST, ("95.200", "95.450", "95.150", "95.400"), QUIET]
        result = play(coarse, bars, quantity="0.06", fraction="0.9")
        assert exits(result) == [(D("0.06"), D("95.400"), TARGET)]


# --------------------------------------------------------------------------------------
# Against an independent walk along the two simplest paths a bar can take
# --------------------------------------------------------------------------------------


def walked_pnl(points: Sequence[int], stop: int, first: int, final: int) -> Decimal:
    """PnL in ticks per unit of a long from 95.000, walking prices one tick at a time.

    Levels are in ticks from 95.000. The position is two halves; the first point is the open.
    """
    open_halves, pnl, breakeven = 2, 0, 2  # the long entry fill is 2 ticks above 95.000
    price = points[0]
    steps = [price]
    for goal in points[1:]:
        while price != goal:
            price += 1 if goal > price else -1
            steps.append(price)
    for now in steps:
        if open_halves == 2 and now <= stop:
            return D(pnl + 2 * now) / 2
        if open_halves == 2 and now >= first:
            pnl, open_halves, stop = pnl + now, 1, breakeven
        if open_halves == 1 and now <= stop:
            return D(pnl + now) / 2
        if open_halves == 1 and now >= final:
            return D(pnl + now) / 2
    return D(pnl + open_halves * points[-1]) / 2


ticks = st.integers(min_value=-60, max_value=100)


@settings(max_examples=400, deadline=None)
@given(prices=st.lists(ticks, min_size=4, max_size=4), side=st.sampled_from(list(Direction)[:2]))
def test_never_better_than_either_simple_path(prices: list[int], side: Direction) -> None:
    """Under ADVERSE_FIRST no bar may pay more than a path that really fits it would."""
    instrument = replace(
        ConfigLoader(CONFIG_ROOT).load_backtest("phase1_mvp").instrument.to_spec(),
        typical_spread_ticks=D("2"),
    )
    low, *middle, high = sorted(prices)
    o, c = middle if prices[0] < prices[1] else reversed(middle)
    text = [str(D("95") + D(t) / 1000) for t in (o, high, low, c)]
    bar: Bar = (text[0], text[1], text[2], text[3])
    flat: Bar = (text[3],) * 4
    result = play(
        instrument, [bar, flat], direction=side, stop="94.960", first="95.030", final="95.060"
    )
    # Value the book at the bar's close, from reference prices only.
    closed = exits(result, side)
    booked = sum(((p - 95) * 1000 * q / D("0.10") for q, p, _ in closed), D(0))
    left = 1 - sum((q for q, _, _ in closed), D(0)) / D("0.10")
    engine = booked + left * c
    paths = [walked_pnl(p, -40, 30, 60) for p in ((o, low, high, c), (o, high, low, c))]
    assert engine <= min(paths)


# --------------------------------------------------------------------------------------
# The intent and the strategy that uses it
# --------------------------------------------------------------------------------------


class TestIntentValidation:
    @pytest.mark.parametrize("fraction", ["0", "1", "-0.1", "1.5"])
    def test_fraction_must_be_partial(self, fraction: str) -> None:
        with pytest.raises(ValueError, match="exit_fraction"):
            ScaleOut(D("95"), D(fraction))

    def test_price_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="trigger_price"):
            ScaleOut(D("0"), D("0.5"))

    @BOTH_SIDES
    def test_first_target_beyond_the_final_one_is_refused(
        self, instrument: InstrumentSpec, side: Direction
    ) -> None:
        with pytest.raises(ValueError, match="beyond take_profit"):
            play(instrument, [QUIET], direction=side, first="95.500", final="95.400")

    def test_exits_cannot_carry_one(self, instrument: InstrumentSpec) -> None:
        with pytest.raises(ValueError, match="cannot carry"):
            TradeIntent(
                intent_id="x",
                ts_utc=ny_winter(6),
                instrument_id=instrument.instrument_id,
                direction=Direction.SHORT,
                is_exit=True,
                scale_out=ScaleOut(D("95"), D("0.5")),
            )


class TestSweepVersionOneOne:
    def test_same_entry_plus_half_off_at_one_r(self, instrument: InstrumentSpec) -> None:
        params = {**PARAMS, "partial_at_r": "1", "partial_fraction": "0.5"}
        # Risk is 0.125 (see the 1.0.0 test), so 1R from a 95.05 close is 95.175.
        ctx = context(instrument, ny_winter(6), close="95.05", features={"swl": 94.90})
        (old,) = AudJpyAsianSweep(PARAMS).evaluate(ctx, StrategyState()).intents  # type: ignore[arg-type]
        (new,) = AudJpyAsianSweepScaleOut(params).evaluate(ctx, StrategyState()).intents  # type: ignore[arg-type]
        assert old.scale_out is None
        assert new.scale_out == ScaleOut(D("95.175"), D("0.5"), stop_to_breakeven=True)
        assert replace(new, scale_out=None) == old

    def test_committed_config_differs_from_one_zero_only_in_the_exits(self) -> None:
        import qtros.alpha.strategies  # noqa: F401

        loader = ConfigLoader(CONFIG_ROOT)
        old = loader.load_backtest("histdata_audjpy_sweep_validation_2023_2025")
        new = loader.load_backtest("histdata_audjpy_sweep_v1_1_validation_2023_2025")
        added = {"partial_at_r": "1", "partial_fraction": "0.5"}
        assert new.strategy.parameters == {**old.strategy.parameters, **added}
        assert (new.risk, new.friction) == (old.risk, old.friction)
        assert new.backtest.execution == old.backtest.execution
        _, result = run_from_config(new, synthetic_bars(2000))
        assert result.reconciliation.passed
