"""PortfolioService: one object that owns brokers, prices, ledger and the risk guard.

Both the AI agent's tools and the human commands (Discord/CLI) call into this. Only human
commands may approve orders, change halt state, or resolve manual instructions as filled by ID
from a button; the agent can record fills the user reports in chat.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

from . import ledger as L
from .brokers.base import Broker, BrokerError
from .brokers.kiwoom import KiwoomBroker, KiwoomClient
from .brokers.manual import LedgerAccount, ManualBroker, PaperBroker
from .config import AppConfig, Secrets
from .ledger import Ledger
from .models import OrderRequest, OrderType, Side
from .portfolio import ManualAssets, PortfolioView, build_view
from .prices import CachedPrices, StaticPrices
from .rebalance import RebalancePlan, plan_rebalance
from .risk import HALT_FLAG, Decision, RiskGuard


class PortfolioService:
    def __init__(self, cfg: AppConfig, secrets: Secrets | None = None,
                 brokers: dict[str, Broker] | None = None, prices: Any = None):
        self.cfg = cfg
        data_dir = Path(cfg.data_dir)
        self.ledger = Ledger(data_dir / "ledger.sqlite3")
        self.risk = RiskGuard(cfg, self.ledger)
        self.manual_assets = ManualAssets(cfg)
        names = {t.symbol: t.name for t in cfg.targets}
        static = StaticPrices(cfg.static_prices, names)

        if brokers is not None:
            self.brokers = brokers
            self.prices = prices or static
            return

        self.brokers = {}
        live_quotes = None
        for acc in cfg.accounts:
            if acc.broker == "kiwoom":
                if not (secrets and secrets.kiwoom_app_key and secrets.kiwoom_secret_key):
                    raise ValueError(f"account {acc.id}: KIWOOM_APP_KEY / KIWOOM_SECRET_KEY not set in .env")
                kb = KiwoomBroker(acc.id, acc.name,
                                  KiwoomClient(secrets.kiwoom_app_key, secrets.kiwoom_secret_key, acc.env))
                self.brokers[acc.id] = kb
                live_quotes = live_quotes or kb
        self.prices = CachedPrices(live_quotes, static)
        for acc in cfg.accounts:
            if acc.broker == "manual":
                self.brokers[acc.id] = ManualBroker(acc, data_dir, self.prices)
            elif acc.broker == "paper":
                self.brokers[acc.id] = PaperBroker(acc, data_dir, self.prices)

    # ---------- read ----------
    @property
    def auto_ids(self) -> set[str]:
        return {aid for aid, b in self.brokers.items() if b.can_auto_trade}

    def view(self) -> tuple[PortfolioView, list[str]]:
        snaps, errors = {}, []
        for aid, b in self.brokers.items():
            try:
                snaps[aid] = b.get_snapshot()
            except Exception as e:  # one broken account should not hide the rest
                errors.append(f"{aid}: 잔고 조회 실패 - {e}")
        return build_view(self.cfg, snaps, self.manual_assets.list()), errors

    def portfolio(self) -> dict[str, Any]:
        v, errors = self.view()
        d = v.to_dict(self.cfg)
        d["errors"] = errors
        d["trading_halted"] = self.risk.halted
        return d

    def quote(self, symbol: str) -> dict[str, Any]:
        name, price = self.prices.quote(symbol)
        return {"symbol": symbol, "name": name, "price": price}

    def plan(self) -> RebalancePlan:
        v, errors = self.view()
        p = plan_rebalance(self.cfg, v, self.auto_ids, lambda s: self.prices.quote(s)[1])
        p.notes = errors + p.notes
        return p

    def orders(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        self.ledger.expire_stale(self.cfg.risk.approval_ttl_minutes)
        return self.ledger.list(status, limit)

    # ---------- trade ----------
    def submit(self, account_id: str, order: OrderRequest) -> dict[str, Any]:
        """Entry point for every order (agent or human). Returns the ledger row + decision."""
        if account_id not in self.brokers:
            return {"status": "error", "message": f"알 수 없는 계좌: {account_id}"}
        broker = self.brokers[account_id]
        try:
            name, price = self.prices.quote(order.symbol)
        except Exception as e:
            return {"status": "error", "message": f"시세 조회 실패: {e}"}
        tgt = self.cfg.target_for(order.symbol)
        name = tgt.name if tgt else name
        base = dict(account_id=account_id, symbol=order.symbol, name=name, side=order.side.value,
                    quantity=order.quantity, order_type=order.order_type.value,
                    limit_price=order.limit_price, est_price=price,
                    est_amount=order.quantity * (order.limit_price or price), reason=order.reason)

        if not broker.can_auto_trade:
            oid = self.ledger.insert(**base, status=L.AWAITING_MANUAL,
                                     note=f"{broker.display_name} 앱에서 직접 주문 후 체결을 기록하세요")
            return {"order_id": oid, "status": L.AWAITING_MANUAL, **base,
                    "message": f"{broker.display_name}은(는) API가 없어 수동 주문 지시로 등록했습니다."}

        view, _ = self.view()
        snap = view.snapshots.get(account_id) or broker.get_snapshot()
        res = self.risk.evaluate(order, price, snap, view)
        if res.decision == Decision.REJECT:
            oid = self.ledger.insert(**base, status=L.REJECTED, note="; ".join(res.reasons))
            return {"order_id": oid, "status": L.REJECTED, "reasons": res.reasons, **base}
        if res.decision == Decision.APPROVAL:
            oid = self.ledger.insert(**base, status=L.PENDING_APPROVAL, note="; ".join(res.reasons))
            return {"order_id": oid, "status": L.PENDING_APPROVAL, "reasons": res.reasons, **base,
                    "message": f"사용자 승인이 필요합니다 ({self.cfg.risk.approval_ttl_minutes}분 내)."}
        oid = self.ledger.insert(**base, status="submitting", auto=1)
        return self._send(oid, broker, order)

    def _send(self, oid: int, broker: Broker, order: OrderRequest) -> dict[str, Any]:
        result = broker.place_order(order)
        fill = result.raw.get("fill_price") if result.raw else None
        self.ledger.update(oid, status=L.EXECUTED if result.ok else L.FAILED,
                           broker_order_no=result.broker_order_no, note=result.message, fill_price=fill)
        row = self.ledger.get(oid) or {}
        return {"order_id": oid, **row}

    # ---------- human-only actions ----------
    def approve(self, order_id: int, by: str) -> dict[str, Any]:
        self.ledger.expire_stale(self.cfg.risk.approval_ttl_minutes)
        row = self.ledger.get(order_id)
        if not row or row["status"] != L.PENDING_APPROVAL:
            return {"status": "error", "message": f"승인 대기 중인 주문 #{order_id}이(가) 없습니다"}
        broker = self.brokers[row["account_id"]]
        order = OrderRequest(row["symbol"], Side(row["side"]), int(row["quantity"]),
                             OrderType(row["order_type"]), row["limit_price"], row["reason"] or "")
        # Re-check hard rules with fresh data - prices and balances may have moved.
        _, price = self.prices.quote(order.symbol)
        view, _ = self.view()
        errs = self.risk.hard_checks(order, price, view.snapshots[row["account_id"]], view)
        if errs:
            self.ledger.update(order_id, status=L.REJECTED, note="승인 시 재검증 실패: " + "; ".join(errs),
                               decided_by=by)
            return {"order_id": order_id, "status": L.REJECTED, "reasons": errs}
        self.ledger.update(order_id, decided_by=by, est_price=price)
        return self._send(order_id, broker, order)

    def decline(self, order_id: int, by: str) -> dict[str, Any]:
        row = self.ledger.get(order_id)
        if not row or row["status"] not in (L.PENDING_APPROVAL, L.AWAITING_MANUAL):
            return {"status": "error", "message": f"처리할 수 있는 주문 #{order_id}이(가) 없습니다"}
        new = L.REJECTED if row["status"] == L.PENDING_APPROVAL else L.CANCELLED
        self.ledger.update(order_id, status=new, decided_by=by)
        return {"order_id": order_id, "status": new}

    def record_manual_fill(self, order_id: int, fill_price: float, quantity: int | None = None,
                           by: str = "user") -> dict[str, Any]:
        row = self.ledger.get(order_id)
        if not row or row["status"] != L.AWAITING_MANUAL:
            return {"status": "error", "message": f"수동 주문 지시 #{order_id}이(가) 대기 상태가 아닙니다"}
        broker = self.brokers[row["account_id"]]
        if not isinstance(broker, LedgerAccount):
            return {"status": "error", "message": "수동 계좌가 아닙니다"}
        qty = int(quantity or row["quantity"])
        try:
            pos = broker.apply_fill(row["symbol"], Side(row["side"]), qty, float(fill_price), row["name"] or "")
        except ValueError as e:
            return {"status": "error", "message": str(e)}
        self.ledger.update(order_id, status=L.MANUAL_FILLED, fill_price=float(fill_price),
                           quantity=qty, decided_by=by)
        return {"order_id": order_id, "status": L.MANUAL_FILLED, "account_after": pos}

    def set_halt(self, halted: bool, by: str) -> None:
        self.ledger.set_flag(HALT_FLAG, by if halted else None)

    # ---------- manual-account bookkeeping ----------
    def _ledger_account(self, account_id: str) -> LedgerAccount:
        b = self.brokers.get(account_id)
        if not isinstance(b, LedgerAccount):
            raise ValueError(f"{account_id}은(는) 수동 관리 계좌가 아닙니다 (API 계좌 잔고는 증권사에서 조회됩니다)")
        return b

    def set_manual_cash(self, account_id: str, cash: float) -> dict[str, Any]:
        self._ledger_account(account_id).set_cash(cash)
        return {"account_id": account_id, "cash": cash}

    def set_manual_holding(self, account_id: str, symbol: str, name: str, quantity: int,
                           avg_price: float) -> dict[str, Any]:
        self._ledger_account(account_id).set_holding(symbol, name, quantity, avg_price)
        return {"account_id": account_id, "symbol": symbol, "quantity": quantity, "avg_price": avg_price}

    def import_holdings_csv(self, account_id: str, text: str) -> int:
        """Replace a manual account's holdings from CSV. Accepted headers (any of):
        종목코드/symbol, 종목명/name, 보유수량/수량/quantity, 매입단가/평균단가/매입가/avg_price."""
        aliases = {
            "symbol": ["종목코드", "symbol", "code"],
            "name": ["종목명", "name"],
            "quantity": ["보유수량", "잔고수량", "수량", "quantity"],
            "avg_price": ["매입단가", "평균단가", "매입가", "avg_price"],
        }
        reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
        cols = {k: next((c for c in (reader.fieldnames or []) if c.strip() in v), None) for k, v in aliases.items()}
        if not cols["symbol"] or not cols["quantity"]:
            raise ValueError(f"CSV에 종목코드/보유수량 열이 필요합니다 (발견된 열: {reader.fieldnames})")
        rows = []
        for r in reader:
            sym = str(r[cols["symbol"]]).strip().lstrip("A").zfill(6)
            num = lambda k: float(str(r.get(cols[k]) or 0).replace(",", "") or 0) if cols[k] else 0.0
            rows.append({"symbol": sym, "name": (r.get(cols["name"]) or sym).strip() if cols["name"] else sym,
                         "quantity": int(num("quantity")), "avg_price": num("avg_price")})
        return self._ledger_account(account_id).replace_holdings(rows)

    def upsert_manual_asset(self, name: str, asset_class: str, value: float, note: str = "") -> dict[str, Any]:
        self.manual_assets.upsert(name, asset_class, value, note)
        return {"name": name, "asset_class": asset_class, "value": value}


def build_service(config_path: str = "config/portfolio.yaml") -> PortfolioService:
    from .config import load_config, load_secrets
    return PortfolioService(load_config(config_path), load_secrets())


__all__ = ["PortfolioService", "build_service", "BrokerError"]
