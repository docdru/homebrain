"""Reminders as action items in the brain's own wiki, with a Signal message when they are due.

`remind: Friday 9:00 order the gift` adds `- [ ] order the gift (Alex) due: 2026-12-26 at: 09:00`
to the reminders page. GitQuire lists it with the other action items and the family can edit or
tick it off there. Any open item with a due date on the reminders page or a todo page gets a
message in the group at its time (or at REMINDER_TIME when it has none).

Code decides that a reminder is created (the family wrote "remind: …"); the model only reads the
date, time and title out of that one message, and code checks what it returns.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from pydantic import BaseModel, Field

from . import people, shared_todos
from . import todos as todo_mod
from .gateway_client import Gateway
from .llm import Llm, LlmError
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)

LIST_KEY = "reminder_list"
MAX_AHEAD = timedelta(days=366)
# A reminder missed while the computer slept is still sent within this window.
CATCH_UP = timedelta(hours=12)
EXAMPLE = '"remind: Friday 9:00 order the gift"'

EXTRACT_SYSTEM = """You read one reminder request from a family chat and return its parts.
Today is {today}. The family's time zone is {tz}.
The request may be English or German. Resolve relative dates ("Friday", "morgen",
"next week", "in zwei Wochen", "on the 3rd") to a date on or after today.
Return JSON only: title (what to remember, in the language written, without the date and time
words), date (YYYY-MM-DD), time (HH:MM in 24 hours, or null if no time of day is given)."""


class ReminderFields(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    time: str | None = Field(default=None, pattern=r"^\d{1,2}:\d{2}$")


class ReminderRejected(Exception):
    pass


@dataclass(frozen=True)
class Planned:
    title: str
    day: date
    at: time | None


def check(fields: ReminderFields, now: datetime,
          known: dict[str, str] | None = None) -> Planned:
    try:
        day = date.fromisoformat(fields.date)
        at = time.fromisoformat(fields.time.zfill(5)) if fields.time else None
    except ValueError as exc:
        raise ReminderRejected("I could not read that date.") from exc
    if day < now.date():
        raise ReminderRejected("That date has passed.")
    if day > now.date() + MAX_AHEAD:
        raise ReminderRejected("That is more than a year away.")
    if at and datetime.combine(day, at, now.tzinfo) <= now:
        raise ReminderRejected("That time has passed.")
    title = todo_mod.one_line(fields.title, 200)
    # Keep the line parseable: no stray due:/at: in the title, and only mentions of known
    # family members (as their wiki login), so GitQuire notifies no one else.
    title = people.to_wiki(todo_mod.DUE.sub("", todo_mod.AT.sub("", title)), known or {})
    return Planned(title=" ".join(title.split()) or "Reminder", day=day, at=at)


def to_line(p: Planned, requested_by: str) -> str:
    line = f"- [ ] {p.title} ({todo_mod.one_line(requested_by, 40)}) due: {p.day.isoformat()}"
    return line + (f" at: {p.at.strftime('%H:%M')}" if p.at else "")


def describe(day: date, at: time | None) -> str:
    when = day.strftime("%a %d %b")
    return f"{when} {at.strftime('%H:%M')}" if at else when


async def extract(text: str, llm: Llm, now: datetime) -> ReminderFields:
    """What the model reads out of one request; `check` checks it."""
    return await llm.structured(
        EXTRACT_SYSTEM.format(today=now.strftime("%A %Y-%m-%d"), tz=now.tzinfo),
        text, ReminderFields, max_tokens=200)


async def create(text: str, sender: str, gw: Gateway, llm: Llm, settings: Settings) -> str:
    now = datetime.now(settings.tz)
    try:
        fields = await extract(text, llm, now)
    except LlmError:
        return f"I could not work out when. Try e.g. {EXAMPLE}."
    try:
        planned = check(fields, now, settings.people)
    except ReminderRejected as exc:
        return f"{exc} Try e.g. {EXAMPLE}."
    await gw.wiki_append(settings.reminders_page, to_line(planned, sender),
                         f"Reminder from {sender}")
    at = planned.at or settings.reminder_time
    return (f"Reminder set: {planned.title}, {describe(planned.day, at)}. I'll post it in the "
            f"family group then. It is in {settings.reminders_page.removesuffix('.md')}.")


async def all_items(gw: Gateway, settings: Settings) -> list[todo_mod.Todo]:
    items: list[todo_mod.Todo] = []
    for page in settings.reminder_sources:
        text = await gw.wiki_page(page)
        if text:
            items.extend(todo_mod.parse(page, text))
    items.extend(await shared_todos.due_items(gw, settings))
    return items


def due_at(item: todo_mod.Todo, settings: Settings) -> datetime:
    assert item.due
    return datetime.combine(item.due, item.at or settings.reminder_time, settings.tz)


async def upcoming(gw: Gateway, settings: Settings, store: Store) -> str:
    today = datetime.now(settings.tz).date()
    items = sorted((i for i in await all_items(gw, settings)
                    if not i.done and i.due and i.due >= today),
                   key=lambda i: due_at(i, settings))[:20]
    store.set(LIST_KEY, json.dumps([[i.page, i.line, i.text] for i in items]))
    if not items:
        return "No reminders coming up."
    lines = [f"{n}. {describe(i.due, i.at)}: {i.text}"  # type: ignore[arg-type]
             for n, i in enumerate(items, 1)]
    return "Reminders:\n" + "\n".join(lines) + '\n"cancel reminder 2" removes number 2.'


async def cancel(number: int, gw: Gateway, store: Store) -> str:
    listed = json.loads(store.get(LIST_KEY, "[]") or "[]")
    if not 1 <= number <= len(listed):
        return 'Send "reminders" first, then cancel one by its number.'
    page, line, title = listed[number - 1]
    if shared_todos.is_shared(page):
        where = page.removesuffix(".md")
        return f'"{title}" is in {where}, which I can only read; tick it off there.'
    content = await gw.wiki_page(page) or ""
    lines = content.split("\n")
    if line not in lines:
        return f'"{title}" has changed or is gone; edit it in the wiki.'
    lines[lines.index(line)] = line.replace("[ ]", "[x]", 1) + " → cancelled"
    await gw.wiki_write(page, "\n".join(lines), f"Cancel reminder: {title}")
    del listed[number - 1]
    store.set(LIST_KEY, json.dumps(listed))
    return f"Cancelled: {title}."


def _key(item: todo_mod.Todo) -> str:
    raw = f"{item.page}|{item.text}|{item.due}|{item.at}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


async def send_due(gw: Gateway, settings: Settings, store: Store, now: datetime) -> int:
    """Post every open item that is due now (or was, within the catch-up window)."""
    sent = 0
    for item in await all_items(gw, settings):
        if item.done or not item.due:
            continue
        when = due_at(item, settings)
        if not (now - CATCH_UP <= when <= now) or store.reminder_sent(_key(item)):
            continue
        late = " (sent late, the computer was asleep)" if now - when > timedelta(minutes=15) \
            else ""
        await gw.send(people.to_display(f"⏰ Reminder: {item.text}{late}", settings.people))
        store.mark_reminder(_key(item))
        sent += 1
    return sent
