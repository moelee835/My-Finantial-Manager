"""Command line: quick checks without Discord, plus an interactive chat with the agent.

  fin-agent status | plan | orders | chat
  fin-agent approve <id> | reject <id> | fill <id> <price> [qty]
  fin-agent import <account_id> <file.csv> | halt | resume
  fin-agent doctor     # check settings before deploying
"""
from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from ..config import load_config, load_secrets
from ..formatting import order_line, plan_summary, portfolio_summary
from ..service import PortfolioService


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="fin-agent")
    ap.add_argument("--config", default="config/portfolio.yaml")
    ap.add_argument("--json", action="store_true", help="print raw JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("plan")
    sub.add_parser("orders")
    sub.add_parser("chat")
    sub.add_parser("halt")
    sub.add_parser("resume")
    sub.add_parser("doctor")
    p = sub.add_parser("approve"); p.add_argument("id", type=int)
    p = sub.add_parser("reject"); p.add_argument("id", type=int)
    p = sub.add_parser("fill"); p.add_argument("id", type=int); p.add_argument("price", type=float)
    p.add_argument("qty", type=int, nargs="?")
    p = sub.add_parser("import"); p.add_argument("account_id"); p.add_argument("file")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    secrets = load_secrets()
    if args.cmd == "doctor":
        raise SystemExit(doctor(args.config, secrets))
    svc = PortfolioService(load_config(args.config), secrets)
    out = lambda obj, text: print(json.dumps(obj, ensure_ascii=False, indent=2, default=str) if args.json else text)

    if args.cmd == "status":
        d = svc.portfolio(); out(d, portfolio_summary(d))
    elif args.cmd == "plan":
        d = svc.plan().to_dict(); out(d, plan_summary(d))
    elif args.cmd == "orders":
        rows = svc.orders(None, 30); out(rows, "\n".join(order_line(r) for r in rows) or "기록 없음")
    elif args.cmd == "approve":
        if input(f"주문 #{args.id}을(를) 승인하고 전송할까요? [y/N] ").strip().lower() == "y":
            r = svc.approve(args.id, "cli"); out(r, order_line(r) if r.get("order_id") else r.get("message"))
    elif args.cmd == "reject":
        r = svc.decline(args.id, "cli"); out(r, str(r.get("status") or r.get("message")))
    elif args.cmd == "fill":
        r = svc.record_manual_fill(args.id, args.price, args.qty, "cli"); out(r, str(r.get("status") or r.get("message")))
    elif args.cmd == "import":
        raw = Path(args.file).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp949")
        print(f"{svc.import_holdings_csv(args.account_id, text)}개 종목으로 갱신")
    elif args.cmd == "halt":
        svc.set_halt(True, "cli"); print("거래 중지")
    elif args.cmd == "resume":
        svc.set_halt(False, "cli"); print("거래 재개")
    elif args.cmd == "chat":
        from ..agent.agent import PortfolioAgent
        agent = PortfolioAgent(svc, secrets.claude_model, secrets.agent_effort)
        print("자산관리 에이전트입니다. 종료: Ctrl+D / 'exit'")
        while True:
            try:
                q = input("\n> ").strip()
            except EOFError:
                break
            if q in {"exit", "quit"}:
                break
            if not q:
                continue
            reply = agent.chat("cli", q)
            print(reply.text)
            for o in reply.orders:
                print("  " + order_line(o))
                if o.get("status") == "pending_approval":
                    print(f"  → 승인하려면: fin-agent approve {o['order_id']}")
                elif o.get("status") == "awaiting_manual":
                    print(f"  → 체결 후: fin-agent fill {o['order_id']} <체결가>")


def doctor(config_path: str, secrets) -> int:
    """Check configuration and connectivity. Returns the number of problems found."""
    import httpx

    problems = 0

    def check(ok: bool, label: str, hint: str = "") -> None:
        nonlocal problems
        print(("  [OK]  " if ok else "  [!!]  ") + label + ("" if ok or not hint else f"  → {hint}"))
        problems += 0 if ok else 1

    print("설정 파일")
    try:
        cfg = load_config(config_path)
        check(True, f"{config_path}: 계좌 {len(cfg.accounts)}개, 목표 종목 {len(cfg.targets)}개, "
                    f"목표 합계 {sum(t.weight for t in cfg.targets):.0%}")
    except Exception as e:
        check(False, f"{config_path} 읽기 실패: {e}", "config/portfolio.example.yaml 을 복사해서 수정하세요")
        return problems

    print("Claude Code (API 키 대신 이 PC의 로그인 사용)")
    from ..agent.agent import claude_login_status
    ok, desc = claude_login_status()
    check(ok, f"Claude Code: {desc}", "터미널에서 `claude auth login` 실행")

    print("키 / 토큰 (.env)")
    kiwoom = [a for a in cfg.accounts if a.broker == "kiwoom"]
    if kiwoom:
        check(bool(secrets.kiwoom_app_key and secrets.kiwoom_secret_key), "KIWOOM_APP_KEY / KIWOOM_SECRET_KEY")
    check(bool(secrets.discord_token), "DISCORD_BOT_TOKEN")
    check(secrets.discord_channel_id is not None, "DISCORD_CHANNEL_ID")
    check(bool(secrets.discord_allowed_user_ids), "DISCORD_ALLOWED_USER_IDS", "본인 Discord 사용자 ID")

    print("네트워크")
    try:
        ip = httpx.get("https://api.ipify.org", timeout=5).text.strip()
        print(f"  [i]   이 PC의 공인 IP: {ip}  ← 키움 포털에 이 IP를 등록하세요 (바뀌면 다시 등록)")
    except Exception as e:
        print(f"  [i]   공인 IP 확인 실패: {e}")

    print("계좌 연결")
    try:
        svc = PortfolioService(cfg, secrets)
    except Exception as e:
        check(False, f"서비스 초기화 실패: {e}")
        return problems
    for acc in cfg.accounts:
        try:
            snap = svc.brokers[acc.id].get_snapshot()
            check(True, f"{acc.name} [{acc.broker}{'/' + acc.env if acc.broker == 'kiwoom' else ''}]: "
                        f"종목 {len(snap.holdings)}개, 예수금 {snap.cash:,.0f}원")
        except Exception as e:
            check(False, f"{acc.name}: {e}", "키움이면 앱키·IP 등록·mock/real 설정 확인")

    print()
    print("문제 없음 - 봇을 시작해도 됩니다." if problems == 0 else f"문제 {problems}건 - 위 [!!] 항목을 해결하세요.")
    return problems


if __name__ == "__main__":
    main()
