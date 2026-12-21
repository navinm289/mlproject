"""Position sizing and pre-trade risk checks."""

from __future__ import annotations

import math
from dataclasses import dataclass


def target_quantity(equity: float, price: float, signal: int, position_pct: float) -> int:
    """Whole shares to hold for a signal. Long-only bots pass signals in {0, 1}."""
    if price <= 0 or equity <= 0 or signal == 0:
        return 0
    shares = math.floor(equity * position_pct / price)
    return shares if signal > 0 else -shares


@dataclass
class RiskCheck:
    ok: bool
    reason: str = ""


class RiskManager:
    def __init__(self, max_daily_loss_pct: float, max_orders_per_run: int, max_position_pct: float):
        self.max_daily_loss_pct = max_daily_loss_pct
        self.max_orders_per_run = max_orders_per_run
        self.max_position_pct = max_position_pct
        self.orders_this_run = 0

    def check_session(self, equity: float, last_equity: float, market_open: bool) -> RiskCheck:
        """Run once before any order is placed."""
        if not market_open:
            return RiskCheck(False, "market is closed")
        if last_equity > 0:
            day_change = (equity - last_equity) / last_equity
            if day_change <= -self.max_daily_loss_pct:
                return RiskCheck(
                    False,
                    f"daily loss {day_change:.2%} breaches limit -{self.max_daily_loss_pct:.2%}",
                )
        return RiskCheck(True)

    def check_order(self, equity: float, price: float, resulting_qty: int, reduces_risk: bool) -> RiskCheck:
        """Run before each order. Orders that only shrink a position are always allowed
        by the size cap, but still count toward the per-run order limit."""
        if self.orders_this_run >= self.max_orders_per_run:
            return RiskCheck(False, f"order limit of {self.max_orders_per_run} per run reached")
        if not reduces_risk and equity > 0:
            exposure = abs(resulting_qty) * price / equity
            if exposure > self.max_position_pct + 1e-9:
                return RiskCheck(
                    False, f"position would be {exposure:.2%} of equity (cap {self.max_position_pct:.2%})"
                )
        return RiskCheck(True)

    def record_order(self) -> None:
        self.orders_this_run += 1
