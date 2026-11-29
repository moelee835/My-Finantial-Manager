"""Claude agent loop (Messages API + client-side tools).

The loop runs in this process because every tool touches local state or the Kiwoom API, which
only accepts calls from your registered IP. Risk limits are enforced in code (risk.py), not by
the model.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import anthropic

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

MAX_TOOL_ROUNDS = 15
MAX_HISTORY_MESSAGES = 80  # start a fresh conversation beyond this (history stays append-only until then)


@dataclass
class AgentReply:
    text: str
    orders: list[dict[str, Any]] = field(default_factory=list)  # orders created during this turn


class PortfolioAgent:
    def __init__(self, service: PortfolioService, model: str = "claude-opus-5-5", effort: str = "high",
                 client: Any = None):
        self.svc = service
        self.model = model
        self.effort = effort
        self.client = client or anthropic.Anthropic()
        self._histories: dict[str, list[dict[str, Any]]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def reset(self, conversation_id: str) -> None:
        with self._guard:
            self._histories.pop(conversation_id, None)

    def _lock(self, cid: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(cid, threading.Lock())

    def _create(self, messages: list[dict[str, Any]]) -> Any:
        return self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )

    def chat(self, conversation_id: str, user_text: str) -> AgentReply:
        with self._lock(conversation_id):
            history = self._histories.setdefault(conversation_id, [])
            if len(history) > MAX_HISTORY_MESSAGES:
                history.clear()
            # Volatile context goes in the user turn, not the system prompt, to keep the cache prefix stable.
            stamp = now_kst().strftime("%Y-%m-%d %H:%M (%a) KST")
            history.append({"role": "user", "content": f"[현재 시각: {stamp}]\n{user_text}"})
            runner = ToolRunner(self.svc)
            try:
                text = self._loop(history, runner)
            except anthropic.RateLimitError:
                text = "⚠️ Claude API 요청 한도에 걸렸습니다. 잠시 후 다시 시도해 주세요."
            except anthropic.APIConnectionError:
                text = "⚠️ Claude API에 연결할 수 없습니다. 네트워크를 확인해 주세요."
            except anthropic.APIStatusError as e:
                log.exception("Claude API error")
                text = f"⚠️ Claude API 오류 ({e.status_code}): {e.message}"
            if history and history[-1]["role"] == "user":
                # A failed turn must not leave a dangling user/tool_result message.
                self._histories[conversation_id] = []
            return AgentReply(text, runner.created_orders)

    def _loop(self, history: list[dict[str, Any]], runner: ToolRunner) -> str:
        texts: list[str] = []
        for _ in range(MAX_TOOL_ROUNDS):
            resp = self._create(history)
            # Append the full content (thinking blocks included) unchanged - required for tool loops.
            history.append({"role": "assistant", "content": resp.content})
            texts = [b.text for b in resp.content if getattr(b, "type", None) == "text" and b.text]

            if resp.stop_reason == "refusal":
                history.clear()
                return "요청을 처리할 수 없습니다. 표현을 바꿔 다시 요청해 주세요."
            if resp.stop_reason == "pause_turn":
                continue
            if resp.stop_reason == "max_tokens":
                # Never run a tool call that may have been cut off mid-generation.
                history.clear()
                return "\n".join(texts) + "\n\n(응답이 길어 잘렸습니다. 대화를 초기화했습니다)"
            tool_uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                return "\n".join(texts) or "(응답 없음)"

            results = []
            for tu in tool_uses:
                out, is_err = runner.run(tu.name, tu.input)
                log.info("tool %s(%s) -> %s", tu.name, tu.input, out[:300])
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": out, "is_error": is_err})
            history.append({"role": "user", "content": results})
        return "\n".join(texts) + "\n\n(도구 호출 횟수 한도에 도달해 중단했습니다)"
