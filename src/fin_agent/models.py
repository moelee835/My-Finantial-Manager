"""Plain data types shared by brokers, portfolio math, risk checks and the agent."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    MARKET = "market"  # 시장가
    LIMIT = "limit"    # 지정가


@dataclass
class Holding:
    """One position held in the brokerage account."""
    symbol: str            # 6-digit KRX code, e.g. "005930"
    name: str
    quantity: int          # 보유수량
    sellable_quantity: int  # 매매가능수량 (can be lower than quantity)
    avg_price: float       # 매입단가
    current_price: float   # 현재가

    @property
    def market_value(self) -> float:
        return self.quantity * self.current_price

    @property
    def cost_basis(self) -> float:
        return self.quantity * self.avg_price

    @property
    def pnl(self) -> float:
        return self.market_value - self.cost_basis

    @property
    def pnl_pct(self) -> float:
        return (self.pnl / self.cost_basis * 100) if self.cost_basis else 0.0


@dataclass
class AccountSnapshot:
    """What the broker reports: positions plus cash."""
    holdings: list[Holding]
    cash: float           # 예수금 (D+2 settled estimate)
    buying_power: float   # 주문가능금액


@dataclass
class ManualAsset:
    """Assets outside the brokerage account, entered by hand (예금, 펀드, 채권 등)."""
    name: str
    asset_class: str
    value: float
    note: str = ""


@dataclass
class OrderRequest:
    symbol: str
    side: Side
    quantity: int
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["side"] = self.side.value
        d["order_type"] = self.order_type.value
        return d


@dataclass
class OrderResult:
    ok: bool
    broker_order_no: str | None = None
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
