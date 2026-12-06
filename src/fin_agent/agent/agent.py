"""Claude agent, driven through the locally installed Claude Code (Claude Agent SDK).

No API key: the SDK starts the Claude Code CLI, which uses the login already stored on this
machine (`claude auth login`). Our tools are served to it from this process (in-process MCP
server) because every tool touches local state or the Kiwoom API, which only accepts calls
from your registered IP. Claude Code's own tools (shell, files, web) are switched off, so the
model can do nothing but call the tools in tools.py. Risk limits are enforced in code
(risk.py), not by the model.
"""
from __future__ import annotations

import asyncio
import logging
import json
import os
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKError,
    CLINotFoundError,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    query,
    tool,
)

from ..ledger import now_kst
from ..service import PortfolioService
from .tools import TOOLS, ToolRunner

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """당신은 사용자의 개인 자산관리 에이전트입니다. 주식 보유 현황을 파악하고, 전체 자산(증권 계좌 + 예금·펀드 등 수동 자산) 대비 목표 비중을 유지하며, 필요한 매매를 처리합니다.

계좌 구조
- 계좌마다 auto_trading 값이 있습니다. true(키움 등 API 계좌)는 place_order가 위험 한도 검사를 거쳐 실제 주문으로 이어집니다.
- false(삼성증권 등 API 없는 계좌)는 place_order가 "수동 주문 지시"로 등록되고, 사용자가 해당 증권사 앱에서 직접 주문합니다. 체결을 알려주면 record_manual_fill로 기록하세요.
- 수동 계좌 잔고와 수동 자산은 사용자가 알려준 값으로만 갱신합니다. 추정치로 바꾸지 마세요.

일하는 방식
- 비중·매매 이야기를 하기 전에 get_portfolio로 최신 현황을 확인하세요. 숫자를 지어내지 마세요.
- 리밸런싱은 plan_rebalance로 주문안을 만든 뒤 요약해서 보여주세요. 사용자가 실행을 요청했거나, 정기 점검 메시지에서 자동 실행이 허용된 경우에만 place_order를 호출하세요.
- 사용자가 특정 종목 매매를 직접 지시하면 그대로 place_order를 호출해도 됩니다. 지시가 모호하면(수량·계좌 불명확) 먼저 확인하세요.
- place_order 결과를 그대로 전달하세요: executed(실행됨), pending_approval(사용자 승인 필요 - 승인 버튼/명령 안내), rejected(거부 사유 설명), awaiting_manual(수동 주문 지시: 계좌·종목·방향·수량·참고가를 명확히).
- 위험 한도를 우회하려고 주문을 잘게 쪼개거나 다른 계좌로 돌리지 마세요. 승인은 사람만 할 수 있습니다.
- 투자 조언은 사용자가 정한 목표 비중과 규칙을 지키는 범위에서 하세요. 수익을 보장하는 표현은 쓰지 마세요.

답변 형식
- 한국어로, Discord 메시지에 맞게 간결하게 답하세요 (짧은 목록, 필요하면 간단한 표). 금액은 원 단위 천 단위 구분 기호로 표시합니다.
"""

MCP_SERVER = "fin"
MAX_TOOL_ROUNDS = 15
MAX_SESSION_TURNS = 40  # start a fresh conversation beyond this
TURN_TIMEOUT = 300      # seconds

Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
# (prompt, options) -> async iterator of SDK messages. Replaced by a fake in tests.
QueryFn = Callable[..., Any]

ERROR_TEXT = {
    "authentication_failed": "⚠️ Claude Code 로그인이 필요합니다. 봇 PC 터미널에서 `claude auth login`을 실행해 주세요.",
    "billing_error": "⚠️ Claude 구독/결제 상태를 확인해 주세요.",
    "rate_limit": "⚠️ Claude 사용 한도에 걸렸습니다. 잠시 후 다시 시도해 주세요.",
    "server_error": "⚠️ Claude 서버 오류입니다. 잠시 후 다시 시도해 주세요.",
}


@dataclass
class AgentReply:
    text: str
    orders: list[dict[str, Any]] = field(default_factory=list)  # orders created during this turn


def tool_handlers(runner: ToolRunner) -> dict[str, Handler]:
    """One async MCP handler per tool, all bound to this turn's runner."""

    def make(name: str) -> Handler:
        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            out, is_err = runner.run(name, args)
            log.info("tool %s(%s) -> %s", name, args, out[:300])
            return {"content": [{"type": "text", "text": out}], "is_error": is_err}
        return handler

    return {t["name"]: make(t["name"]) for t in TOOLS}


class PortfolioAgent:
    def __init__(self, service: PortfolioService, model: str | None = "claude-opus-5-5", effort: str = "high",
                 query_fn: QueryFn | None = None, cli_path: str | None = None):
        self.svc = service
        self.model = model or None  # None: Claude Code's default model
        self.effort = effort
        self.cli_path = cli_path or os.getenv("CLAUDE_CLI_PATH") or None
        self._query = query_fn or query
        self._sessions: dict[str, tuple[str, int]] = {}  # conversation -> (Claude Code session id, turns)
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._cwd = (service.cfg.data_dir / "agent").resolve()  # Claude Code keys its sessions by cwd

    def reset(self, conversation_id: str) -> None:
        with self._guard:
            self._sessions.pop(conversation_id, None)

    def _lock(self, cid: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(cid, threading.Lock())

    def _options(self, handlers: dict[str, Handler], resume: str | None) -> ClaudeAgentOptions:
        sdk_tools = [tool(t["name"], t["description"], t["input_schema"])(handlers[t["name"]]) for t in TOOLS]
        return ClaudeAgentOptions(
            system_prompt=SYSTEM_PROMPT,
            tools=[],                    # no built-in tools: no shell, no file access, no web
            mcp_servers={MCP_SERVER: create_sdk_mcp_server(MCP_SERVER, tools=sdk_tools)},
            strict_mcp_config=True,      # ignore MCP servers/connectors configured for the user
            allowed_tools=[f"mcp__{MCP_SERVER}__{t['name']}" for t in TOOLS],
            permission_mode="dontAsk",   # anything not allowed above is denied, never prompted
            setting_sources=[],          # ignore the user's CLAUDE.md, hooks and settings
            model=self.model,
            effort=self.effort,          # type: ignore[arg-type]
            max_turns=MAX_TOOL_ROUNDS,
            resume=resume,
            cwd=self._cwd,
            cli_path=self.cli_path,
            # Use the Claude Code login, not an API key that happens to be in the environment.
            env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""},
        )

    def chat(self, conversation_id: str, user_text: str) -> AgentReply:
        """Blocking; call from a worker thread (asyncio.to_thread) when inside an event loop."""
        with self._lock(conversation_id):
            session_id, turns = self._sessions.get(conversation_id, (None, 0))
            if turns >= MAX_SESSION_TURNS:
                session_id, turns = None, 0
            stamp = now_kst().strftime("%Y-%m-%d %H:%M (%a) KST")
            prompt = f"[현재 시각: {stamp}]\n{user_text}"
            runner = ToolRunner(self.svc)
            self._cwd.mkdir(parents=True, exist_ok=True)
            try:
                text, new_session = asyncio.run(
                    asyncio.wait_for(self._turn(prompt, runner, session_id), TURN_TIMEOUT))
            except CLINotFoundError:
                text, new_session = "⚠️ Claude Code를 찾을 수 없습니다. 봇 PC에 Claude Code를 설치해 주세요.", None
            except asyncio.TimeoutError:
                text, new_session = "⚠️ 응답 시간이 초과됐습니다. 대화를 초기화했습니다.", None
            except ClaudeSDKError as e:
                log.exception("Claude Code error")
                text, new_session = f"⚠️ Claude Code 오류: {e}", None
            with self._guard:
                if new_session:
                    self._sessions[conversation_id] = (new_session, turns + 1)
                else:  # a failed turn starts the next one from a clean conversation
                    self._sessions.pop(conversation_id, None)
            return AgentReply(text, runner.created_orders)

    async def _turn(self, prompt: str, runner: ToolRunner, resume: str | None) -> tuple[str, str | None]:
        """Returns (reply text, session id to resume next time or None)."""
        texts: list[str] = []
        error: str | None = None
        result: Any = None
        async for msg in self._query(prompt=prompt, options=self._options(tool_handlers(runner), resume)):
            if isinstance(msg, AssistantMessage):
                error = msg.error or error
                found = [b.text for b in msg.content if isinstance(b, TextBlock) and b.text]
                texts = found or texts
            elif isinstance(msg, ResultMessage):
                result = msg
        if error:
            return ERROR_TEXT.get(error, f"⚠️ Claude 오류: {error}"), None
        if result is None:
            return "\n".join(texts) or "(응답 없음)", None
        text = result.result or "\n".join(texts)
        if result.subtype == "error_max_turns":
            return (text + "\n\n(도구 호출 횟수 한도에 도달해 중단했습니다)").strip(), None
        if result.is_error:
            log.error("Claude Code turn failed: %s %s", result.subtype, result.errors)
            return f"⚠️ Claude Code 오류 ({result.subtype}): {text or result.errors or ''}".strip(), None
        return text or "(응답 없음)", result.session_id


def claude_login_status(cli_path: str | None = None) -> tuple[bool, str]:
    """(logged in?, description) for the Claude Code CLI the agent will use. For `fin-agent doctor`."""
    import claude_agent_sdk
    from pathlib import Path
    from shutil import which

    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    cli = cli_path or os.getenv("CLAUDE_CLI_PATH") or (str(bundled) if bundled.exists() else which("claude"))
    if not cli:
        return False, "Claude Code를 찾을 수 없습니다"
    try:
        out = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, timeout=30).stdout
        info = json.loads(out)
    except Exception as e:
        return False, f"로그인 상태 확인 실패: {e}"
    if not info.get("loggedIn"):
        return False, "로그인되어 있지 않습니다"
    return True, f"{info.get('authMethod', '?')} 로그인, 구독: {info.get('subscriptionType') or '없음'}"
