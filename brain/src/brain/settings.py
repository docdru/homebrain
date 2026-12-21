"""Settings from the environment. Nothing here is secret."""

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo


def _time(value: str) -> time:
    hours, _, minutes = value.partition(":")
    return time(int(hours), int(minutes or 0))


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
    name: str = "Brain"
    todo_pages: list[str] = field(default_factory=lambda: ["Todos/Family.md"])
    notes_page: str = "Notes/Inbox.md"
    briefs_prefix: str = "Briefs/"
    files_inbox: str | None = "/Inbox/"
    max_docs_per_brief: int = 5
    # The brain's own calendar id at the gateway; None turns reminders off.
    own_calendar: str | None = "brain"
    # All-day reminders alert at this time on the day.
    all_day_alert: time = time(9, 0)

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
            name=env.get("BRAIN_NAME", cls.name),
            todo_pages=_list(env.get("TODO_PAGES", "Todos/Family.md")),
            notes_page=env.get("NOTES_PAGE", cls.notes_page),
            briefs_prefix=env.get("BRIEFS_PREFIX", cls.briefs_prefix),
            files_inbox=env.get("FILES_INBOX", "/Inbox/") or None,
            max_docs_per_brief=int(env.get("MAX_DOCS_PER_BRIEF", "5")),
            own_calendar=env.get("OWN_CALENDAR", "brain") or None,
            all_day_alert=_time(env.get("ALL_DAY_ALERT", "09:00")),
        )
