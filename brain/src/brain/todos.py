"""Todos and reminders are plain Markdown task lists on wiki pages.

GitQuire shows every `- [ ]` item in its action-item view, and reads `due: YYYY-MM-DD` in an
item as its due date. The brain adds `at: HH:MM` for a time of day; GitQuire leaves that as text.
"""

import re
from dataclasses import dataclass
from datetime import date, time

TASK = re.compile(r"^\s*[-*]\s+\[(?P<done>[ xX])\]\s+(?P<text>.+?)\s*$")
DUE = re.compile(r"(?:\bdue:?\s*|📅\s*)(?P<date>\d{4}-\d{2}-\d{2})", re.IGNORECASE)
AT = re.compile(r"\bat:\s*(?P<time>\d{1,2}:\d{2})\b", re.IGNORECASE)
ARROW = re.compile(r"\s+(?:→|->|-->)\s+")


@dataclass(frozen=True)
class Todo:
    page: str
    text: str
    done: bool
    line: str = ""
    due: date | None = None
    at: time | None = None


def _when(text: str) -> tuple[date | None, time | None]:
    due = at = None
    if m := DUE.search(text):
        try:
            due = date.fromisoformat(m["date"])
        except ValueError:
            due = None
    if m := AT.search(text):
        try:
            at = time.fromisoformat(m["time"].zfill(5))
        except ValueError:
            at = None
    return due, at


def _label(text: str) -> str:
    """The item's text without the resolution, due date and time."""
    text = ARROW.split(text, maxsplit=1)[0]
    text = AT.sub("", DUE.sub("", text))
    return " ".join(text.split())


def parse(page: str, markdown: str) -> list[Todo]:
    todos = []
    in_fence = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = TASK.match(line)
        if m:
            due, at = _when(m["text"])
            todos.append(Todo(page=page, text=_label(m["text"]) or m["text"],
                              done=m["done"] != " ", line=line, due=due, at=at))
    return todos


def fmt(day: date) -> str:
    return day.strftime("%a %d %b")


# With "://" or "www.", or a name with a path. "z. B." and "3.Januar" are none.
_LINK = re.compile(r"(?:\b[a-z][a-z0-9+.-]*://|\bwww\.)\S+|\b(?:[\w-]+\.)+[^\W\d_]{2,}/\S*",
                   re.IGNORECASE)
_BARE_NAME = re.compile(r"(?<=\w)[.\u3002\uff0e\uff61](?=[^\W\d_]{2})")


def without_links(text: str) -> str:
    """Text from outside, with nothing in it that a phone would make a link of."""
    return _BARE_NAME.sub(". ", _LINK.sub("(link left out)", text))


def one_line(text: str, limit: int = 500) -> str:
    """User text made safe to put on one Markdown line."""
    flat = " ".join(text.split())
    return flat[:limit]
