"""One paper-trading pass: fetch bars, compute signals, reconcile positions.

Designed to be run on a schedule (e.g. cron). Each call is independent.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .broker import Broker
from .config import BotConfig
from .data import DataSource
from .risk import RiskManager, target_quantity
from .strategy import build_strategy

log = logging.getLogger(__name__)


@dataclass
class PlannedOrder:
    symbol: str
    side: str
    qty: int
    price: float
    signal: int
    current_qty: int
    target_qty: int
    client_order_id: str
    status: str = "planned"  # planned | submitted | dry_run | blocked | error
    detail: str = ""


@dataclass
class RunReport:
    timestamp: str
    dry_run: bool
    equity: float
    market_open: bool
    halted: str = ""
    signals: dict[str, int] = field(default_factory=dict)
    orders: list[PlannedOrder] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=str)


def _plan(symbol: str, signal: int, price: float, current: int, equity: float, pct: float, now: datetime):
    """Return the order needed to move ``current`` toward the signal, or None.
    An existing position on the right side is left alone (no daily resizing)."""
    if signal > 0 and current > 0 or signal < 0 and current < 0 or signal == 0 and current == 0:
        return None
    target = target_quantity(equity, price, signal, pct)
    delta = target - current
    if delta == 0:
        return None
    side = "buy" if delta > 0 else "sell"
    coid = f"smabot-{symbol}-{now:%Y%m%d}-{side}"
    return PlannedOrder(symbol, side, abs(delta), price, signal, current, target, coid)


def run_once(
    config: BotConfig,
    broker: Broker,
    data: DataSource,
    dry_run: bool = False,
    now: datetime | None = None,
) -> RunReport:
    now = now or datetime.now(timezone.utc)
    strategy = build_strategy(config.strategy.name, config.strategy.params)
    if getattr(strategy, "allow_short", False):
        raise ValueError("Short selling is not supported in paper mode; set allow_short: false")

    acct = broker.account()
    report = RunReport(now.isoformat(), dry_run, acct.equity, acct.market_open)
    risk = RiskManager(config.max_daily_loss_pct, config.max_orders_per_run, config.max_position_pct)

    session = risk.check_session(acct.equity, acct.last_equity, acct.market_open)
    if not session.ok and not (dry_run and session.reason == "market is closed"):
        report.halted = session.reason
        log.warning("No trading this run: %s", session.reason)
        _write_log(config, report)
        return report

    start = now - timedelta(days=config.lookback_days)
    bars = data.get_bars(config.symbols, start, now, config.timeframe)
    positions = broker.positions()

    planned: list[PlannedOrder] = []
    for sym in config.symbols:
        frame = bars.get(sym)
        if frame is None or len(frame) < strategy.warmup:
            log.warning("%s: only %s bars, need %s; skipping", sym, 0 if frame is None else len(frame),
                        strategy.warmup)
            continue
        signal = int(strategy.generate_signals(frame).iloc[-1])
        report.signals[sym] = signal
        price = float(frame["close"].iloc[-1])
        order = _plan(sym, signal, price, positions.get(sym, 0), acct.equity,
                      config.effective_position_pct, now)
        if order:
            planned.append(order)

    planned.sort(key=lambda o: o.side != "sell")  # sells first to free buying power
    for order in planned:
        reduces = abs(order.target_qty) < abs(order.current_qty)
        check = risk.check_order(acct.equity, order.price, order.target_qty, reduces)
        if not check.ok:
            order.status, order.detail = "blocked", check.reason
        elif dry_run:
            order.status = "dry_run"
            risk.record_order()
        else:
            try:
                order.detail = broker.submit_market_order(order.symbol, order.qty, order.side,
                                                          order.client_order_id)
                order.status = "submitted"
            except Exception as exc:  # duplicate client_order_id, rejected, network...
                order.status, order.detail = "error", f"{type(exc).__name__}: {exc}"
            risk.record_order()
        log.info("%s %s %d %s @ ~%.2f %s", order.status.upper(), order.side, order.qty,
                 order.symbol, order.price, order.detail)
        report.orders.append(order)

    _write_log(config, report)
    return report


def _write_log(config: BotConfig, report: RunReport) -> None:
    path = Path(config.log_dir)
    try:
        path.mkdir(parents=True, exist_ok=True)
        with open(path / "runs.jsonl", "a", encoding="utf-8") as fh:
            fh.write(report.to_json() + "\n")
    except OSError as exc:
        log.warning("Could not write run log: %s", exc)
