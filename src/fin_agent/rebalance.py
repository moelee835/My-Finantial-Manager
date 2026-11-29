"""Compute the trades that bring each targeted symbol back to its target weight.

Rules
  * Only symbols listed under `targets` are traded; other holdings are reported, never touched.
  * A symbol trades only when |current weight - target| > band and the gap >= min_trade_amount.
  * Sells are planned first (their proceeds fund buys).
  * Routing: the preferred account first, then other auto-trading accounts, then manual accounts
    (manual legs become instructions you execute yourself, e.g. in 삼성증권 mPOP).
  * Each trading account keeps `cash_buffer` uninvested.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, asdict, field
from typing import Any, Callable

from .config import AppConfig
from .models import Side
from .portfolio import PortfolioView


@dataclass
class PlanLeg:
    account_id: str
    symbol: str
    name: str
    side: Side
    quantity: int
    est_price: float
    manual: bool
    reason: str

    @property
    def est_amount(self) -> float:
        return self.quantity * self.est_price

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["side"] = self.side.value
        d["est_amount"] = round(self.est_amount)
        return d


@dataclass
class RebalancePlan:
    total_value: float
    legs: list[PlanLeg] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_value": round(self.total_value),
            "legs": [leg.to_dict() for leg in self.legs],
            "notes": self.notes,
        }


def _account_order(cfg: AppConfig, auto_ids: set[str]) -> list[str]:
    ids = [a.id for a in cfg.accounts]
    pref = cfg.rebalance.preferred_account
    ordered = ([pref] if pref else []) + [i for i in ids if i in auto_ids and i != pref] \
        + [i for i in ids if i not in auto_ids and i != pref]
    return ordered


def plan_rebalance(cfg: AppConfig, view: PortfolioView, auto_ids: set[str],
                   quote: Callable[[str], float]) -> RebalancePlan:
    rb = cfg.rebalance
    plan = RebalancePlan(view.total_value)
    total = view.total_value
    if total <= 0:
        plan.notes.append("총자산이 0입니다.")
        return plan

    order = _account_order(cfg, auto_ids)
    cash = {aid: max(0.0, s.buying_power - rb.cash_buffer) for aid, s in view.snapshots.items()}

    sells: list[tuple[str, int, float, str]] = []
    buys: list[tuple[str, int, float, str, float]] = []
    for p in view.positions.values():
        if p.target_weight is None:
            if p.quantity > 0:
                plan.notes.append(f"{p.name}({p.symbol}): 목표 비중 미설정 - 리밸런싱 대상 아님 (현재 {p.weight:.1%})")
            continue
        gap_w = p.target_weight - p.weight
        if abs(gap_w) <= rb.band:
            continue
        gap_v = gap_w * total
        if abs(gap_v) < rb.min_trade_amount:
            continue
        price = p.price
        if price <= 0:
            try:
                price = quote(p.symbol)
            except Exception as e:
                plan.notes.append(f"{p.name}({p.symbol}): 시세 조회 실패 - {e}")
                continue
        qty = math.floor(abs(gap_v) / price)
        if qty <= 0:
            continue
        why = f"현재 {p.weight:.1%} → 목표 {p.target_weight:.1%} (괴리 {-gap_w:+.1%}p)"
        if gap_v < 0:
            sells.append((p.symbol, qty, price, why))
        else:
            buys.append((p.symbol, qty, price, why, gap_w))

    for symbol, qty, price, why in sells:
        p = view.positions[symbol]
        remaining = qty
        for aid in order:
            avail = p.sellable_by_account.get(aid, 0)
            take = min(remaining, avail)
            if take <= 0:
                continue
            plan.legs.append(PlanLeg(aid, symbol, p.name, Side.SELL, take, price, aid not in auto_ids, why))
            cash[aid] = cash.get(aid, 0.0) + take * price
            remaining -= take
            if remaining == 0:
                break
        if remaining:
            plan.notes.append(f"{p.name}: 매도 가능 수량 부족으로 {remaining}주 미계획")

    for symbol, qty, price, why, _ in sorted(buys, key=lambda b: -b[4]):
        p = view.positions[symbol]
        remaining = qty
        for aid in order:
            if aid not in view.snapshots:
                continue
            afford = math.floor(cash.get(aid, 0.0) / price)
            take = min(remaining, afford)
            if take <= 0 or take * price < rb.min_trade_amount:
                continue
            plan.legs.append(PlanLeg(aid, symbol, p.name, Side.BUY, take, price, aid not in auto_ids, why))
            cash[aid] -= take * price
            remaining -= take
            if remaining == 0:
                break
        if remaining:
            plan.notes.append(f"{p.name}: 현금 부족으로 {remaining}주(약 {remaining * price:,.0f}원) 매수 미계획")

    # Asset-class level check (informational): manual assets like 예금/펀드 can't be traded here.
    for c, tw in view.class_targets.items():
        cw = view.class_values.get(c, 0.0) / total
        if abs(cw - tw) > rb.band:
            plan.notes.append(f"자산군 '{c}': 현재 {cw:.1%} / 목표 {tw:.1%}")
    if not plan.legs:
        plan.notes.append("허용 범위 안에 있어 필요한 매매가 없습니다.")
    return plan
