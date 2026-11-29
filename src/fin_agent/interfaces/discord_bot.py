"""Discord bot: chat with the agent, approve orders with buttons, record manual (삼성증권) fills.

Only users listed in DISCORD_ALLOWED_USER_IDS can talk to the agent or press buttons, and only
in DISCORD_CHANNEL_ID (or in DMs).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Any

import discord
from discord.ext import commands, tasks

from ..agent.agent import PortfolioAgent
from ..config import Secrets, load_config, load_secrets
from ..formatting import chunks, order_line, plan_summary, portfolio_summary
from ..ledger import KST
from ..service import PortfolioService

log = logging.getLogger(__name__)


class Ctx:
    def __init__(self, svc: PortfolioService, agent: PortfolioAgent, secrets: Secrets):
        self.svc, self.agent, self.secrets = svc, agent, secrets

    def allowed(self, user: discord.abc.User) -> bool:
        return user.id in self.secrets.discord_allowed_user_ids


async def send_long(channel: discord.abc.Messageable, text: str) -> None:
    for part in chunks(text):
        await channel.send(part)


class ApprovalView(discord.ui.View):
    """승인/거절 buttons for an order over the auto limit."""

    def __init__(self, ctx: Ctx, order_id: int):
        super().__init__(timeout=ctx.svc.cfg.risk.approval_ttl_minutes * 60)
        self.ctx, self.order_id = ctx, order_id

    async def _guard(self, it: discord.Interaction) -> bool:
        if not self.ctx.allowed(it.user):
            await it.response.send_message("권한이 없습니다.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="승인", style=discord.ButtonStyle.success)
    async def approve(self, it: discord.Interaction, _: discord.ui.Button) -> None:
        if not await self._guard(it):
            return
        await it.response.defer()
        res = await asyncio.to_thread(self.ctx.svc.approve, self.order_id, f"discord:{it.user.id}")
        self.stop()
        await it.edit_original_response(view=None)
        await it.followup.send(order_line(res) if res.get("order_id") else f"⚠️ {res.get('message')}")

    @discord.ui.button(label="거절", style=discord.ButtonStyle.danger)
    async def decline(self, it: discord.Interaction, _: discord.ui.Button) -> None:
        if not await self._guard(it):
            return
        res = await asyncio.to_thread(self.ctx.svc.decline, self.order_id, f"discord:{it.user.id}")
        self.stop()
        await it.response.edit_message(view=None)
        await it.followup.send(f"#{self.order_id} 거절됨" if res.get("order_id") else f"⚠️ {res.get('message')}")


class FillModal(discord.ui.Modal, title="체결 내용 입력"):
    price = discord.ui.TextInput(label="체결가 (원)", placeholder="예: 71500")
    quantity = discord.ui.TextInput(label="체결 수량 (비우면 전량)", required=False)

    def __init__(self, ctx: Ctx, order_id: int):
        super().__init__()
        self.ctx, self.order_id = ctx, order_id

    async def on_submit(self, it: discord.Interaction) -> None:
        try:
            price = float(str(self.price.value).replace(",", ""))
            qty = int(str(self.quantity.value).replace(",", "")) if str(self.quantity.value).strip() else None
        except ValueError:
            await it.response.send_message("숫자를 입력해 주세요.", ephemeral=True)
            return
        res = await asyncio.to_thread(self.ctx.svc.record_manual_fill, self.order_id, price, qty,
                                      f"discord:{it.user.id}")
        msg = f"#{self.order_id} 체결 기록 완료 ({price:,.0f}원)" if res.get("status") == "manual_filled" \
            else f"⚠️ {res.get('message')}"
        await it.response.send_message(msg)


class ManualOrderView(discord.ui.View):
    """For accounts without API (삼성증권): mark the instruction as filled or cancel it."""

    def __init__(self, ctx: Ctx, order_id: int):
        super().__init__(timeout=24 * 3600)
        self.ctx, self.order_id = ctx, order_id

    @discord.ui.button(label="체결 완료 입력", style=discord.ButtonStyle.primary)
    async def filled(self, it: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.ctx.allowed(it.user):
            await it.response.send_message("권한이 없습니다.", ephemeral=True)
            return
        await it.response.send_modal(FillModal(self.ctx, self.order_id))

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary)
    async def cancel(self, it: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.ctx.allowed(it.user):
            await it.response.send_message("권한이 없습니다.", ephemeral=True)
            return
        await asyncio.to_thread(self.ctx.svc.decline, self.order_id, f"discord:{it.user.id}")
        self.stop()
        await it.response.edit_message(view=None)
        await it.followup.send(f"#{self.order_id} 수동 주문 지시 취소")


async def post_orders(ctx: Ctx, channel: discord.abc.Messageable, orders: list[dict[str, Any]]) -> None:
    for o in orders:
        oid = o.get("order_id")
        if o.get("status") == "pending_approval":
            await channel.send(f"⏳ **승인 요청** {order_line(o)}", view=ApprovalView(ctx, oid))
        elif o.get("status") == "awaiting_manual":
            acc = ctx.svc.cfg.account(o["account_id"]).name
            await channel.send(f"📝 **{acc} 앱에서 직접 주문해 주세요**\n{order_line(o)}",
                               view=ManualOrderView(ctx, oid))


def build_bot(ctx: Ctx) -> commands.Bot:
    intents = discord.Intents.default()
    intents.message_content = True
    bot = commands.Bot(command_prefix="!", intents=intents)
    chan_id = ctx.secrets.discord_channel_id

    def in_scope(msg: discord.Message) -> bool:
        return ctx.allowed(msg.author) and (
            isinstance(msg.channel, discord.DMChannel) or chan_id is None or msg.channel.id == chan_id)

    @bot.check
    async def only_allowed(c: commands.Context) -> bool:
        return in_scope(c.message)

    @bot.event
    async def on_ready() -> None:
        log.info("logged in as %s", bot.user)
        if ctx.secrets.daily_check_time and not daily_check.is_running():
            daily_check.start()

    @bot.event
    async def on_message(msg: discord.Message) -> None:
        if msg.author.bot or not in_scope(msg):
            return
        if msg.content.startswith("!"):
            await bot.process_commands(msg)
            return
        if not msg.content.strip():
            return
        async with msg.channel.typing():
            reply = await asyncio.to_thread(ctx.agent.chat, f"discord:{msg.channel.id}", msg.content)
        await send_long(msg.channel, reply.text)
        await post_orders(ctx, msg.channel, reply.orders)

    @bot.command(name="status", help="현재 자산 현황/비중 (AI 없이 바로 조회)")
    async def status(c: commands.Context) -> None:
        p = await asyncio.to_thread(ctx.svc.portfolio)
        await send_long(c.channel, portfolio_summary(p))

    @bot.command(name="plan", help="리밸런싱 주문안 계산 (실행 안 함)")
    async def plan(c: commands.Context) -> None:
        p = await asyncio.to_thread(lambda: ctx.svc.plan().to_dict())
        await send_long(c.channel, plan_summary(p))

    @bot.command(name="pending", help="승인 대기 / 수동 주문 대기 목록")
    async def pending(c: commands.Context) -> None:
        rows = await asyncio.to_thread(lambda: ctx.svc.orders("pending_approval", 20)
                                       + ctx.svc.orders("awaiting_manual", 20))
        await send_long(c.channel, "\n".join(order_line(r) for r in rows) or "대기 중인 주문이 없습니다.")
        await post_orders(ctx, c.channel, [{**r, "order_id": r["id"]} for r in rows])

    @bot.command(name="orders", help="최근 주문 기록")
    async def orders(c: commands.Context, limit: int = 15) -> None:
        rows = await asyncio.to_thread(ctx.svc.orders, None, min(limit, 50))
        await send_long(c.channel, "\n".join(order_line(r) for r in rows) or "기록이 없습니다.")

    @bot.command(name="approve", help="!approve <주문번호>")
    async def approve(c: commands.Context, order_id: int) -> None:
        res = await asyncio.to_thread(ctx.svc.approve, order_id, f"discord:{c.author.id}")
        await c.send(order_line(res) if res.get("order_id") else f"⚠️ {res.get('message')}")

    @bot.command(name="reject", help="!reject <주문번호>  (승인 대기 거절 / 수동 지시 취소)")
    async def reject(c: commands.Context, order_id: int) -> None:
        res = await asyncio.to_thread(ctx.svc.decline, order_id, f"discord:{c.author.id}")
        await c.send(f"#{order_id} → {res.get('status')}" if res.get("order_id") else f"⚠️ {res.get('message')}")

    @bot.command(name="fill", help="!fill <주문번호> <체결가> [수량]  (수동 계좌 체결 기록)")
    async def fill(c: commands.Context, order_id: int, price: float, quantity: int | None = None) -> None:
        res = await asyncio.to_thread(ctx.svc.record_manual_fill, order_id, price, quantity,
                                      f"discord:{c.author.id}")
        await c.send(f"#{order_id} 체결 기록 완료" if res.get("status") == "manual_filled"
                     else f"⚠️ {res.get('message')}")

    @bot.command(name="import", help="!import <계좌ID> + CSV 첨부 (수동 계좌 잔고 일괄 갱신)")
    async def import_csv(c: commands.Context, account_id: str) -> None:
        if not c.message.attachments:
            await c.send("CSV 파일을 첨부해 주세요 (열: 종목코드, 종목명, 보유수량, 매입단가).")
            return
        raw = await c.message.attachments[0].read()
        text = next((raw.decode(enc) for enc in ("utf-8-sig", "cp949") if _decodes(raw, enc)), None)
        if text is None:
            await c.send("파일 인코딩을 읽을 수 없습니다 (UTF-8 또는 CP949).")
            return
        try:
            n = await asyncio.to_thread(ctx.svc.import_holdings_csv, account_id, text)
        except (ValueError, KeyError) as e:
            await c.send(f"⚠️ {e}")
            return
        await c.send(f"{account_id}: {n}개 종목으로 잔고를 갱신했습니다.")

    @bot.command(name="halt", help="모든 전자 주문 즉시 중지")
    async def halt(c: commands.Context) -> None:
        ctx.svc.set_halt(True, f"discord:{c.author.id}")
        await c.send("⛔ 거래를 중지했습니다. 재개: !resume")

    @bot.command(name="resume", help="거래 중지 해제")
    async def resume(c: commands.Context) -> None:
        ctx.svc.set_halt(False, f"discord:{c.author.id}")
        await c.send("▶️ 거래를 재개했습니다.")

    @bot.command(name="reset", help="AI 대화 기록 초기화")
    async def reset(c: commands.Context) -> None:
        ctx.agent.reset(f"discord:{c.channel.id}")
        await c.send("대화를 초기화했습니다.")

    @bot.event
    async def on_command_error(c: commands.Context, err: commands.CommandError) -> None:
        if isinstance(err, commands.CheckFailure):
            return
        if isinstance(err, (commands.MissingRequiredArgument, commands.BadArgument)):
            await c.send(f"사용법: !{c.command.name} {c.command.signature}" if c.command else str(err))
            return
        log.exception("command error", exc_info=err)
        await c.send(f"⚠️ 오류: {err}")

    hh, mm = (ctx.secrets.daily_check_time or "09:20").split(":")

    @tasks.loop(time=dt.time(int(hh), int(mm), tzinfo=KST))
    async def daily_check() -> None:
        if dt.datetime.now(KST).weekday() >= 5 or chan_id is None:
            return
        channel = bot.get_channel(chan_id) or await bot.fetch_channel(chan_id)
        if ctx.svc.cfg.rebalance.daily_check_executes:
            prompt = ("[정기 점검] get_portfolio로 현황을 확인하고 plan_rebalance로 주문안을 만든 뒤, "
                      "주문안의 각 항목을 place_order로 제출해줘 (자동 계좌는 한도 검사 후 실행, 수동 계좌는 수동 주문 지시). "
                      "필요한 매매가 없으면 현황만 요약해줘.")
        else:
            prompt = "[정기 점검] 현황과 목표 비중 괴리를 요약하고 리밸런싱 주문안을 보여줘. 주문은 넣지 마."
        reply = await asyncio.to_thread(ctx.agent.chat, f"daily:{dt.date.today()}", prompt)
        await send_long(channel, "🗓️ **정기 점검**\n" + reply.text)
        await post_orders(ctx, channel, reply.orders)

    return bot


def _decodes(raw: bytes, enc: str) -> bool:
    try:
        raw.decode(enc)
        return True
    except UnicodeDecodeError:
        return False


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    secrets = load_secrets()
    if not secrets.discord_token:
        raise SystemExit("DISCORD_BOT_TOKEN이 .env에 없습니다")
    if not secrets.discord_allowed_user_ids:
        raise SystemExit("DISCORD_ALLOWED_USER_IDS가 비어 있습니다 (본인 Discord 사용자 ID를 넣어주세요)")
    svc = PortfolioService(load_config(), secrets)
    agent = PortfolioAgent(svc, secrets.anthropic_model, secrets.agent_effort)
    build_bot(Ctx(svc, agent, secrets)).run(secrets.discord_token, log_handler=None)


if __name__ == "__main__":
    main()
