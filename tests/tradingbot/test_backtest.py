import math

import pandas as pd
import pytest

from conftest import make_bars
from mlproject.tradingbot.backtest import run_backtest
from mlproject.tradingbot.data import CsvDataSource
from mlproject.tradingbot.strategy import SmaCrossover, Strategy


class Fixed(Strategy):
    """Emits a fixed signal list, to test the engine in isolation."""

    def __init__(self, signals):
        self.signals = signals

    def generate_signals(self, bars):
        return pd.Series(self.signals, index=bars.index)


def test_signal_trades_next_bar_no_lookahead():
    # Price doubles on bar 2. A signal that first appears on bar 2 must NOT earn it.
    bars = {"X": make_bars([10, 10, 20, 20])}
    late = run_backtest(bars, Fixed([0, 0, 1, 1]), position_pct=1.0, initial_capital=100)
    assert late.equity.iloc[-1] == pytest.approx(100)
    early = run_backtest(bars, Fixed([0, 1, 1, 1]), position_pct=1.0, initial_capital=100)
    assert early.equity.iloc[-1] == pytest.approx(200)


def test_costs_charged_on_each_weight_change():
    bars = {"X": make_bars([10] * 6)}
    res = run_backtest(bars, Fixed([0, 1, 1, 0, 0, 0]), position_pct=0.5,
                       initial_capital=1000, commission_bps=10, slippage_bps=10)
    # Two changes of 0.5 weight, each costing 20 bps of that 0.5 -> 0.1% each.
    assert res.equity.iloc[-1] == pytest.approx(1000 * (1 - 0.001) ** 2)
    assert res.metrics["trades"] == 1


def test_metrics_on_known_series():
    bars = {"X": make_bars([100, 110, 99, 99])}
    res = run_backtest(bars, Fixed([1, 1, 1, 1]), position_pct=1.0, initial_capital=100)
    # Held from bar 0's close: +10% then -10%.
    assert res.metrics["total_return"] == pytest.approx(-0.01)
    assert res.metrics["max_drawdown"] == pytest.approx(-0.10)
    assert res.trades.iloc[0]["return"] == pytest.approx(-0.01)
    assert res.benchmark.iloc[-1] == pytest.approx(99)


def test_leverage_rejected():
    bars = {s: make_bars([10] * 5) for s in ("A", "B", "C")}
    with pytest.raises(ValueError, match="exceeds 100%"):
        run_backtest(bars, Fixed([1] * 5), position_pct=0.5)


def test_end_to_end_on_fixture(fixture_csv, tmp_path):
    bars = CsvDataSource(fixture_csv).get_bars(["AAA", "BBB"])
    res = run_backtest(bars, SmaCrossover(20, 50), position_pct=0.5, slippage_bps=5)
    assert len(res.equity) == 756
    assert res.metrics["trades"] > 0
    assert 0 < res.metrics["exposure"] < 1
    assert not math.isnan(res.metrics["sharpe"])
    assert "Strategy" in res.summary()
    written = {p.name for p in res.save(tmp_path)}
    assert {"equity_curve.csv", "trades.csv"} <= written
