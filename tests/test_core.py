from datetime import datetime

from fin_agent.ledger import KST
from fin_agent.models import OrderRequest, Side
from fin_agent.risk import market_open


# total = samsung(100*70000 + 1,000,000) + auto(20*70000 + 5,000,000) + 예금 10,000,000 = 24,400,000
TOTAL = 100 * 70000 + 1_000_000 + 20 * 70000 + 5_000_000 + 10_000_000


def test_portfolio_weights_include_all_assets(svc):
    p = svc.portfolio()
    assert p["total_value"] == TOTAL
    sam = next(s for s in p["by_symbol"] if s["symbol"] == "005930")
    assert sam["quantity"] == 120
    assert sam["by_account"] == {"samsung": 100, "auto": 20}
    assert abs(sam["weight_pct"] - 120 * 70000 / TOTAL * 100) < 0.01
    kodex = next(s for s in p["by_symbol"] if s["symbol"] == "069500")
    assert kodex["quantity"] == 0 and kodex["target_pct"] == 20.0
    cash = next(c for c in p["by_asset_class"] if c["asset_class"] == "현금")
    assert cash["value"] == 16_000_000


def test_plan_sells_overweight_from_preferred_then_manual_and_buys_in_auto(svc):
    plan = svc.plan()
    sells = [l for l in plan.legs if l.side == Side.SELL]
    buys = [l for l in plan.legs if l.side == Side.BUY]
    # 삼성전자 34.4% vs 30% target → sell ~15 shares; auto account first (20 sellable)
    assert sells and sells[0].account_id == "auto" and not sells[0].manual
    target_val = 0.30 * TOTAL
    assert sells[0].quantity == int((120 * 70000 - target_val) // 70000)
    # KODEX 0% → 20% target: buy in auto account first (cash 5M + sell proceeds), rest manual
    assert buys and buys[0].account_id == "auto"
    assert sum(b.quantity for b in buys) <= int(0.20 * TOTAL // 35000)
    for b in buys:
        assert b.manual == (b.account_id == "samsung")


def test_risk_auto_vs_approval_vs_reject(svc):
    small = svc.submit("auto", OrderRequest("069500", Side.BUY, 10))       # 350,000 → auto
    assert small["status"] == "executed"
    big = svc.submit("auto", OrderRequest("069500", Side.BUY, 40))         # 1,400,000 → approval
    assert big["status"] == "pending_approval"
    unknown = svc.submit("auto", OrderRequest("000660", Side.BUY, 1))      # not in targets → reject
    assert unknown["status"] == "rejected"
    oversell = svc.submit("auto", OrderRequest("005930", Side.SELL, 999))
    assert oversell["status"] == "rejected"
    concentrated = svc.submit("auto", OrderRequest("005930", Side.BUY, 60))  # pushes weight > 40%
    assert concentrated["status"] == "rejected"


def test_daily_limit_turns_auto_into_approval(svc):
    for _ in range(2):
        assert svc.submit("auto", OrderRequest("069500", Side.BUY, 28))["status"] == "executed"  # 980k each
    third = svc.submit("auto", OrderRequest("069500", Side.BUY, 28))
    assert third["status"] == "pending_approval"
    assert any("일일" in r for r in third["reasons"])


def test_approval_executes_and_cannot_repeat(svc):
    o = svc.submit("auto", OrderRequest("069500", Side.BUY, 40))
    res = svc.approve(o["order_id"], "test")
    assert res["status"] == "executed"
    assert svc.approve(o["order_id"], "test")["status"] == "error"
    snap = svc.brokers["auto"].get_snapshot()
    assert any(h.symbol == "069500" and h.quantity == 40 for h in snap.holdings)


def test_halt_blocks_everything(svc):
    svc.set_halt(True, "test")
    assert svc.submit("auto", OrderRequest("069500", Side.BUY, 1))["status"] == "rejected"
    svc.set_halt(False, "test")
    assert svc.submit("auto", OrderRequest("069500", Side.BUY, 1))["status"] == "executed"


def test_manual_account_creates_instruction_and_fill_updates_holdings(svc):
    o = svc.submit("samsung", OrderRequest("005930", Side.SELL, 10, reason="리밸런싱"))
    assert o["status"] == "awaiting_manual"
    assert svc.record_manual_fill(o["order_id"], 71000)["status"] == "manual_filled"
    snap = svc.brokers["samsung"].get_snapshot()
    assert next(h for h in snap.holdings if h.symbol == "005930").quantity == 90
    assert snap.cash == 1_000_000 + 10 * 71000


def test_csv_import_and_manual_assets(svc):
    csv_text = "종목코드,종목명,보유수량,매입단가\nA005930,삼성전자,\"1,000\",\"60,500\"\n000660,SK하이닉스,3,150000\n"
    assert svc.import_holdings_csv("samsung", csv_text) == 2
    snap = svc.brokers["samsung"].get_snapshot()
    assert {h.symbol: h.quantity for h in snap.holdings} == {"005930": 1000, "000660": 3}
    svc.upsert_manual_asset("정기예금", "현금", 0)
    assert svc.portfolio()["manual_assets"] == []


def test_market_hours():
    assert market_open(datetime(2026, 11, 27, 10, 0, tzinfo=KST))      # Fri
    assert not market_open(datetime(2026, 11, 28, 10, 0, tzinfo=KST))  # Sat
    assert not market_open(datetime(2026, 11, 27, 15, 25, tzinfo=KST))
