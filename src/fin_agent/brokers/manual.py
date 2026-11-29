"""Accounts kept by hand (paper trading, or brokers without an API such as 삼성증권).

ManualBroker: holdings/cash live in a JSON file. Orders cannot be sent - the app produces an
instruction, you place it in the broker's own app (e.g. 삼성증권 mPOP), then record the fill.

PaperBroker: same storage, but orders "fill" instantly at the current quote. Useful to try the
auto-trading flow without a real account.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import AccountConfig
from ..models import AccountSnapshot, Holding, OrderRequest, OrderResult, OrderType, Side
from ..state import JsonStore
from .base import PriceProvider


class LedgerAccount:
    def __init__(self, cfg: AccountConfig, data_dir: Path, prices: PriceProvider):
        self.account_id = cfg.id
        self.display_name = cfg.name
        self.prices = prices
        self.store = JsonStore(data_dir / f"account_{cfg.id}.json", lambda: {
            "cash": cfg.initial_cash,
            "holdings": {
                h.symbol: {"name": h.name, "quantity": h.quantity, "avg_price": h.avg_price}
                for h in cfg.initial_holdings
            },
        })

    def get_snapshot(self) -> AccountSnapshot:
        data = self.store.read()
        holdings = []
        for sym, h in data["holdings"].items():
            if h["quantity"] <= 0:
                continue
            try:
                name, price = self.prices.quote(sym)
            except Exception:
                name, price = h["name"], h["avg_price"]
            holdings.append(Holding(sym, h.get("name") or name, int(h["quantity"]), int(h["quantity"]),
                                    float(h["avg_price"]), price))
        return AccountSnapshot(holdings=holdings, cash=float(data["cash"]), buying_power=float(data["cash"]))

    # --- bookkeeping used by fills / chat updates ---
    def apply_fill(self, symbol: str, side: Side, quantity: int, price: float, name: str = "") -> dict[str, Any]:
        def fn(d: dict[str, Any]) -> dict[str, Any]:
            h = d["holdings"].setdefault(symbol, {"name": name or symbol, "quantity": 0, "avg_price": 0.0})
            amount = quantity * price
            if side == Side.BUY:
                total_cost = h["quantity"] * h["avg_price"] + amount
                h["quantity"] += quantity
                h["avg_price"] = total_cost / h["quantity"]
                d["cash"] -= amount
            else:
                if quantity > h["quantity"]:
                    raise ValueError(f"cannot sell {quantity}, only {h['quantity']} held")
                h["quantity"] -= quantity
                d["cash"] += amount
                if h["quantity"] == 0:
                    del d["holdings"][symbol]
            return {"cash": d["cash"], "position": d["holdings"].get(symbol)}
        return self.store.update(fn)

    def set_cash(self, cash: float) -> None:
        self.store.update(lambda d: d.__setitem__("cash", float(cash)))

    def set_holding(self, symbol: str, name: str, quantity: int, avg_price: float) -> None:
        def fn(d: dict[str, Any]) -> None:
            if quantity <= 0:
                d["holdings"].pop(symbol, None)
            else:
                d["holdings"][symbol] = {"name": name, "quantity": int(quantity), "avg_price": float(avg_price)}
        self.store.update(fn)

    def replace_holdings(self, rows: list[dict[str, Any]]) -> int:
        def fn(d: dict[str, Any]) -> int:
            d["holdings"] = {
                r["symbol"]: {"name": r["name"], "quantity": int(r["quantity"]), "avg_price": float(r["avg_price"])}
                for r in rows if int(r["quantity"]) > 0
            }
            return len(d["holdings"])
        return self.store.update(fn)


class ManualBroker(LedgerAccount):
    can_auto_trade = False

    def place_order(self, order: OrderRequest) -> OrderResult:
        return OrderResult(False, message=f"{self.display_name}: API 미지원 계좌 - 수동 주문 지시로 처리하세요")


class PaperBroker(LedgerAccount):
    can_auto_trade = True

    def place_order(self, order: OrderRequest) -> OrderResult:
        name, price = self.prices.quote(order.symbol)
        if order.order_type == OrderType.LIMIT and order.limit_price:
            # Fill only if the limit is marketable; otherwise report as not filled.
            if (order.side == Side.BUY and order.limit_price < price) or \
               (order.side == Side.SELL and order.limit_price > price):
                return OrderResult(False, message=f"paper: limit {order.limit_price} not marketable (price {price})")
            price = order.limit_price
        snap = self.store.read()
        if order.side == Side.BUY and snap["cash"] < order.quantity * price:
            return OrderResult(False, message="paper: insufficient cash")
        try:
            self.apply_fill(order.symbol, order.side, order.quantity, price, name)
        except ValueError as e:
            return OrderResult(False, message=f"paper: {e}")
        return OrderResult(True, broker_order_no="PAPER", message=f"paper fill @ {price:,.0f}",
                           raw={"fill_price": price})
