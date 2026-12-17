"""The shared half-open date range.

Lives in its own module so that both ``backtest`` and ``validation`` can import it without
a cycle (``BacktestConfig`` embeds a validation plan, and a validation plan is made of date
ranges). ``backtest`` re-exports :class:`DateRangeConfig`, so existing imports keep working.
"""

from __future__ import annotations

from datetime import date

from pydantic import model_validator

from qtros.configuration.models.base import DateOrderError, QtrosConfig


class DateRangeConfig(QtrosConfig):
    """Inclusive start, exclusive end, so adjacent ranges tile without overlap.

    Attributes:
        start: First trading date included.
        end: First date excluded.
    """

    start: date
    end: date

    @model_validator(mode="after")
    def _ordered(self) -> DateRangeConfig:
        """Require a non-empty range."""
        if self.end <= self.start:
            raise DateOrderError("date_range.end must be after date_range.start")
        return self
