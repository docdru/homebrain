"""Append-only audit log: one JSON line per decision, no content."""

import json
import threading
import time
from pathlib import Path


class AuditLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, action: str, allowed: bool, **detail: object) -> None:
        entry = {"ts": round(time.time(), 3), "action": action, "allowed": allowed, **detail}
        line = json.dumps(entry, ensure_ascii=False, default=str)
        if not self.path:
            return
        with self._lock, self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
