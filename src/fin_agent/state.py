"""Tiny JSON-file store for state that the app owns (manual/paper accounts, off-broker assets)."""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable


class JsonStore:
    def __init__(self, path: Path, seed: Callable[[], dict[str, Any]]):
        self.path = path
        self._lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            self._write(seed())

    def read(self) -> dict[str, Any]:
        with self._lock:
            return json.loads(self.path.read_text(encoding="utf-8"))

    def update(self, fn: Callable[[dict[str, Any]], Any]) -> Any:
        """Read-modify-write under a lock. `fn` mutates the dict in place and may return a value."""
        with self._lock:
            data = self.read()
            result = fn(data)
            self._write(data)
            return result

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
