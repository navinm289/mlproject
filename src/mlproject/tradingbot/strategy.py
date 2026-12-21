"""Trading strategies. A strategy turns price bars into target positions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import pandas as pd


class Strategy(ABC):
    """Base class. ``generate_signals`` returns one value per bar:
    1 = long, 0 = flat, -1 = short. The value at bar t may use data up to and
    including bar t only; the backtester applies it from bar t+1.
    """

    name: str = "strategy"

    @property
    def warmup(self) -> int:
        """Bars needed before the first meaningful signal."""
        return 0

    @abstractmethod
    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        """``bars`` has at least a ``close`` column, indexed by timestamp."""


class SmaCrossover(Strategy):
    """Long while the fast simple moving average is above the slow one."""

    name = "sma_crossover"

    def __init__(self, fast: int = 20, slow: int = 50, allow_short: bool = False):
        if fast < 1 or slow < 2 or fast >= slow:
            raise ValueError("SmaCrossover needs 1 <= fast < slow")
        self.fast = int(fast)
        self.slow = int(slow)
        self.allow_short = bool(allow_short)

    @property
    def warmup(self) -> int:
        return self.slow

    def generate_signals(self, bars: pd.DataFrame) -> pd.Series:
        close = bars["close"].astype(float)
        fast = close.rolling(self.fast, min_periods=self.fast).mean()
        slow = close.rolling(self.slow, min_periods=self.slow).mean()
        down = -1 if self.allow_short else 0
        signal = pd.Series(0, index=close.index, dtype="int64")
        signal[fast > slow] = 1
        signal[fast < slow] = down
        signal[slow.isna()] = 0  # no signal during warm-up
        return signal.rename("signal")

    def __repr__(self) -> str:
        return f"SmaCrossover(fast={self.fast}, slow={self.slow}, allow_short={self.allow_short})"


STRATEGIES: dict[str, type[Strategy]] = {SmaCrossover.name: SmaCrossover}


def build_strategy(name: str, params: dict[str, Any] | None = None) -> Strategy:
    try:
        cls = STRATEGIES[name]
    except KeyError:
        raise ValueError(f"Unknown strategy {name!r}; known: {sorted(STRATEGIES)}") from None
    return cls(**(params or {}))
