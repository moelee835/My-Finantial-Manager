"""Aggregate every account + off-broker assets into one view with weights vs. targets."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig
from .models import AccountSnapshot, ManualAsset
from .state import JsonStore


class ManualAssets:
    """예금·펀드·채권 등 증권 계좌 밖 자산 (수동 입력)."""

    def __init__(self, cfg: AppConfig):
        self.store = JsonStore(Path(cfg.data_dir) / "manual_assets.json", lambda: {
            "assets": {m.name: {"asset_class": m.asset_class, "value": m.value, "note": m.note}
                       for m in cfg.manual_assets}
        })

    def list(self) -> list[ManualAsset]:
        return [ManualAsset(name, a["asset_class"], float(a["value"]), a.get("note", ""))
                for name, a in self.store.read()["assets"].items()]

    def upsert(self, name: str, asset_class: str, value: float, note: str = "") -> None:
        def fn(d: dict[str, Any]) -> None:
            if value <= 0:
                d["assets"].pop(name, None)
            else:
                d["assets"][name] = {"asset_class": asset_class, "value": float(value), "note": note}
        self.store.update(fn)


@dataclass
class SymbolPosition:
    symbol: str
    name: str
    asset_class: str
    quantity: int
    value: float
    price: float
    cost_basis: float
    by_account: dict[str, int] = field(default_factory=dict)
    sellable_by_account: dict[str, int] = field(default_factory=dict)
    weight: float = 0.0
    target_weight: float | None = None

    @property
    def drift(self) -> float | None:
        return None if self.target_weight is None else self.weight - self.target_weight


@dataclass
class PortfolioView:
    total_value: float
    snapshots: dict[str, AccountSnapshot]
    positions: dict[str, SymbolPosition]
    manual_assets: list[ManualAsset]
    class_values: dict[str, float]
    class_targets: dict[str, float]

    def weight_of(self, symbol: str) -> float:
        p = self.positions.get(symbol)
        return p.weight if p else 0.0

    def to_dict(self, cfg: AppConfig) -> dict[str, Any]:
        t = self.total_value or 1.0
        accounts = []
        for acc in cfg.accounts:
            s = self.snapshots.get(acc.id)
            if s is None:
                continue
            accounts.append({
                "account_id": acc.id, "name": acc.name, "broker": acc.broker,
                "auto_trading": acc.broker != "manual",
                "cash": round(s.cash), "buying_power": round(s.buying_power),
                "holdings": [{
                    "symbol": h.symbol, "name": h.name, "quantity": h.quantity,
                    "sellable": h.sellable_quantity, "avg_price": round(h.avg_price),
                    "price": round(h.current_price), "value": round(h.market_value),
                    "pnl_pct": round(h.pnl_pct, 2),
                } for h in s.holdings],
            })
        return {
            "total_value": round(self.total_value),
            "accounts": accounts,
            "manual_assets": [{"name": m.name, "asset_class": m.asset_class, "value": round(m.value),
                               "weight_pct": round(m.value / t * 100, 2)} for m in self.manual_assets],
            "by_symbol": [{
                "symbol": p.symbol, "name": p.name, "asset_class": p.asset_class,
                "quantity": p.quantity, "value": round(p.value),
                "weight_pct": round(p.weight * 100, 2),
                "target_pct": None if p.target_weight is None else round(p.target_weight * 100, 2),
                "drift_pct": None if p.drift is None else round(p.drift * 100, 2),
                "by_account": p.by_account,
            } for p in sorted(self.positions.values(), key=lambda p: -p.value)],
            "by_asset_class": [{
                "asset_class": c, "value": round(v), "weight_pct": round(v / t * 100, 2),
                "target_pct": None if c not in self.class_targets else round(self.class_targets[c] * 100, 2),
            } for c, v in sorted(self.class_values.items(), key=lambda kv: -kv[1])],
        }


def build_view(cfg: AppConfig, snapshots: dict[str, AccountSnapshot],
               manual_assets: list[ManualAsset]) -> PortfolioView:
    positions: dict[str, SymbolPosition] = {}
    class_values: dict[str, float] = {}

    def add_class(c: str, v: float) -> None:
        class_values[c] = class_values.get(c, 0.0) + v

    for acc_id, snap in snapshots.items():
        add_class(cfg.cash_asset_class, snap.cash)
        for h in snap.holdings:
            tgt = cfg.target_for(h.symbol)
            p = positions.get(h.symbol)
            if p is None:
                p = positions[h.symbol] = SymbolPosition(
                    h.symbol, tgt.name if tgt else h.name, tgt.asset_class if tgt else "주식",
                    0, 0.0, h.current_price, 0.0)
            p.quantity += h.quantity
            p.value += h.market_value
            p.cost_basis += h.cost_basis
            p.price = h.current_price
            p.by_account[acc_id] = p.by_account.get(acc_id, 0) + h.quantity
            p.sellable_by_account[acc_id] = p.sellable_by_account.get(acc_id, 0) + h.sellable_quantity
            add_class(p.asset_class, h.market_value)

    for m in manual_assets:
        add_class(m.asset_class, m.value)

    # Targets not held yet still appear (weight 0) so the plan can buy them.
    for t in cfg.targets:
        positions.setdefault(t.symbol, SymbolPosition(t.symbol, t.name, t.asset_class, 0, 0.0, 0.0, 0.0))

    total = sum(class_values.values())
    for p in positions.values():
        p.weight = p.value / total if total else 0.0
        tgt = cfg.target_for(p.symbol)
        p.target_weight = tgt.weight if tgt else None

    class_targets = dict(cfg.asset_class_targets)
    if not class_targets:  # derive from symbol targets when not given explicitly
        for t in cfg.targets:
            class_targets[t.asset_class] = class_targets.get(t.asset_class, 0.0) + t.weight

    return PortfolioView(total, snapshots, positions, manual_assets, class_values, class_targets)
