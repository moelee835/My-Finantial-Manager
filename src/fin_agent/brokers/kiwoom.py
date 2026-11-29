"""Kiwoom Securities REST API adapter (https://openapi.kiwoom.com).

Endpoints used (verify against the official guide - field names can change):
  POST /oauth2/token                  access token (client_credentials)
  POST /api/dostk/acnt  kt00018       계좌평가잔고내역요청 (holdings)
  POST /api/dostk/acnt  kt00001       예수금상세현황요청 (cash / buying power)
  POST /api/dostk/stkinfo ka10001     주식기본정보요청 (quote)
  POST /api/dostk/ordr  kt10000/1     주식 매수/매도주문

Notes:
  * The app key is bound to one account, so requests carry no account number.
  * Kiwoom only accepts calls from IP addresses registered on the portal - run this on your own PC/server.
  * Numeric fields are zero-padded strings, prices may carry a +/- sign (direction vs. previous close).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ..models import AccountSnapshot, Holding, OrderRequest, OrderResult, OrderType, Side
from .base import BrokerError

KST = ZoneInfo("Asia/Seoul")
BASE_URLS = {"real": "https://api.kiwoom.com", "mock": "https://mockapi.kiwoom.com"}


def _num(v: Any) -> float:
    """'000000070000' -> 70000.0, '+70000' / '-70000' -> 70000.0 (sign is price direction), '' -> 0."""
    if v is None:
        return 0.0
    s = str(v).strip().replace(",", "")
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _price(v: Any) -> float:
    return abs(_num(v))


def _code(v: Any) -> str:
    s = str(v).strip()
    return s[1:] if len(s) == 7 and s[0] in "AJQ" else s


class KiwoomClient:
    """Low-level HTTP client: token management, headers, continuation paging, rate limiting."""

    MIN_INTERVAL = 0.25  # seconds between calls (Kiwoom throttles bursts)

    def __init__(self, app_key: str, secret_key: str, env: str = "mock",
                 transport: httpx.BaseTransport | None = None):
        if env not in BASE_URLS:
            raise ValueError("env must be 'mock' or 'real'")
        self.env = env
        self._app_key = app_key
        self._secret_key = secret_key
        self._http = httpx.Client(base_url=BASE_URLS[env], timeout=10.0, transport=transport)
        self._token: str | None = None
        self._token_exp: datetime | None = None
        self._lock = threading.Lock()
        self._last_call = 0.0

    def _ensure_token(self) -> str:
        now = datetime.now(KST)
        if self._token and self._token_exp and now < self._token_exp - timedelta(minutes=5):
            return self._token
        r = self._http.post("/oauth2/token", json={
            "grant_type": "client_credentials",
            "appkey": self._app_key,
            "secretkey": self._secret_key,
        }, headers={"Content-Type": "application/json;charset=UTF-8"})
        data = self._check(r)
        self._token = data["token"]
        exp = data.get("expires_dt")
        self._token_exp = (datetime.strptime(exp, "%Y%m%d%H%M%S").replace(tzinfo=KST)
                           if exp else now + timedelta(hours=12))
        return self._token

    @staticmethod
    def _check(r: httpx.Response) -> dict[str, Any]:
        try:
            data = r.json()
        except ValueError:
            raise BrokerError(f"Kiwoom HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code >= 400 or int(data.get("return_code", 0) or 0) != 0:
            raise BrokerError(f"Kiwoom error {data.get('return_code')}: {data.get('return_msg') or r.text[:200]}")
        return data

    def call(self, path: str, api_id: str, body: dict[str, Any],
             list_key: str | None = None, max_pages: int = 20) -> dict[str, Any]:
        """POST with continuation paging (cont-yn / next-key headers). Lists under `list_key` are merged."""
        with self._lock:
            merged: dict[str, Any] | None = None
            cont_yn, next_key = "N", ""
            for _ in range(max_pages):
                wait = self.MIN_INTERVAL - (time.monotonic() - self._last_call)
                if wait > 0:
                    time.sleep(wait)
                headers = {
                    "Content-Type": "application/json;charset=UTF-8",
                    "authorization": f"Bearer {self._ensure_token()}",
                    "api-id": api_id,
                    "cont-yn": cont_yn,
                    "next-key": next_key,
                }
                r = self._http.post(path, json=body, headers=headers)
                self._last_call = time.monotonic()
                data = self._check(r)
                if merged is None:
                    merged = data
                elif list_key:
                    merged.setdefault(list_key, []).extend(data.get(list_key) or [])
                if not list_key or r.headers.get("cont-yn", "N") != "Y":
                    break
                cont_yn, next_key = "Y", r.headers.get("next-key", "")
            return merged or {}


class KiwoomBroker:
    can_auto_trade = True

    def __init__(self, account_id: str, display_name: str, client: KiwoomClient):
        self.account_id = account_id
        self.display_name = display_name
        self.client = client

    # --- PriceProvider ---
    def quote(self, symbol: str) -> tuple[str, float]:
        d = self.client.call("/api/dostk/stkinfo", "ka10001", {"stk_cd": symbol})
        price = _price(d.get("cur_prc"))
        if price <= 0:
            raise BrokerError(f"no price for {symbol}")
        return str(d.get("stk_nm", symbol)).strip(), price

    # --- Broker ---
    def get_snapshot(self) -> AccountSnapshot:
        bal = self.client.call("/api/dostk/acnt", "kt00018",
                               {"qry_tp": "1", "dmst_stex_tp": "KRX"},
                               list_key="acnt_evlt_remn_indv_tot")
        holdings = []
        for row in bal.get("acnt_evlt_remn_indv_tot") or []:
            qty = int(_num(row.get("rmnd_qty")))
            if qty <= 0:
                continue
            holdings.append(Holding(
                symbol=_code(row.get("stk_cd")),
                name=str(row.get("stk_nm", "")).strip(),
                quantity=qty,
                sellable_quantity=int(_num(row.get("trde_able_qty"))),
                avg_price=_price(row.get("pur_pric")),
                current_price=_price(row.get("cur_prc")),
            ))
        dep = self.client.call("/api/dostk/acnt", "kt00001", {"qry_tp": "3"})
        cash = _num(dep.get("d2_entra")) or _num(dep.get("entr"))
        buying_power = _num(dep.get("ord_alow_amt")) or cash
        return AccountSnapshot(holdings=holdings, cash=cash, buying_power=buying_power)

    def place_order(self, order: OrderRequest) -> OrderResult:
        api_id = "kt10000" if order.side == Side.BUY else "kt10001"
        if order.order_type == OrderType.LIMIT:
            if not order.limit_price:
                return OrderResult(False, message="limit order needs limit_price")
            trde_tp, ord_uv = "0", str(int(order.limit_price))  # 0: 보통(지정가)
        else:
            trde_tp, ord_uv = "3", ""                            # 3: 시장가
        body = {
            "dmst_stex_tp": "KRX",
            "stk_cd": order.symbol,
            "ord_qty": str(int(order.quantity)),
            "ord_uv": ord_uv,
            "trde_tp": trde_tp,
            "cond_uv": "",
        }
        try:
            d = self.client.call("/api/dostk/ordr", api_id, body)
        except (BrokerError, httpx.HTTPError) as e:
            return OrderResult(False, message=str(e))
        return OrderResult(True, broker_order_no=str(d.get("ord_no", "")),
                           message=str(d.get("return_msg", "")), raw=d)
