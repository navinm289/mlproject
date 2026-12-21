"""Vectorized backtester.

Model: each symbol gets a target weight of ``signal * position_pct`` of equity.
A signal computed at the close of bar t is traded at that close and earns the
return of bar t+1 (signals are shifted one bar, so there is no look-ahead).
Weights are held at target, which assumes a small rebalance each bar; costs are
charged on changes in target weight only. Cash earns nothing.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .data import Bars
from .strategy import Strategy


def periods_per_year(timeframe: str) -> float:
    tf = timeframe.lower()
    digits = int("".join(ch for ch in tf if ch.isdigit()) or 1)
    if tf.endswith("day"):
        return 252 / digits
    if tf.endswith("week"):
        return 52 / digits
    if tf.endswith("month"):
        return 12 / digits
    if tf.endswith("hour"):
        return 252 * 7 / digits  # 6.5h session -> 7 hourly bars
    if tf.endswith("min"):
        return 252 * 390 / digits
    raise ValueError(f"Bad timeframe {timeframe!r}")


@dataclass
class BacktestResult:
    equity: pd.Series
    benchmark: pd.Series
    weights: pd.DataFrame
    trades: pd.DataFrame
    metrics: dict[str, float] = field(default_factory=dict)
    benchmark_metrics: dict[str, float] = field(default_factory=dict)

    def summary(self) -> str:
        rows = [
            ("Total return", "total_return", "{:.2%}"),
            ("CAGR", "cagr", "{:.2%}"),
            ("Sharpe", "sharpe", "{:.2f}"),
            ("Max drawdown", "max_drawdown", "{:.2%}"),
            ("Exposure", "exposure", "{:.2%}"),
            ("Trades", "trades", "{:.0f}"),
            ("Win rate", "win_rate", "{:.2%}"),
        ]
        start, end = self.equity.index[0], self.equity.index[-1]
        lines = [
            f"Period: {start:%Y-%m-%d} -> {end:%Y-%m-%d} ({len(self.equity)} bars)",
            f"{'':<14}{'Strategy':>12}{'Buy & hold':>12}",
        ]
        for label, key, fmt in rows:
            s = self.metrics.get(key, float("nan"))
            b = self.benchmark_metrics.get(key, float("nan"))
            fs = fmt.format(s) if not math.isnan(s) else "n/a"
            fb = fmt.format(b) if not math.isnan(b) else "n/a"
            lines.append(f"{label:<14}{fs:>12}{fb:>12}")
        return "\n".join(lines)

    def save(self, out_dir: str | Path) -> list[Path]:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        curve = pd.DataFrame({"strategy": self.equity, "buy_and_hold": self.benchmark})
        paths = [out / "equity_curve.csv", out / "trades.csv"]
        curve.to_csv(paths[0], index_label="timestamp")
        self.trades.to_csv(paths[1], index=False)
        try:
            import matplotlib

            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
        except ImportError:
            return paths
        fig, ax = plt.subplots(figsize=(10, 5))
        ax.plot(curve.index, curve["strategy"], label="Strategy", color="#2563eb", linewidth=1.6)
        ax.plot(curve.index, curve["buy_and_hold"], label="Buy & hold", color="#9ca3af", linewidth=1.2)
        ax.set_ylabel("Equity ($)")
        ax.set_title("Backtest equity curve")
        ax.grid(alpha=0.3)
        ax.legend(frameon=False)
        fig.tight_layout()
        png = out / "equity_curve.png"
        fig.savefig(png, dpi=150)
        plt.close(fig)
        paths.append(png)
        return paths


def _metrics(returns: pd.Series, ppy: float) -> dict[str, float]:
    n = len(returns)
    growth = (1 + returns).cumprod()
    total = growth.iloc[-1] - 1 if n else float("nan")
    years = n / ppy if ppy else float("nan")
    cagr = (1 + total) ** (1 / years) - 1 if years and years > 0 and total > -1 else float("nan")
    std = returns.std(ddof=1)
    sharpe = returns.mean() / std * math.sqrt(ppy) if n > 1 and std > 0 else float("nan")
    peak = growth.cummax().clip(lower=1.0)  # starting capital counts as a peak
    drawdown = growth / peak - 1
    return {
        "total_return": float(total),
        "cagr": float(cagr),
        "sharpe": float(sharpe),
        "max_drawdown": float(drawdown.min()),
    }


def _trade_list(closes: pd.DataFrame, positions: pd.DataFrame) -> pd.DataFrame:
    """Round trips per symbol. ``positions`` are the held (already shifted) signals."""
    records = []
    for sym in positions.columns:
        pos = positions[sym]
        rets = closes[sym].pct_change().fillna(0.0)
        run_id = (pos != pos.shift()).cumsum()
        for _, idx in pos.groupby(run_id).groups.items():
            side = pos.loc[idx[0]]
            if side == 0:
                continue
            gross = float(np.prod(1 + side * rets.loc[idx]) - 1)
            entry_bar = closes.index.get_loc(idx[0]) - 1  # traded at the previous close
            records.append(
                {
                    "symbol": sym,
                    "side": "long" if side > 0 else "short",
                    "entry_time": closes.index[entry_bar],
                    "exit_time": idx[-1],
                    "bars": len(idx),
                    "return": gross,
                }
            )
    return pd.DataFrame(records, columns=["symbol", "side", "entry_time", "exit_time", "bars", "return"])


def run_backtest(
    bars: Bars,
    strategy: Strategy,
    position_pct: float,
    initial_capital: float = 100_000.0,
    commission_bps: float = 0.0,
    slippage_bps: float = 0.0,
    timeframe: str = "1Day",
) -> BacktestResult:
    if not bars:
        raise ValueError("No bars to backtest")
    closes = pd.DataFrame({sym: df["close"] for sym, df in bars.items()}).dropna()
    if len(closes) <= strategy.warmup + 1:
        raise ValueError(f"Need more than {strategy.warmup + 1} bars; got {len(closes)}")

    signals = pd.DataFrame(
        {sym: strategy.generate_signals(bars[sym].loc[closes.index]) for sym in closes.columns}
    )
    positions = signals.shift(1).fillna(0).astype(int)  # trade at signal bar's close
    weights = positions * position_pct
    if weights.abs().sum(axis=1).max() > 1 + 1e-9:
        raise ValueError("position_pct x number of symbols exceeds 100% of equity (no leverage)")

    asset_rets = closes.pct_change().fillna(0.0)
    cost_rate = (commission_bps + slippage_bps) / 10_000
    # The weight change happens at the close of the signal bar, so the cost hits
    # the bar on which the signal was generated.
    turnover = signals.mul(position_pct).diff().abs().fillna(signals.abs() * position_pct).sum(axis=1)
    port_rets = (weights * asset_rets).sum(axis=1) - turnover * cost_rate
    equity = initial_capital * (1 + port_rets).cumprod()

    bench_rets = asset_rets.mean(axis=1)  # equal-weight, fully invested
    bench_rets.iloc[0] = -cost_rate  # one-time entry cost
    benchmark = initial_capital * (1 + bench_rets).cumprod()

    ppy = periods_per_year(timeframe)
    trades = _trade_list(closes, positions)
    metrics = _metrics(port_rets, ppy)
    metrics.update(
        exposure=float((weights.abs().sum(axis=1) > 0).mean()),
        trades=float(len(trades)),
        win_rate=float((trades["return"] > 0).mean()) if len(trades) else float("nan"),
    )
    bench = _metrics(bench_rets, ppy)
    bench.update(exposure=1.0, trades=float(len(closes.columns)), win_rate=float("nan"))
    return BacktestResult(equity, benchmark, weights, trades, metrics, bench)
