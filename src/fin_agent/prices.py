"""Price lookups: live quotes via Kiwoom when available, otherwise static prices from config."""
from __future__ import annotations

import time

from .brokers.base import BrokerError, PriceProvider


class StaticPrices:
    def __init__(self, prices: dict[str, float], names: dict[str, str] | None = None):
        self.prices = prices
        self.names = names or {}

    def quote(self, symbol: str) -> tuple[str, float]:
        if symbol not in self.prices:
            raise BrokerError(f"no static price for {symbol} (add it under `prices:` in portfolio.yaml)")
        return self.names.get(symbol, symbol), self.prices[symbol]


class CachedPrices:
    """Short-lived cache in front of a provider, with an optional static fallback."""

    def __init__(self, primary: PriceProvider | None, fallback: StaticPrices, ttl: float = 20.0):
        self.primary = primary
        self.fallback = fallback
        self.ttl = ttl
        self._cache: dict[str, tuple[float, str, float]] = {}

    def quote(self, symbol: str) -> tuple[str, float]:
        hit = self._cache.get(symbol)
        if hit and time.monotonic() - hit[0] < self.ttl:
            return hit[1], hit[2]
        if self.primary is not None:
            try:
                name, price = self.primary.quote(symbol)
                self._cache[symbol] = (time.monotonic(), name, price)
                return name, price
            except Exception:
                pass
        return self.fallback.quote(symbol)
