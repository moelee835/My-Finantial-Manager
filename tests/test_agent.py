import asyncio
import json

from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

from fin_agent.agent import agent as agent_mod
from fin_agent.agent.agent import PortfolioAgent


def result(session_id="s1", text="ok", subtype="success", is_error=False):
    return ResultMessage(subtype=subtype, duration_ms=1, duration_api_ms=1, is_error=is_error, num_turns=1,
                         session_id=session_id, result=text)


class FakeClaude:
    """Stands in for claude_agent_sdk.query: calls the given tools, then yields the messages."""

    def __init__(self, calls=(), messages=None):
        self.calls, self.messages = list(calls), messages
        self.requests, self.tool_results = [], []

    async def __call__(self, *, prompt, options):
        self.requests.append((prompt, options))
        for name, args in self.calls:
            self.tool_results.append(await self.handlers[name](args))
        for m in self.messages or [result()]:
            yield m


def make_agent(svc, fake, monkeypatch):
    real = agent_mod.tool_handlers

    def capture(runner):
        fake.handlers = real(runner)
        return fake.handlers

    monkeypatch.setattr(agent_mod, "tool_handlers", capture)
    return PortfolioAgent(svc, query_fn=fake)


def test_agent_runs_tools_and_returns_orders(svc, monkeypatch):
    fake = FakeClaude(
        calls=[("place_order", {"account_id": "samsung", "symbol": "005930", "side": "sell", "quantity": 5,
                                "order_type": "market", "limit_price": None, "reason": "test"})],
        messages=[AssistantMessage(content=[TextBlock(text="중간")], model="m"),
                  result(text="삼성증권 앱에서 매도해 주세요.")])
    reply = make_agent(svc, fake, monkeypatch).chat("c1", "삼성전자 5주 팔아줘")
    assert reply.text == "삼성증권 앱에서 매도해 주세요."
    assert reply.orders and reply.orders[0]["status"] == "awaiting_manual"
    assert not fake.tool_results[0]["is_error"]
    assert json.loads(fake.tool_results[0]["content"][0]["text"])["status"] == "awaiting_manual"


def test_agent_is_locked_down_and_uses_local_login(svc, monkeypatch):
    fake = FakeClaude()
    make_agent(svc, fake, monkeypatch).chat("c", "x")
    prompt, opt = fake.requests[0]
    assert prompt.endswith("\nx") and "현재 시각" in prompt
    assert opt.tools == [] and opt.permission_mode == "dontAsk" and opt.setting_sources == []
    assert opt.strict_mcp_config and list(opt.mcp_servers) == ["fin"]
    assert "mcp__fin__place_order" in opt.allowed_tools
    assert all(t.startswith("mcp__fin__") for t in opt.allowed_tools)
    assert opt.env["ANTHROPIC_API_KEY"] == ""  # never falls back to API-key billing
    assert opt.model == "claude-opus-5-5"


def test_agent_resumes_session_until_reset(svc, monkeypatch):
    fake = FakeClaude()
    agent = make_agent(svc, fake, monkeypatch)
    agent.chat("c", "1"); agent.chat("c", "2"); agent.chat("other", "3")
    agent.reset("c"); agent.chat("c", "4")
    assert [o.resume for _, o in fake.requests] == [None, "s1", None, None]


def test_agent_tool_error_is_reported(svc, monkeypatch):
    fake = FakeClaude(calls=[("set_manual_cash", {"account_id": "nope", "cash": 1})])
    make_agent(svc, fake, monkeypatch).chat("c", "x")
    assert fake.tool_results[0]["is_error"] is True


def test_agent_failure_drops_session(svc, monkeypatch):
    fake = FakeClaude(messages=[AssistantMessage(content=[], model="m", error="rate_limit"), result()])
    agent = make_agent(svc, fake, monkeypatch)
    assert "한도" in agent.chat("c", "x").text
    fake.messages = [result(subtype="error_max_turns", is_error=True, text="")]
    assert "한도에 도달" in agent.chat("c", "y").text
    agent.chat("c", "z")
    assert [o.resume for _, o in fake.requests] == [None, None, None]


def test_chat_works_from_worker_thread_inside_event_loop(svc, monkeypatch):
    agent = make_agent(svc, FakeClaude(), monkeypatch)

    async def main():
        return await asyncio.to_thread(agent.chat, "c", "x")

    assert asyncio.run(main()).text == "ok"
