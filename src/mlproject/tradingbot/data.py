"""Market data sources. Every source returns ``{symbol: DataFrame}``, each frame
indexed by a tz-aware UTC timestamp with columns open, high, low, close, volume.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Protocol

import pandas as pd

OHLCV = ["open", "high", "low", "close", "volume"]
Bars = dict[str, pd.DataFrame]


class DataSource(Protocol):
    def get_bars(
        self, symbols: list[str], start: datetime | None, end: datetime | None, timeframe: str
    ) -> Bars: ...


def _to_utc(ts: datetime | str | None) -> pd.Timestamp | None:
    if ts is None:
        return None
    t = pd.Timestamp(ts)
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


def _split_long_frame(df: pd.DataFrame, symbols: list[str]) -> Bars:
    out: Bars = {}
    for sym in symbols:
        part = df[df["symbol"] == sym]
        if part.empty:
            have = sorted(df["symbol"].unique())
            raise ValueError(f"No bars found for {sym} (available: {', '.join(map(str, have)) or 'none'})")
        frame = part.set_index("timestamp")[OHLCV].astype(float).sort_index()
        out[sym] = frame[~frame.index.duplicated(keep="last")]
    return out


class CsvDataSource:
    """Reads bars from a CSV with columns timestamp, symbol, open, high, low, close, volume.
    Only daily timeframes are meaningful here; the file is used as-is.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def get_bars(self, symbols, start=None, end=None, timeframe="1Day") -> Bars:
        df = pd.read_csv(self.path)
        missing = {"timestamp", "symbol", *OHLCV} - set(df.columns)
        if missing:
            raise ValueError(f"{self.path}: missing columns {sorted(missing)}")
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        df["symbol"] = df["symbol"].str.upper()
        start_ts, end_ts = _to_utc(start), _to_utc(end)
        if start_ts is not None:
            df = df[df["timestamp"] >= start_ts]
        if end_ts is not None:
            df = df[df["timestamp"] <= end_ts]
        return _split_long_frame(df, symbols)


def parse_timeframe(text: str):
    """'1Day', '1Hour', '15Min' -> alpaca TimeFrame."""
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    units = {"min": TimeFrameUnit.Minute, "hour": TimeFrameUnit.Hour, "day": TimeFrameUnit.Day,
             "week": TimeFrameUnit.Week, "month": TimeFrameUnit.Month}
    digits = "".join(ch for ch in text if ch.isdigit())
    unit = text[len(digits):].lower()
    if not digits or unit not in units:
        raise ValueError(f"Bad timeframe {text!r}; use e.g. 1Day, 1Hour, 15Min")
    return TimeFrame(int(digits), units[unit])


class AlpacaDataSource:
    """Historical bars from Alpaca's market data API (split-adjusted)."""

    def __init__(self, api_key: str, secret_key: str, feed: str = "iex", client=None):
        if client is None:
            from alpaca.data.historical import StockHistoricalDataClient

            client = StockHistoricalDataClient(api_key, secret_key)
        self.client = client
        self.feed = feed

    def get_bars(self, symbols, start=None, end=None, timeframe="1Day") -> Bars:
        from alpaca.data.enums import Adjustment, DataFeed
        from alpaca.data.requests import StockBarsRequest

        request = StockBarsRequest(
            symbol_or_symbols=list(symbols),
            timeframe=parse_timeframe(timeframe),
            start=start,
            end=end,
            adjustment=Adjustment.ALL,
            feed=DataFeed(self.feed),
        )
        df = self.client.get_stock_bars(request).df
        if df.empty:
            raise ValueError("Alpaca returned no bars; check symbols, dates and data feed")
        df = df.reset_index()  # MultiIndex (symbol, timestamp) -> columns
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        return _split_long_frame(df, list(symbols))
