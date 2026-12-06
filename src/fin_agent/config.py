"""Load settings from .env (secrets) and config/portfolio.yaml (portfolio, targets, risk limits)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


@dataclass
class HoldingSeed:
    symbol: str
    name: str
    quantity: int
    avg_price: float


@dataclass
class AccountConfig:
    id: str
    name: str
    broker: str                 # "kiwoom" | "paper" | "manual"
    env: str = "mock"           # kiwoom only: "mock" | "real"
    initial_cash: float = 0.0   # manual / paper only (seed values)
    initial_holdings: list[HoldingSeed] = field(default_factory=list)


@dataclass
class Target:
    symbol: str
    name: str
    asset_class: str
    weight: float  # fraction of TOTAL assets (0.20 = 20%)


@dataclass
class ManualAssetSeed:
    name: str
    asset_class: str
    value: float
    note: str = ""


@dataclass
class RebalanceConfig:
    band: float = 0.02               # trade only when |current - target| > band (absolute)
    min_trade_amount: float = 100_000
    cash_buffer: float = 500_000      # keep this much cash in each trading account
    preferred_account: str | None = None  # account that receives buys first (usually the auto one)
    daily_check_executes: bool = True     # scheduled check places orders (risk-gated) instead of only reporting


@dataclass
class RiskConfig:
    auto_execute: bool = True
    max_order_amount: float = 1_000_000     # per order, above → human approval
    max_daily_amount: float = 3_000_000     # sum of auto-executed orders per day
    max_orders_per_day: int = 10
    max_position_weight: float = 0.35       # post-trade weight of one symbol in total assets → reject
    max_limit_price_deviation: float = 0.03  # limit price vs current price → reject
    market_hours_only: bool = True
    approval_ttl_minutes: int = 30


@dataclass
class AppConfig:
    accounts: list[AccountConfig]
    targets: list[Target]
    manual_assets: list[ManualAssetSeed]
    asset_class_targets: dict[str, float]
    rebalance: RebalanceConfig
    risk: RiskConfig
    static_prices: dict[str, float]
    cash_asset_class: str = "현금"
    data_dir: Path = Path("data")

    def target_for(self, symbol: str) -> Target | None:
        return next((t for t in self.targets if t.symbol == symbol), None)

    def account(self, account_id: str) -> AccountConfig:
        for a in self.accounts:
            if a.id == account_id:
                return a
        raise KeyError(f"unknown account: {account_id}")


@dataclass
class Secrets:
    kiwoom_app_key: str | None
    kiwoom_secret_key: str | None
    claude_model: str | None  # None: Claude Code's default
    agent_effort: str
    discord_token: str | None
    discord_channel_id: int | None
    discord_allowed_user_ids: set[int]
    daily_check_time: str | None  # "HH:MM" KST, weekdays


def _norm_symbol(s: Any) -> str:
    s = str(s).strip().upper()
    if len(s) == 7 and s[0] in "AJQ":  # Kiwoom prefixes: A 주식, J ELW, Q ETN
        s = s[1:]
    return s.zfill(6) if s.isdigit() else s


def load_config(path: str | os.PathLike = "config/portfolio.yaml") -> AppConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}

    accounts = []
    for a in raw.get("accounts", []):
        accounts.append(AccountConfig(
            id=str(a["id"]),
            name=str(a.get("name", a["id"])),
            broker=str(a["broker"]).lower(),
            env=str(a.get("env", "mock")).lower(),
            initial_cash=float(a.get("cash", 0)),
            initial_holdings=[
                HoldingSeed(_norm_symbol(h["symbol"]), str(h.get("name", h["symbol"])),
                            int(h["quantity"]), float(h.get("avg_price", 0)))
                for h in a.get("holdings", []) or []
            ],
        ))
    if not accounts:
        raise ValueError("config: at least one account is required")
    if len({a.id for a in accounts}) != len(accounts):
        raise ValueError("config: account ids must be unique")
    for a in accounts:
        if a.broker not in {"kiwoom", "paper", "manual"}:
            raise ValueError(f"config: account {a.id}: broker must be kiwoom, paper or manual")

    targets = [
        Target(_norm_symbol(t["symbol"]), str(t.get("name", t["symbol"])),
               str(t.get("asset_class", "주식")), float(t["weight"]))
        for t in raw.get("targets", []) or []
    ]
    total_w = sum(t.weight for t in targets)
    if total_w > 1.0 + 1e-9:
        raise ValueError(f"config: target weights sum to {total_w:.2%} (> 100%)")

    rb = raw.get("rebalance", {}) or {}
    rk = raw.get("risk", {}) or {}
    cfg = AppConfig(
        accounts=accounts,
        targets=targets,
        manual_assets=[
            ManualAssetSeed(str(m["name"]), str(m.get("asset_class", "현금")),
                            float(m["value"]), str(m.get("note", "")))
            for m in raw.get("manual_assets", []) or []
        ],
        asset_class_targets={str(k): float(v) for k, v in (raw.get("asset_classes") or {}).items()},
        rebalance=RebalanceConfig(**{k: v for k, v in rb.items() if k in RebalanceConfig.__dataclass_fields__}),
        risk=RiskConfig(**{k: v for k, v in rk.items() if k in RiskConfig.__dataclass_fields__}),
        static_prices={_norm_symbol(k): float(v) for k, v in (raw.get("prices") or {}).items()},
        cash_asset_class=str(raw.get("cash_asset_class", "현금")),
        data_dir=Path(raw.get("data_dir", "data")),
    )
    if cfg.rebalance.preferred_account:
        cfg.account(cfg.rebalance.preferred_account)  # validate
    return cfg


def load_secrets() -> Secrets:
    load_dotenv()
    chan = os.getenv("DISCORD_CHANNEL_ID")
    users = os.getenv("DISCORD_ALLOWED_USER_IDS", "")
    return Secrets(
        kiwoom_app_key=os.getenv("KIWOOM_APP_KEY") or None,
        kiwoom_secret_key=os.getenv("KIWOOM_SECRET_KEY") or None,
        claude_model=os.getenv("CLAUDE_MODEL", "claude-opus-5-5") or None,
        agent_effort=os.getenv("AGENT_EFFORT") or "high",
        discord_token=os.getenv("DISCORD_BOT_TOKEN") or None,
        discord_channel_id=int(chan) if chan else None,
        discord_allowed_user_ids={int(u) for u in users.replace(" ", "").split(",") if u},
        daily_check_time=os.getenv("DAILY_CHECK_TIME", "09:20") or None,
    )
