"""SQLite order log: every order, approval request and manual instruction is recorded here."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")

# Status values
EXECUTED = "executed"                # sent to broker and accepted
FAILED = "failed"                    # broker rejected / error
PENDING_APPROVAL = "pending_approval"  # over the auto limit, waiting for a human
REJECTED = "rejected"                # blocked by risk guard or declined by a human
EXPIRED = "expired"                  # approval not given in time
AWAITING_MANUAL = "awaiting_manual"  # instruction for an account without API (삼성증권)
MANUAL_FILLED = "manual_filled"      # you executed it and recorded the fill
CANCELLED = "cancelled"

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  account_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  name TEXT,
  side TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  order_type TEXT NOT NULL,
  limit_price REAL,
  est_price REAL,
  est_amount REAL,
  fill_price REAL,
  reason TEXT,
  status TEXT NOT NULL,
  auto INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  broker_order_no TEXT,
  decided_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now_kst() -> datetime:
    return datetime.now(KST)


class Ledger:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(SCHEMA)

    def insert(self, **fields: Any) -> int:
        ts = now_kst().isoformat(timespec="seconds")
        fields.setdefault("created_at", ts)
        fields.setdefault("updated_at", ts)
        cols = ", ".join(fields)
        qs = ", ".join("?" for _ in fields)
        with self._lock, self._db:
            cur = self._db.execute(f"INSERT INTO orders ({cols}) VALUES ({qs})", tuple(fields.values()))
            return int(cur.lastrowid)

    def update(self, order_id: int, **fields: Any) -> None:
        fields["updated_at"] = now_kst().isoformat(timespec="seconds")
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self._db:
            self._db.execute(f"UPDATE orders SET {sets} WHERE id = ?", (*fields.values(), order_id))

    def get(self, order_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return dict(row) if row else None

    def list(self, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        q, args = "SELECT * FROM orders", []
        if status:
            q += " WHERE status = ?"
            args.append(status)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            return [dict(r) for r in self._db.execute(q, args).fetchall()]

    def auto_usage_today(self) -> tuple[float, int]:
        """(sum of est_amount, count) of auto-executed orders today (KST)."""
        day = now_kst().date().isoformat()
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(SUM(est_amount), 0), COUNT(*) FROM orders "
                "WHERE auto = 1 AND status = ? AND substr(created_at, 1, 10) = ?", (EXECUTED, day)).fetchone()
        return float(row[0]), int(row[1])

    def expire_stale(self, ttl_minutes: int) -> list[int]:
        cutoff = (now_kst() - timedelta(minutes=ttl_minutes)).isoformat(timespec="seconds")
        with self._lock:
            ids = [r[0] for r in self._db.execute(
                "SELECT id FROM orders WHERE status = ? AND created_at < ?", (PENDING_APPROVAL, cutoff))]
        for i in ids:
            self.update(i, status=EXPIRED, note="승인 대기 시간 초과")
        return ids

    # simple key/value flags (e.g. trading halt)
    def get_flag(self, k: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE k = ?", (k,)).fetchone()
        return row[0] if row else None

    def set_flag(self, k: str, v: str | None) -> None:
        with self._lock, self._db:
            if v is None:
                self._db.execute("DELETE FROM kv WHERE k = ?", (k,))
            else:
                self._db.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (k, v))
