"""Counts that start again every day and survive a restart."""

import json
from datetime import date
from pathlib import Path


class DailyCount:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def today(self) -> int:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            return 0
        return int(data.get("count", 0)) if data.get("date") == date.today().isoformat() else 0

    def add(self) -> None:
        self.path.write_text(json.dumps({"date": date.today().isoformat(),
                                         "count": self.today() + 1}))
