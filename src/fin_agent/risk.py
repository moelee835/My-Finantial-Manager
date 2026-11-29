"""Deterministic risk guard. The AI never bypasses this: every electronic order goes through `evaluate`.

Outcome per order:
  AUTO       - within all limits, executed immediately
  APPROVAL   - allowed but over a soft limit (amount, daily total, count, auto off) → ask a human
  REJECT     - violates a hard rule (unknown symbol, oversell, concentration, bad price, halted, closed market)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from enum import Enum

from .config import AppConfig
from .ledger import KST, Ledger, now_kst
from .models import AccountSnapshot, OrderRequest, OrderType, Side
from .portfolio import PortfolioView

HALT_FLAG = "trading_halted"


class Decision(str, Enum):
    AUTO = "auto"
    APPROVAL = "approval"
    REJECT = "reject"


@dataclass
class RiskResult:
    decision: Decision
    reasons: list[str] = field(default_factory=list)


def market_open(at: datetime | None = None) -> bool:
    """KRX regular session for market orders: weekdays 09:00-15:20 KST (holidays not modelled)."""
    at = (at or now_kst()).astimezone(KST)
    return at.weekday() < 5 and time(9, 0) <= at.time() <= time(15, 20)


class RiskGuard:
    def __init__(self, cfg: AppConfig, ledger: Ledger):
        self.cfg = cfg
        self.ledger = ledger

    @property
    def halted(self) -> bool:
        return self.ledger.get_flag(HALT_FLAG) is not None

    def hard_checks(self, order: OrderRequest, price: float, snap: AccountSnapshot,
                    view: PortfolioView, at: datetime | None = None) -> list[str]:
        r = self.cfg.risk
        errs: list[str] = []
        if self.halted:
            errs.append("거래 중지(halt) 상태입니다")
        if order.quantity <= 0:
            errs.append("수량은 1주 이상이어야 합니다")
        if price <= 0:
            errs.append("현재가를 확인할 수 없습니다")
        tgt = self.cfg.target_for(order.symbol)
        held = next((h for h in snap.holdings if h.symbol == order.symbol), None)
        if order.side == Side.BUY and tgt is None:
            errs.append(f"{order.symbol}은(는) 목표 포트폴리오에 없는 종목이라 매수할 수 없습니다")
        if order.side == Side.SELL:
            sellable = held.sellable_quantity if held else 0
            if order.quantity > sellable:
                errs.append(f"매도 가능 수량({sellable}주)을 초과합니다")
        if order.order_type == OrderType.LIMIT:
            if not order.limit_price:
                errs.append("지정가 주문에는 가격이 필요합니다")
            elif price > 0 and abs(order.limit_price / price - 1) > r.max_limit_price_deviation:
                errs.append(f"지정가가 현재가 대비 {r.max_limit_price_deviation:.0%} 이상 벗어납니다")
        amount = order.quantity * (order.limit_price or price)
        if order.side == Side.BUY:
            if amount > snap.buying_power:
                errs.append(f"주문가능금액 부족 (필요 {amount:,.0f} / 가능 {snap.buying_power:,.0f})")
            total = view.total_value or 1.0
            post_w = (view.positions[order.symbol].value if order.symbol in view.positions else 0.0) + amount
            if post_w / total > r.max_position_weight:
                errs.append(f"매수 후 비중 {post_w / total:.1%}가 한도 {r.max_position_weight:.0%}를 넘습니다")
        if r.market_hours_only and not market_open(at):
            errs.append("장 운영 시간(평일 09:00~15:20 KST)이 아닙니다")
        return errs

    def evaluate(self, order: OrderRequest, price: float, snap: AccountSnapshot,
                 view: PortfolioView, at: datetime | None = None) -> RiskResult:
        errs = self.hard_checks(order, price, snap, view, at)
        if errs:
            return RiskResult(Decision.REJECT, errs)
        r = self.cfg.risk
        soft: list[str] = []
        amount = order.quantity * (order.limit_price or price)
        used, count = self.ledger.auto_usage_today()
        if not r.auto_execute:
            soft.append("자동 실행이 꺼져 있습니다")
        if amount > r.max_order_amount:
            soft.append(f"1회 자동 한도 {r.max_order_amount:,.0f}원 초과 ({amount:,.0f}원)")
        if used + amount > r.max_daily_amount:
            soft.append(f"일일 자동 한도 초과 (오늘 {used:,.0f} + {amount:,.0f} > {r.max_daily_amount:,.0f})")
        if count + 1 > r.max_orders_per_day:
            soft.append(f"일일 자동 주문 횟수 한도({r.max_orders_per_day}회) 초과")
        return RiskResult(Decision.APPROVAL, soft) if soft else RiskResult(Decision.AUTO, ["한도 이내"])
