from datetime import datetime, timezone

import pytest

from conftest import make_bars
from mlproject.tradingbot.broker import AccountSnapshot, PaperBroker
from mlproject.tradingbot.config import BotConfig
from mlproject.tradingbot.live import run_once

NOW = datetime(2024, 6, 3, 19, 45, tzinfo=timezone.utc)
UP = list(range(1, 21))  # rising: fast SMA above slow at the end -> signal 1
DOWN = list(range(20, 0, -1))  # falling -> signal 0


class FakeBroker:
    def __init__(self, positions=None, equity=100_000, last_equity=100_000, market_open=True, fail=False):
        self._positions = positions or {}
        self._acct = AccountSnapshot(equity, last_equity, market_open)
        self.fail = fail
        self.orders = []

    def account(self):
        return self._acct

    def positions(self):
        return dict(self._positions)

    def submit_market_order(self, symbol, qty, side, client_order_id):
        if self.fail:
            raise RuntimeError("rejected")
        self.orders.append((symbol, qty, side, client_order_id))
        return f"order-{len(self.orders)}"


class FakeData:
    def __init__(self, series):
        self.series = series

    def get_bars(self, symbols, start, end, timeframe):
        return {s: make_bars(self.series[s]) for s in symbols if s in self.series}


def cfg(tmp_path, **kw):
    base = dict(symbols=["AAA", "BBB"], strategy={"name": "sma_crossover", "params": {"fast": 2, "slow": 5}},
                position_pct=0.10, log_dir=str(tmp_path))
    base.update(kw)
    return BotConfig(**base)


def test_buys_on_signal_and_sells_exit(tmp_path):
    broker = FakeBroker(positions={"BBB": 50})
    report = run_once(cfg(tmp_path), broker, FakeData({"AAA": UP, "BBB": DOWN}), now=NOW)
    assert report.signals == {"AAA": 1, "BBB": 0}
    # Sell first, then buy 10% of 100k at $20 = 500 shares.
    assert broker.orders == [
        ("BBB", 50, "sell", "smabot-BBB-20240603-sell"),
        ("AAA", 500, "buy", "smabot-AAA-20240603-buy"),
    ]
    assert (tmp_path / "runs.jsonl").exists()


def test_no_orders_when_already_positioned(tmp_path):
    broker = FakeBroker(positions={"AAA": 123})
    report = run_once(cfg(tmp_path), broker, FakeData({"AAA": UP, "BBB": DOWN}), now=NOW)
    assert broker.orders == [] and report.orders == []


def test_dry_run_sends_nothing_even_when_closed(tmp_path):
    broker = FakeBroker(market_open=False)
    report = run_once(cfg(tmp_path), broker, FakeData({"AAA": UP, "BBB": DOWN}), dry_run=True, now=NOW)
    assert broker.orders == []
    assert [o.status for o in report.orders] == ["dry_run"]


def test_closed_market_halts(tmp_path):
    broker = FakeBroker(market_open=False)
    report = run_once(cfg(tmp_path), broker, FakeData({"AAA": UP}), now=NOW)
    assert report.halted == "market is closed" and broker.orders == []


def test_daily_loss_halts(tmp_path):
    broker = FakeBroker(equity=90_000, last_equity=100_000)
    report = run_once(cfg(tmp_path), broker, FakeData({"AAA": UP}), now=NOW)
    assert "daily loss" in report.halted and broker.orders == []


def test_order_limit_and_errors(tmp_path):
    broker = FakeBroker(fail=True)
    report = run_once(cfg(tmp_path, max_orders_per_run=1), broker,
                      FakeData({"AAA": UP, "BBB": UP}), now=NOW)
    assert [o.status for o in report.orders] == ["error", "blocked"]


def test_short_strategy_refused(tmp_path):
    c = cfg(tmp_path, strategy={"name": "sma_crossover", "params": {"fast": 2, "slow": 5, "allow_short": True}})
    with pytest.raises(ValueError, match="Short"):
        run_once(c, FakeBroker(), FakeData({"AAA": UP}), now=NOW)


def test_paper_broker_uses_paper_endpoint():
    broker = PaperBroker("key", "secret")  # no network call at construction
    assert "PAPER" in str(broker.client._base_url).upper()
