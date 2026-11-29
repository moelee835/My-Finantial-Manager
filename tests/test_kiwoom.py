import json

import httpx

from fin_agent.brokers.kiwoom import KiwoomBroker, KiwoomClient
from fin_agent.models import OrderRequest, OrderType, Side


def make_broker(calls):
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content or b"{}")
        api = req.headers.get("api-id")
        calls.append((req.url.path, api, body, req.headers.get("cont-yn")))
        if req.url.path == "/oauth2/token":
            return httpx.Response(200, json={"token": "T", "expires_dt": "20991231000000", "return_code": 0})
        assert req.headers["authorization"] == "Bearer T"
        if api == "kt00018":
            if req.headers.get("cont-yn") == "Y":
                rows = [{"stk_cd": "A069500", "stk_nm": "KODEX 200", "rmnd_qty": "000000000010",
                         "trde_able_qty": "000000000010", "pur_pric": "000000035000", "cur_prc": "-000000036000"}]
                return httpx.Response(200, json={"acnt_evlt_remn_indv_tot": rows, "return_code": 0},
                                      headers={"cont-yn": "N"})
            rows = [{"stk_cd": "A005930", "stk_nm": "삼성전자", "rmnd_qty": "000000000005",
                     "trde_able_qty": "000000000003", "pur_pric": "000000060000", "cur_prc": "+000000070000"}]
            return httpx.Response(200, json={"acnt_evlt_remn_indv_tot": rows, "return_code": 0},
                                  headers={"cont-yn": "Y", "next-key": "K1"})
        if api == "kt00001":
            return httpx.Response(200, json={"entr": "000000001000000", "d2_entra": "000000000900000",
                                             "ord_alow_amt": "000000000800000", "return_code": 0})
        if api == "ka10001":
            return httpx.Response(200, json={"stk_nm": "삼성전자", "cur_prc": "-70100", "return_code": 0})
        if api in ("kt10000", "kt10001"):
            return httpx.Response(200, json={"ord_no": "0000123", "return_code": 0, "return_msg": "정상"})
        return httpx.Response(200, json={"return_code": 1, "return_msg": "unknown"})

    client = KiwoomClient("k", "s", "mock", transport=httpx.MockTransport(handler))
    client.MIN_INTERVAL = 0
    return KiwoomBroker("kiwoom", "키움", client)


def test_snapshot_parses_and_pages():
    calls = []
    snap = make_broker(calls).get_snapshot()
    assert [(h.symbol, h.quantity, h.sellable_quantity, h.current_price) for h in snap.holdings] == [
        ("005930", 5, 3, 70000.0), ("069500", 10, 10, 36000.0)]
    assert snap.cash == 900000 and snap.buying_power == 800000
    assert [c[1] for c in calls].count("kt00018") == 2
    assert sum(1 for c in calls if c[0] == "/oauth2/token") == 1  # token reused


def test_quote_and_orders():
    calls = []
    b = make_broker(calls)
    assert b.quote("005930") == ("삼성전자", 70100.0)
    r = b.place_order(OrderRequest("005930", Side.BUY, 2))
    assert r.ok and r.broker_order_no == "0000123"
    path, api, body, _ = calls[-1]
    assert (path, api) == ("/api/dostk/ordr", "kt10000")
    assert body == {"dmst_stex_tp": "KRX", "stk_cd": "005930", "ord_qty": "2", "ord_uv": "", "trde_tp": "3", "cond_uv": ""}
    b.place_order(OrderRequest("005930", Side.SELL, 1, OrderType.LIMIT, 71000))
    _, api, body, _ = calls[-1]
    assert api == "kt10001" and body["trde_tp"] == "0" and body["ord_uv"] == "71000"
