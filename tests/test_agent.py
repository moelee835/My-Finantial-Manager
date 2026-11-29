from types import SimpleNamespace as NS

from fin_agent.agent.agent import PortfolioAgent


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def create(self, **kw):
        self.requests.append({**kw, "messages": list(kw["messages"])})
        return self.responses.pop(0)


def test_agent_runs_tools_and_returns_orders(svc):
    r1 = NS(stop_reason="tool_use", content=[
        NS(type="thinking", thinking="", signature="s"),
        NS(type="tool_use", id="t1", name="place_order", input={
            "account_id": "samsung", "symbol": "005930", "side": "sell", "quantity": 5,
            "order_type": "market", "limit_price": None, "reason": "test"}),
    ])
    r2 = NS(stop_reason="end_turn", content=[NS(type="text", text="삼성증권 앱에서 매도해 주세요.")])
    fake = FakeMessages([r1, r2])
    agent = PortfolioAgent(svc, client=NS(beta=NS(messages=fake)))
    reply = agent.chat("c1", "삼성전자 5주 팔아줘")
    assert reply.text == "삼성증권 앱에서 매도해 주세요."
    assert reply.orders and reply.orders[0]["status"] == "awaiting_manual"
    req = fake.requests[1]
    assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default"
    tool_result = req["messages"][-1]["content"][0]
    assert tool_result["tool_use_id"] == "t1" and not tool_result["is_error"]
    # thinking block passed back unchanged
    assert req["messages"][1]["content"] is r1.content


def test_agent_tool_error_is_reported(svc):
    r1 = NS(stop_reason="tool_use", content=[NS(type="tool_use", id="t1", name="set_manual_cash",
                                                 input={"account_id": "nope", "cash": 1})])
    r2 = NS(stop_reason="end_turn", content=[NS(type="text", text="ok")])
    fake = FakeMessages([r1, r2])
    PortfolioAgent(svc, client=NS(beta=NS(messages=fake))).chat("c", "x")
    assert fake.requests[1]["messages"][-1]["content"][0]["is_error"] is True
