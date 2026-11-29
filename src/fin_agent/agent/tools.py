"""Tools exposed to Claude. Each maps to a PortfolioService call; results are JSON strings.

Deliberately NOT exposed: approving orders, lifting a trading halt, changing targets or risk limits.
Those stay with the human (Discord buttons / commands, CLI, config file).
"""
from __future__ import annotations

import json
from typing import Any, Callable

from ..models import OrderRequest, OrderType, Side
from ..service import PortfolioService


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_portfolio",
        "description": "전체 자산 현황을 조회한다: 계좌별 보유종목·현금, 수동 자산(예금/펀드 등), 종목별·자산군별 현재 비중과 목표 비중, 괴리(drift). 비중·매매 판단 전에 항상 먼저 호출한다.",
        "input_schema": _obj({}),
    },
    {
        "name": "get_quote",
        "description": "종목의 현재가를 조회한다.",
        "input_schema": _obj({"symbol": {"type": "string", "description": "6자리 종목코드, 예: 005930"}}),
    },
    {
        "name": "plan_rebalance",
        "description": "목표 비중 대비 리밸런싱 주문안을 계산한다(실행하지 않음). 계좌 라우팅 포함: manual=true인 항목은 API가 없는 계좌(예: 삼성증권)용 수동 주문 지시다.",
        "input_schema": _obj({}),
    },
    {
        "name": "place_order",
        "description": (
            "주문을 제출한다. API 계좌는 위험 한도 검사를 거쳐 한도 이내면 즉시 실행, 초과면 사용자 승인 대기, 규칙 위반이면 거부된다. "
            "API가 없는 계좌(삼성증권 등)는 수동 주문 지시로 등록된다. 사용자가 명시적으로 요청했거나 리밸런싱 실행에 동의한 경우에만 호출한다."
        ),
        "input_schema": _obj({
            "account_id": {"type": "string", "description": "get_portfolio의 account_id"},
            "symbol": {"type": "string", "description": "6자리 종목코드"},
            "side": {"type": "string", "enum": ["buy", "sell"]},
            "quantity": {"type": "integer", "description": "주식 수 (1 이상)"},
            "order_type": {"type": "string", "enum": ["market", "limit"]},
            "limit_price": {"type": ["number", "null"], "description": "지정가 주문 가격, 시장가면 null"},
            "reason": {"type": "string", "description": "주문 사유 (기록용, 한 문장)"},
        }),
    },
    {
        "name": "list_orders",
        "description": "최근 주문 기록을 조회한다. status 예: pending_approval, awaiting_manual, executed, rejected, failed, manual_filled. 전체는 null.",
        "input_schema": _obj({
            "status": {"type": ["string", "null"]},
            "limit": {"type": "integer", "description": "최대 개수 (1-50)"},
        }),
    },
    {
        "name": "record_manual_fill",
        "description": "사용자가 수동 계좌(삼성증권 등) 앱에서 수동 주문 지시를 체결했다고 알려줬을 때 체결을 기록한다. 사용자가 말한 체결가·수량만 사용한다.",
        "input_schema": _obj({
            "order_id": {"type": "integer"},
            "fill_price": {"type": "number"},
            "quantity": {"type": ["integer", "null"], "description": "부분 체결 수량, 전량이면 null"},
        }),
    },
    {
        "name": "set_manual_holding",
        "description": "수동 계좌(삼성증권 등)의 종목 보유 현황을 사용자가 알려준 값으로 맞춘다. quantity=0이면 삭제.",
        "input_schema": _obj({
            "account_id": {"type": "string"},
            "symbol": {"type": "string"},
            "name": {"type": "string"},
            "quantity": {"type": "integer"},
            "avg_price": {"type": "number"},
        }),
    },
    {
        "name": "set_manual_cash",
        "description": "수동 계좌(삼성증권 등)의 예수금을 사용자가 알려준 값으로 맞춘다.",
        "input_schema": _obj({"account_id": {"type": "string"}, "cash": {"type": "number"}}),
    },
    {
        "name": "upsert_manual_asset",
        "description": "증권 계좌 밖 자산(예금, 적금, 펀드, 채권 등)을 추가/수정한다. value=0이면 삭제. asset_class 예: 현금, 채권, 주식, 펀드.",
        "input_schema": _obj({
            "name": {"type": "string"},
            "asset_class": {"type": "string"},
            "value": {"type": "number", "description": "현재 평가액(원)"},
            "note": {"type": "string"},
        }),
    },
]
for _t in TOOLS:
    _t["strict"] = True


class ToolRunner:
    """Executes tool calls and remembers orders created during a turn (for approval buttons)."""

    def __init__(self, service: PortfolioService):
        self.svc = service
        self.created_orders: list[dict[str, Any]] = []
        self._fns: dict[str, Callable[[dict[str, Any]], Any]] = {
            "get_portfolio": lambda a: self.svc.portfolio(),
            "get_quote": lambda a: self.svc.quote(a["symbol"].strip()),
            "plan_rebalance": lambda a: self.svc.plan().to_dict(),
            "place_order": self._place_order,
            "list_orders": lambda a: self.svc.orders(a.get("status"), max(1, min(50, int(a.get("limit") or 20)))),
            "record_manual_fill": lambda a: self.svc.record_manual_fill(
                int(a["order_id"]), float(a["fill_price"]), a.get("quantity"), by="agent(user-reported)"),
            "set_manual_holding": lambda a: self.svc.set_manual_holding(
                a["account_id"], a["symbol"].strip(), a["name"], int(a["quantity"]), float(a["avg_price"])),
            "set_manual_cash": lambda a: self.svc.set_manual_cash(a["account_id"], float(a["cash"])),
            "upsert_manual_asset": lambda a: self.svc.upsert_manual_asset(
                a["name"], a["asset_class"], float(a["value"]), a.get("note", "")),
        }

    def _place_order(self, a: dict[str, Any]) -> dict[str, Any]:
        order = OrderRequest(
            symbol=a["symbol"].strip(), side=Side(a["side"]), quantity=int(a["quantity"]),
            order_type=OrderType(a["order_type"]), limit_price=a.get("limit_price"),
            reason=a.get("reason", ""),
        )
        res = self.svc.submit(a["account_id"], order)
        if res.get("order_id"):
            self.created_orders.append(res)
        return res

    def run(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        """Returns (json_result, is_error)."""
        fn = self._fns.get(name)
        if fn is None:
            return json.dumps({"error": f"unknown tool {name}"}), True
        try:
            return json.dumps(fn(args or {}), ensure_ascii=False, default=str), False
        except Exception as e:  # report to the model instead of crashing the loop
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False), True
