"""Shared models for the Home Brain gateway API.

The gateway API is the stable contract between the brain and the world. Anything that can
replace the brain later talks to the gateway through these shapes.
"""

from datetime import date, datetime

from pydantic import BaseModel, Field


class Event(BaseModel):
    calendar: str
    uid: str
    title: str
    start: datetime | date
    end: datetime | date | None = None
    all_day: bool = False
    location: str | None = None
    description: str | None = None


class EventsResponse(BaseModel):
    events: list[Event]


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
    wiki: bool
    wiki_writable_prefixes: list[str]
    files: bool
    files_writable_dirs: list[str]
    messaging: bool
    llm_models: list[str]
