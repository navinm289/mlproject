import json

import pytest

from mlproject.tradingbot.config import BotConfig, load_config
from mlproject.tradingbot.risk import RiskManager, target_quantity


def test_target_quantity():
    assert target_quantity(100_000, 450, 1, 0.10) == 22
    assert target_quantity(100_000, 450, 0, 0.10) == 0
    assert target_quantity(100_000, 450, -1, 0.10) == -22
    assert target_quantity(100, 450, 1, 0.10) == 0


def test_session_checks():
    rm = RiskManager(max_daily_loss_pct=0.03, max_orders_per_run=2, max_position_pct=0.25)
    assert not rm.check_session(100_000, 100_000, market_open=False).ok
    assert not rm.check_session(96_000, 100_000, market_open=True).ok
    assert rm.check_session(98_000, 100_000, market_open=True).ok


def test_order_checks():
    rm = RiskManager(0.03, max_orders_per_run=1, max_position_pct=0.25)
    assert not rm.check_order(100_000, 100, 300, reduces_risk=False).ok  # 30% > 25%
    assert rm.check_order(100_000, 100, 300, reduces_risk=True).ok  # shrinking is fine
    assert rm.check_order(100_000, 100, 200, reduces_risk=False).ok
    rm.record_order()
    assert "order limit" in rm.check_order(100_000, 100, 10, False).reason


def test_load_config_json(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"symbols": ["spy", " qqq"], "position_pct": 0.5, "max_position_pct": 0.2}))
    cfg = load_config(p)
    assert cfg.symbols == ["SPY", "QQQ"]
    assert cfg.effective_position_pct == 0.2


def test_example_yaml_loads():
    cfg = load_config("examples/bot.example.yaml")
    assert cfg.strategy.params == {"fast": 20, "slow": 50}


@pytest.mark.parametrize("raw", [{"api_key": "x"}, {"paper": False}, {"bogus": 1}, {"symbols": []}])
def test_load_config_rejects(tmp_path, raw):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        load_config(p)


def test_defaults_valid():
    assert BotConfig().symbols == ["SPY"]
