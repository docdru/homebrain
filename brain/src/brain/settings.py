"""Settings from the environment. Nothing here is secret."""

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo


def _time(value: str) -> time:
    hours, _, minutes = value.partition(":")
    return time(int(hours), int(minutes or 0))


def _choice(value: str, allowed: set[str]) -> str:
    v = value.strip().lower()
    if v not in allowed:
        raise ValueError(f"{v!r} is not one of {sorted(allowed)}")
    return v


def _list(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    gateway_url: str = "http://gateway:8000"
    db_path: Path = Path("/data/brain.sqlite")
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("UTC"))
    brief_time: time = time(7, 0)
    brief_cutoff: time = time(12, 0)
    model: str = "qwen3.5:9b"
    # Passed as reasoning_effort: "none" turns thinking off (the default: thinking is too slow
    # on a 16 GB laptop), "" keeps the model's default, or low/medium/high where supported.
    reasoning: str = "none"
    # Extra tokens allowed for thinking on top of each answer's own limit.
    think_tokens: int = 4096
    name: str = "Brain"
    todo_pages: list[str] = field(default_factory=lambda: ["Todos/Family.md"])
    notes_page: str = "Notes/Inbox.md"
    briefs_prefix: str = "Briefs/"
    files_inbox: str | None = "/Inbox/"
    max_docs_per_brief: int = 5
    # Open items in shared (read-only) wikis. "todos" and the brief list items from pages
    # under these prefixes ("family:Lists/" or "Lists/" for every shared wiki; "*" = all).
    shared_todo_pages: list[str] = field(default_factory=list)
    # Items with a due date in shared wikis: "all" pages, only the "listed" ones, or "off".
    shared_due: str = "all"
    # Page in the brain's wiki where "remind: …" adds action items.
    reminders_page: str = "Notes/Reminders.md"
    # Reminders without a time of day are posted at this time on their day.
    reminder_time: time = time(9, 0)

    @property
    def reminder_sources(self) -> list[str]:
        """Pages whose open items with a due date get a message when due."""
        return [self.reminders_page, *[p for p in self.todo_pages if p != self.reminders_page]]

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        return cls(
            gateway_url=env.get("GATEWAY_URL", cls.gateway_url),
            db_path=Path(env.get("BRAIN_DB", str(cls.db_path))),
            tz=ZoneInfo(env.get("BRAIN_TZ", "UTC")),
            brief_time=_time(env.get("BRIEF_TIME", "07:00")),
            brief_cutoff=_time(env.get("BRIEF_CUTOFF", "12:00")),
            model=env.get("BRAIN_MODEL", cls.model),
            reasoning=env.get("BRAIN_REASONING", cls.reasoning),
            think_tokens=int(env.get("BRAIN_THINK_TOKENS", str(cls.think_tokens))),
            name=env.get("BRAIN_NAME", cls.name),
            todo_pages=_list(env.get("TODO_PAGES", "Todos/Family.md")),
            notes_page=env.get("NOTES_PAGE", cls.notes_page),
            briefs_prefix=env.get("BRIEFS_PREFIX", cls.briefs_prefix),
            files_inbox=env.get("FILES_INBOX", "/Inbox/") or None,
            max_docs_per_brief=int(env.get("MAX_DOCS_PER_BRIEF", "5")),
            reminders_page=env.get("REMINDERS_PAGE", cls.reminders_page),
            reminder_time=_time(env.get("REMINDER_TIME", "09:00")),
            shared_todo_pages=_list(env.get("SHARED_TODO_PAGES", "")),
            shared_due=_choice(env.get("SHARED_DUE", "all"), {"all", "listed", "off"}),
        )
