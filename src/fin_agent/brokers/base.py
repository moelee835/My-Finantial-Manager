"""Broker interface. Each configured account is backed by one Broker instance."""
from __future__ import annotations

from typing import Protocol

from ..models import AccountSnapshot, OrderRequest, OrderResult



class PriceProvider(Protocol):
    def quote(self, symbol: str) -> tuple[str, float]:
        """Return (name, current price)."""
        ...


class Broker(Protocol):
    account_id: str
    display_name: str
    #: True when orders can be sent electronically (subject to the risk guard).
    #: False for accounts without an API (e.g. 삼성증권): orders become manual instructions.
    can_auto_trade: bool

    def get_snapshot(self) -> AccountSnapshot: ...

    def place_order(self, order: OrderRequest) -> OrderResult: ...


class BrokerError(RuntimeError):
    pass
