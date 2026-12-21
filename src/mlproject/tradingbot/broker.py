"""Broker access. Only Alpaca *paper* trading is supported, by design."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

PAPER_HOST = "paper-api.alpaca.markets"


@dataclass
class AccountSnapshot:
    equity: float
    last_equity: float  # equity at the previous market close
    market_open: bool


class Broker(Protocol):
    def account(self) -> AccountSnapshot: ...

    def positions(self) -> dict[str, int]: ...

    def submit_market_order(self, symbol: str, qty: int, side: str, client_order_id: str) -> str: ...


class PaperBroker:
    """Alpaca paper-trading account. There is deliberately no way to point it at a
    live account: the client is always built with ``paper=True`` and the base URL
    is checked after construction."""

    def __init__(self, api_key: str, secret_key: str, client=None):
        if client is None:
            from alpaca.trading.client import TradingClient

            client = TradingClient(api_key, secret_key, paper=True)
            base_url = str(getattr(client, "_base_url", ""))
            if "PAPER" not in base_url.upper() and PAPER_HOST not in base_url:
                raise RuntimeError(f"Refusing to trade: client is not a paper account ({base_url})")
        self.client = client

    def account(self) -> AccountSnapshot:
        acct = self.client.get_account()
        clock = self.client.get_clock()
        return AccountSnapshot(
            equity=float(acct.equity),
            last_equity=float(acct.last_equity),
            market_open=bool(clock.is_open),
        )

    def positions(self) -> dict[str, int]:
        return {p.symbol: int(float(p.qty)) for p in self.client.get_all_positions()}

    def submit_market_order(self, symbol: str, qty: int, side: str, client_order_id: str) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        if qty <= 0:
            raise ValueError("qty must be positive")
        order = self.client.submit_order(
            MarketOrderRequest(
                symbol=symbol,
                qty=qty,
                side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                time_in_force=TimeInForce.DAY,
                client_order_id=client_order_id,
            )
        )
        return str(order.id)
