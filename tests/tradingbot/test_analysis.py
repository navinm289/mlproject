import math

from conftest import make_bars
from mlproject.tradingbot.analysis import crossovers, indicators, snapshot

# Rise, fall, rise. Already long when warm-up ends (not a cross), then sell, then buy.
CLOSES = list(range(10, 30)) + list(range(30, 10, -1)) + list(range(10, 30))


def test_indicators_columns_and_warmup():
    ind = indicators(make_bars(CLOSES), fast=3, slow=8)
    assert {"sma_fast", "sma_slow", "signal"} <= set(ind.columns)
    assert ind["sma_slow"].iloc[:7].isna().all()
    assert ind["sma_fast"].iloc[2] == 11  # mean(10, 11, 12)


def test_crossovers_types_alternate():
    cross = crossovers(indicators(make_bars(CLOSES), 3, 8))
    assert list(cross["type"]) == ["sell", "buy"]
    assert cross["time"].is_monotonic_increasing


def test_snapshot():
    ind = indicators(make_bars(CLOSES), 3, 8)
    s = snapshot("XYZ", ind)
    assert s.signal == 1 and s.signal_label == "LONG"
    assert s.price == 29
    assert math.isclose(s.change_pct, 29 / 28 - 1)
    assert s.sma_gap_pct > 0
    assert s.last_cross_type == "buy" and s.bars_since_cross >= 0


def test_snapshot_without_cross():
    s = snapshot("FLAT", indicators(make_bars([10.0] * 12), 2, 5))
    assert s.last_cross_type is None and s.signal == 0
