"""A small stock trading bot: SMA-crossover strategy, backtester and Alpaca paper trading.

Paper trading only. Nothing in this package can place real-money orders.
"""

from .backtest import BacktestResult, run_backtest
from .config import BotConfig, load_config
from .strategy import SmaCrossover, Strategy, build_strategy

__all__ = [
    "BacktestResult",
    "BotConfig",
    "SmaCrossover",
    "Strategy",
    "build_strategy",
    "load_config",
    "run_backtest",
]
