"""Shared models for the Home Brain gateway API.

The gateway API is the stable contract between the brain and the world. Anything that can
replace the brain later talks to the gateway through these shapes.
"""

import re
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field

_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _date_or_datetime(value: object) -> object:
    """'2026-12-24' is a date (all day), not midnight; anything longer is a datetime."""
    if isinstance(value, str) and _DATE_ONLY.match(value):
        return date.fromisoformat(value)
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    return value


When = Annotated[datetime | date, BeforeValidator(_date_or_datetime)]


class Event(BaseModel):
    calendar: str
    uid: str
    title: str
    start: When
    end: When | None = None
    all_day: bool = False
    location: str | None = None
    description: str | None = None


class EventsResponse(BaseModel):
    events: list[Event]


class OwnEventCreate(BaseModel):
    """An event in the brain's own calendar, which the family subscribes to on their phones."""

    title: str = Field(min_length=1, max_length=200)
    start: When
    end: When | None = None
    description: str | None = Field(default=None, max_length=2000)
    # Alert this many minutes before the start (negative: after it, e.g. -540 for 09:00 on an
    # all-day event). None for no alert.
    alarm_minutes_before: int | None = Field(default=None, ge=-1440, le=10080)


class OwnEventCreated(BaseModel):
    uid: str


class WikiPage(BaseModel):
    path: str
    content: str


class WikiPageWrite(BaseModel):
    content: str
    message: str | None = Field(default=None, max_length=200)


class WikiAppend(BaseModel):
    text: str
    message: str | None = Field(default=None, max_length=200)


class WikiList(BaseModel):
    paths: list[str]


class WikiHit(BaseModel):
    path: str
    line: str


class WikiSearchResult(BaseModel):
    hits: list[WikiHit]


class FileEntry(BaseModel):
    path: str
    name: str
    is_dir: bool
    size: int = 0
    mtime: int = 0


class FileList(BaseModel):
    entries: list[FileEntry]


class FileText(BaseModel):
    path: str
    text: str
    truncated: bool = False
    extracted: bool = True


class FileTextWrite(BaseModel):
    text: str


class InboundMessage(BaseModel):
    id: int
    sender: str
    text: str
    timestamp: int
    in_group: bool


class Inbox(BaseModel):
    messages: list[InboundMessage]


class OutboundMessage(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class Capabilities(BaseModel):
    calendars: list[str]
    own_calendar: str | None = None
    wiki: bool
    shared_wikis: list[str] = []
    wiki_writable_prefixes: list[str]
    files: bool
    files_writable_dirs: list[str]
    messaging: bool
    llm_models: list[str]
