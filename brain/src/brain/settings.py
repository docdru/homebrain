"""Settings from the environment. Nothing here is secret."""

import os
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

from . import people as people_mod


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
    # The model that copies out the text in photos and scanned PDFs, and is used for nothing else.
    # Empty: the brain says it can't read pictures. It isn't BRAIN_MODEL by default, because a
    # model that can't see might make something up instead of failing.
    image_model: str = ""
    # Passed as reasoning_effort: "none" turns thinking off (the default: thinking is too slow
    # on a 16 GB laptop), "" keeps the model's default, or low/medium/high where supported.
    reasoning: str = "none"
    # Extra tokens allowed for thinking on top of each answer's own limit.
    think_tokens: int = 4096
    name: str = "Brain"
    todo_pages: list[str] = field(default_factory=lambda: ["Todos/Family.md"])
    notes_page: str = "Notes/Inbox.md"
    # Facts the family taught the brain with "learn: …"; editable in GitQuire.
    conventions_page: str = "Notes/Conventions.md"
    briefs_prefix: str = "Briefs/"
    # Folder for the dates from calendar files the family shares in Signal, one page per set.
    dates_prefix: str = "Notes/Dates/"
    files_inbox: str | None = "/Inbox/"
    max_docs_per_brief: int = 5
    # Names (as in Signal) -> GitQuire/Forgejo logins, for @mentions in the wiki.
    people: dict[str, str] = field(default_factory=dict)
    # Open items in shared (read-only) wikis with a due date go into the brief and reminders
    # ("all"), or not ("off"). Items without a date are only used when asked.
    shared_due: str = "all"
    # Page in the brain's wiki where "remind: …" adds action items.
    reminders_page: str = "Notes/Reminders.md"
    # Reminders without a time of day are posted at this time on their day.
    reminder_time: time = time(9, 0)
    # How many days before its last day a todo is posted, at 18:00, while it is still open.
    todo_remind_days: list[int] = field(default_factory=lambda: [7, 1])
    # How many days before a birthday to post it, at reminder_time; 0 is the day itself.
    birthday_remind_days: list[int] = field(default_factory=lambda: [7, 0])

    # Where the model may look up and change the brain's pages in free steps (free.py): "off",
    # "private" for private chats, or "all" for the group too.
    free_steps: str = "off"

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
            image_model=env.get("BRAIN_IMAGE_MODEL", cls.image_model).strip(),
            reasoning=env.get("BRAIN_REASONING", cls.reasoning),
            think_tokens=int(env.get("BRAIN_THINK_TOKENS", str(cls.think_tokens))),
            name=env.get("BRAIN_NAME", cls.name),
            todo_pages=_list(env.get("TODO_PAGES", "Todos/Family.md")),
            notes_page=env.get("NOTES_PAGE", cls.notes_page),
            conventions_page=env.get("CONVENTIONS_PAGE", cls.conventions_page),
            briefs_prefix=env.get("BRIEFS_PREFIX", cls.briefs_prefix),
            dates_prefix=env.get("DATES_PREFIX", cls.dates_prefix).rstrip("/") + "/",
            files_inbox=env.get("FILES_INBOX", "/Inbox/") or None,
            max_docs_per_brief=int(env.get("MAX_DOCS_PER_BRIEF", "5")),
            reminders_page=env.get("REMINDERS_PAGE", cls.reminders_page),
            reminder_time=_time(env.get("REMINDER_TIME", "09:00")),
            todo_remind_days=[int(d) for d in _list(env.get("TODO_REMIND_DAYS", "7,1"))],
            birthday_remind_days=[int(d) for d in _list(env.get("BIRTHDAY_REMIND_DAYS", "7,0"))],
            people=people_mod.parse(env.get("BRAIN_PEOPLE", "")),
            free_steps=_choice(env.get("BRAIN_FREE_STEPS") or "off", {"off", "private", "all"}),
            shared_due=_choice(env.get("SHARED_DUE", "all"), {"all", "off"}),
        )
