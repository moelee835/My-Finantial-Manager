"""Command line: quick checks without Discord, plus an interactive chat with the agent.

  fin-agent status | plan | orders | chat
  fin-agent approve <id> | reject <id> | fill <id> <price> [qty]
  fin-agent import <account_id> <file.csv> | halt | resume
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
    p = sub.add_parser("approve"); p.add_argument("id", type=int)
    p = sub.add_parser("reject"); p.add_argument("id", type=int)
    p = sub.add_parser("fill"); p.add_argument("id", type=int); p.add_argument("price", type=float)
    p.add_argument("qty", type=int, nargs="?")
    p = sub.add_parser("import"); p.add_argument("account_id"); p.add_argument("file")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    secrets = load_secrets()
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
        agent = PortfolioAgent(svc, secrets.anthropic_model, secrets.agent_effort)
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


if __name__ == "__main__":
    main()
