"""A closed trade carries the mechanism tag of the intent that opened it (Directive 5)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from qtros.domain.enums import Direction
from tests.test_backtester import Script, flat_bars, run

if TYPE_CHECKING:
    from qtros.domain.instrument import InstrumentSpec


class TestMechanismTagReachesTheTrade:
    def test_closed_trade_carries_the_entry_tag(self, instrument: InstrumentSpec) -> None:
        bars = [*flat_bars(2), ("95.000",) * 4, ("95.000",) * 4, ("95.000",) * 4, ("95.000",) * 4]
        result, _ = run(
            instrument,
            bars,
            {
                1: [Script(quantity="0.10")],
                3: [Script(direction=Direction.SHORT, is_exit=True)],
            },
        )
        assert [t.mechanism_tag for t in result.closed_trades] == ["scripted"]

    def test_both_sides_of_a_reversal_are_tagged(self, instrument: InstrumentSpec) -> None:
        bars = [*flat_bars(2), *[("95.000",) * 4] * 6]
        result, _ = run(
            instrument,
            bars,
            {
                1: [Script(quantity="0.30")],
                3: [Script(direction=Direction.SHORT, quantity="0.50")],
                5: [Script(direction=Direction.LONG, is_exit=True)],
            },
        )
        assert [t.mechanism_tag for t in result.closed_trades] == ["scripted", "scripted"]
