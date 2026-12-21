"""Indicator and signal summaries used by the dashboard (pure pandas, no UI)."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .strategy import SmaCrossover


def indicators(bars: pd.DataFrame, fast: int, slow: int) -> pd.DataFrame:
    """Bars plus ``sma_fast``, ``sma_slow`` and the strategy ``signal`` column."""
    out = bars.copy()
    close = out["close"].astype(float)
    out["sma_fast"] = close.rolling(fast, min_periods=fast).mean()
    out["sma_slow"] = close.rolling(slow, min_periods=slow).mean()
    out["signal"] = SmaCrossover(fast, slow).generate_signals(out)
    return out


def crossovers(ind: pd.DataFrame) -> pd.DataFrame:
    """Bars where the signal changed: 'buy' when it turns long, 'sell' when it turns flat."""
    valid = ind[ind["sma_slow"].notna()]
    change = valid["signal"].diff()
    rows = valid[change.fillna(0) != 0]
    return pd.DataFrame(
        {
            "time": rows.index,
            "type": ["buy" if c > 0 else "sell" for c in change[change.fillna(0) != 0]],
            "price": rows["close"].astype(float).values,
        }
    )


@dataclass
class Snapshot:
    symbol: str
    time: pd.Timestamp
    price: float
    change_pct: float  # vs previous bar's close
    signal: int
    sma_gap_pct: float  # (fast - slow) / slow; sign shows which side, size how close a cross is
    last_cross_type: str | None
    last_cross_time: pd.Timestamp | None
    bars_since_cross: int | None

    @property
    def signal_label(self) -> str:
        return "LONG" if self.signal > 0 else "FLAT"


def snapshot(symbol: str, ind: pd.DataFrame) -> Snapshot:
    last = ind.iloc[-1]
    prev_close = float(ind["close"].iloc[-2]) if len(ind) > 1 else float("nan")
    price = float(last["close"])
    gap = (
        (last["sma_fast"] - last["sma_slow"]) / last["sma_slow"]
        if pd.notna(last["sma_slow"]) and last["sma_slow"]
        else float("nan")
    )
    crosses = crossovers(ind)
    if len(crosses):
        lc = crosses.iloc[-1]
        lc_type, lc_time = lc["type"], lc["time"]
        since = len(ind) - 1 - ind.index.get_loc(lc_time)
    else:
        lc_type = lc_time = since = None
    return Snapshot(
        symbol=symbol,
        time=ind.index[-1],
        price=price,
        change_pct=price / prev_close - 1 if prev_close else float("nan"),
        signal=int(last["signal"]),
        sma_gap_pct=float(gap),
        last_cross_type=lc_type,
        last_cross_time=lc_time,
        bars_since_cross=since,
    )
