"""The brain's own state: a small SQLite file on its volume."""

import sqlite3
from pathlib import Path


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS seen_files (
                path TEXT PRIMARY KEY, mtime INTEGER NOT NULL);
        """)
        self.db.commit()

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO kv (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        self.db.commit()

    def file_seen(self, path: str, mtime: int) -> bool:
        row = self.db.execute("SELECT mtime FROM seen_files WHERE path = ?", (path,)).fetchone()
        return bool(row) and row[0] >= mtime

    def mark_file(self, path: str, mtime: int) -> None:
        self.db.execute("INSERT INTO seen_files (path, mtime) VALUES (?, ?) "
                        "ON CONFLICT(path) DO UPDATE SET mtime = excluded.mtime", (path, mtime))
        self.db.commit()
