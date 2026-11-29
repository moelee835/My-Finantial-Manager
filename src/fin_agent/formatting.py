"""Human-readable summaries used by Discord commands and the CLI (no LLM involved)."""
from __future__ import annotations

from typing import Any

SIDE_KO = {"buy": "매수", "sell": "매도"}
STATUS_KO = {
    "executed": "✅ 실행됨", "failed": "❌ 실패", "pending_approval": "⏳ 승인 대기",
    "rejected": "⛔ 거부", "expired": "⌛ 만료", "awaiting_manual": "📝 수동 주문 대기",
    "manual_filled": "✅ 수동 체결", "cancelled": "🚫 취소", "submitting": "… 전송 중",
}


def won(v: float | None) -> str:
    return "-" if v is None else f"{v:,.0f}원"


def portfolio_summary(p: dict[str, Any]) -> str:
    lines = [f"**총자산 {won(p['total_value'])}**" + ("  ⛔ 거래 중지 상태" if p.get("trading_halted") else "")]
    lines.append("\n**자산군 비중** (현재 / 목표)")
    for c in p["by_asset_class"]:
        tgt = "-" if c["target_pct"] is None else f"{c['target_pct']:.1f}%"
        lines.append(f"- {c['asset_class']}: {c['weight_pct']:.1f}% / {tgt}  ({won(c['value'])})")
    lines.append("\n**종목 비중** (현재 / 목표 / 괴리)")
    for s in p["by_symbol"]:
        tgt = "-" if s["target_pct"] is None else f"{s['target_pct']:.1f}%"
        drift = "" if s["drift_pct"] is None else f" / {s['drift_pct']:+.1f}%p"
        lines.append(f"- {s['name']}({s['symbol']}): {s['weight_pct']:.1f}% / {tgt}{drift}  {s['quantity']}주")
    lines.append("\n**계좌**")
    for a in p["accounts"]:
        mode = "자동" if a["auto_trading"] else "수동"
        lines.append(f"- {a['name']} [{mode}] 현금 {won(a['cash'])}, 종목 {len(a['holdings'])}개")
    for m in p["manual_assets"]:
        lines.append(f"- {m['name']} ({m['asset_class']}) {won(m['value'])}")
    for e in p.get("errors") or []:
        lines.append(f"⚠️ {e}")
    return "\n".join(lines)


def plan_summary(plan: dict[str, Any]) -> str:
    lines = [f"**리밸런싱 주문안** (총자산 {won(plan['total_value'])})"]
    for leg in plan["legs"]:
        tag = "📝수동" if leg["manual"] else "🤖자동"
        lines.append(f"- {tag} [{leg['account_id']}] {leg['name']}({leg['symbol']}) "
                     f"{SIDE_KO[leg['side']]} {leg['quantity']}주 ≈ {won(leg['est_amount'])} — {leg['reason']}")
    for n in plan["notes"]:
        lines.append(f"· {n}")
    return "\n".join(lines)


def order_line(o: dict[str, Any]) -> str:
    price = o.get("limit_price") or o.get("est_price")
    s = (f"#{o.get('order_id') or o.get('id')} {STATUS_KO.get(o.get('status', ''), o.get('status'))} "
         f"[{o.get('account_id')}] {o.get('name') or o.get('symbol')}({o.get('symbol')}) "
         f"{SIDE_KO.get(o.get('side', ''), o.get('side'))} {o.get('quantity')}주 @≈{won(price)}")
    if o.get("note"):
        s += f" — {o['note']}"
    if o.get("reasons"):
        s += " — " + "; ".join(o["reasons"])
    return s


def chunks(text: str, size: int = 1900) -> list[str]:
    """Split on line boundaries to fit Discord's 2000-char limit."""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > size:
            out.append(cur + line[: size - len(cur)])
            line, cur = line[size - len(cur):], ""
        if len(cur) + len(line) > size:
            out.append(cur)
            cur = ""
        cur += line
    if cur.strip():
        out.append(cur)
    return out or ["(빈 응답)"]
