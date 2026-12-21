"""Bot configuration, loaded from a YAML or JSON file.

API keys never live in the config file: they are read from the environment
variables ``ALPACA_API_KEY`` and ``ALPACA_SECRET_KEY``.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

API_KEY_ENV = "ALPACA_API_KEY"
SECRET_KEY_ENV = "ALPACA_SECRET_KEY"

_SECRET_FIELDS = {"api_key", "secret_key", "key", "secret", "paper", "live"}


@dataclass
class StrategyConfig:
    name: str = "sma_crossover"
    params: dict[str, Any] = field(default_factory=lambda: {"fast": 20, "slow": 50})


@dataclass
class BotConfig:
    symbols: list[str] = field(default_factory=lambda: ["SPY"])
    timeframe: str = "1Day"
    strategy: StrategyConfig = field(default_factory=StrategyConfig)

    # Position sizing and risk
    position_pct: float = 0.10  # fraction of equity per symbol when long
    max_position_pct: float = 0.25  # hard cap per symbol
    max_daily_loss_pct: float = 0.03  # stop trading when today's loss exceeds this
    max_orders_per_run: int = 10

    # Backtest
    initial_capital: float = 100_000.0
    commission_bps: float = 0.0
    slippage_bps: float = 5.0
    backtest_start: str | None = None
    backtest_end: str | None = None

    # Live / paper
    lookback_days: int = 200  # history fetched to compute signals
    data_feed: str = "iex"  # free Alpaca feed; "sip" needs a paid plan
    log_dir: str = "logs"

    def __post_init__(self) -> None:
        if isinstance(self.strategy, dict):
            self.strategy = StrategyConfig(**self.strategy)
        self.symbols = [s.strip().upper() for s in self.symbols if s.strip()]
        if not self.symbols:
            raise ValueError("config: 'symbols' must list at least one ticker")
        if not 0 < self.position_pct <= 1:
            raise ValueError("config: 'position_pct' must be in (0, 1]")
        if not 0 < self.max_position_pct <= 1:
            raise ValueError("config: 'max_position_pct' must be in (0, 1]")
        if self.max_daily_loss_pct <= 0:
            raise ValueError("config: 'max_daily_loss_pct' must be positive")
        if self.max_orders_per_run < 1:
            raise ValueError("config: 'max_orders_per_run' must be at least 1")

    @property
    def effective_position_pct(self) -> float:
        return min(self.position_pct, self.max_position_pct)


def load_config(path: str | Path | None) -> BotConfig:
    """Load a config file (``.yaml``/``.yml`` or ``.json``). ``None`` gives defaults."""
    if path is None:
        return BotConfig()
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        try:
            import yaml
        except ImportError as exc:  # pragma: no cover - depends on env
            raise ImportError("Install PyYAML to read YAML configs: pip install pyyaml") from exc
        raw = yaml.safe_load(text) or {}
    else:
        raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: top level must be a mapping")

    bad = _SECRET_FIELDS & set(raw)
    if bad:
        raise ValueError(
            f"{path}: remove {sorted(bad)}. Keys come from the {API_KEY_ENV} / "
            f"{SECRET_KEY_ENV} environment variables, and the bot is paper-only."
        )
    known = {f.name for f in fields(BotConfig)}
    unknown = set(raw) - known
    if unknown:
        raise ValueError(f"{path}: unknown config keys {sorted(unknown)}")
    return BotConfig(**raw)


def alpaca_credentials() -> tuple[str, str]:
    """Return (api_key, secret_key) from the environment, or raise a clear error."""
    key = os.environ.get(API_KEY_ENV)
    secret = os.environ.get(SECRET_KEY_ENV)
    if not key or not secret:
        raise RuntimeError(
            f"Set {API_KEY_ENV} and {SECRET_KEY_ENV} to your Alpaca *paper* account keys."
        )
    return key, secret
