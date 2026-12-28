"""Reminders as action items in the brain's own wiki, with a Signal message when they are due.

`remind: Friday 9:00 order the gift` adds `- [ ] order the gift (Alex) due: 2026-12-26 at: 09:00`
to the reminders page. GitQuire lists it with the other action items and the family can edit or
tick it off there. Any open item with a due date on the reminders page gets a message in the group
at its time (or at REMINDER_TIME when it has none).

A todo is different: it can be done any day up to its last one. So an open todo with a due date is
posted a week before and the evening before (TODO_REMIND_DAYS), and at its own time if it has one.
If it is still open after its last day, the brain asks once whether it is done.

The model only reads the date, time and title out of the family member's own message, and code
checks what it returns.
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from homebrain_contracts import InboundMessage
from pydantic import BaseModel, Field

from . import audience, changes, people, shared_todos
from . import todos as todo_mod
from .gateway_client import Gateway
from .llm import Llm, LlmError
from .settings import Settings
from .store import Store
from .understand import which

log = logging.getLogger(__name__)

LIST_KEY = "reminder_list"
MAX_AHEAD = timedelta(days=366)
# A reminder missed while the computer slept is still sent within this window.
CATCH_UP = timedelta(hours=12)
# When a todo is posted before its last day.
EVENING = time(18, 0)
# A todo that was over for longer when the brain first sees that isn't asked about.
MAX_OVERDUE = timedelta(days=7)
OVERDUE_FROM = "overdue_from"
EXAMPLE = '"remind: Friday 9:00 order the gift"'

# "remind me of that": the brain's own answers never become a reminder, so it asks.
_VAGUE = {"that", "this", "it", "das", "dies", "es", "daran", "dran", "darum", "reminder",
          "erinnerung"}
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


async def create(text: str, msg: InboundMessage, gw: Gateway, llm: Llm, settings: Settings,
                 store: Store) -> str:
    now = datetime.now(settings.tz)
    try:
        fields = await extract(text, llm, now)
    except LlmError:
        return f"I could not work out when. Try e.g. {EXAMPLE}."
    try:
        planned = check(fields, now, settings.people)
    except ReminderRejected as exc:
        return f"{exc} Try e.g. {EXAMPLE}."
    if planned.title.casefold().strip(" .!") in _VAGUE:
        return f"What should I remind you of? Please say it in the same message, e.g. {EXAMPLE}."
    await changes.add(settings.reminders_page, to_line(planned, msg.sender),
                      f"Reminder from {msg.sender}", msg, gw, store, now)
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


async def _coming(gw: Gateway, settings: Settings) -> list[todo_mod.Todo]:
    today = datetime.now(settings.tz).date()
    return sorted((i for i in await all_items(gw, settings)
                   if not i.done and i.due and i.due >= today),
                  key=lambda i: due_at(i, settings))[:20]


async def upcoming(gw: Gateway, settings: Settings, store: Store) -> str:
    items = await _coming(gw, settings)
    store.set(LIST_KEY, json.dumps([[i.page, i.line, i.text] for i in items]))
    if not items:
        return "No reminders coming up."
    lines = [f"{n}. {describe(i.due, i.at)}: {i.text}"  # type: ignore[arg-type]
             for n, i in enumerate(items, 1)]
    return "Reminders:\n" + "\n".join(lines) + '\n"cancel reminder 2" removes number 2.'


DONE = re.compile(r"^(?P<how>done|erledigt|drop|streiche?)\s*:?\s+(?P<what>.+?)[.!]*$",
                  re.IGNORECASE)
# "ski camp is done": only when it is said to the brain.
IS_DONE = re.compile(r"^(?P<what>.+?)\s+(?:(?:is|are|ist|sind)\s+)?(?:done|erledigt)[.!]*$",
                     re.IGNORECASE)
_FILL = set("the a an and is are it that this der die das den und ist sind mit with".split())
MAX_TICKED = 12


def _crossed(page: str, before: str, items: list[todo_mod.Todo], drop: bool) -> changes.Page:
    """The page with these items ticked off or cancelled."""
    lines = {i.line for i in items}
    return changes.Page(page=page, before=before, after="\n".join(
        ln.replace("[ ]", "[x]", 1) + (" → cancelled" if drop else "") if ln in lines else ln
        for ln in before.split("\n")))


async def tick(text: str, addressed: bool, msg: InboundMessage, gw: Gateway, settings: Settings,
               store: Store, now: datetime) -> str | None:
    """ "done ski camp" ticks off the open todo with this name, "drop ski camp" cancels it. More
    than one is shown first. None if there is none, because then it is about something else."""
    m = DONE.match(text) or (
        IS_DONE.match(text) if addressed and not audience.is_question(text) else None)
    if not m:
        return None
    drop = m.groupdict().get("how", "").lower() in {"drop", "streich", "streiche"}
    words = [w for w in re.findall(r"\w+", m["what"].casefold()) if w not in _FILL]
    if not any(not w.isdigit() for w in words):
        return None
    texts = {page: await gw.wiki_page(page) or "" for page in settings.reminder_sources}
    items = [i for page, text_ in texts.items() for i in todo_mod.parse(page, text_) if not i.done]

    def fitting(end: str) -> list[todo_mod.Todo]:
        return [i for i in items
                if all(re.search(rf"\b{w}{end}", i.text.casefold()) for w in words)]

    # "ski" is the ski camp before it is the skiing trip or the Skilager.
    found = fitting(r"\b") or fitting("")
    pages: list[changes.Page] = []
    for page, before in texts.items():
        if not (fits := [i for i in found if i.page == page]):
            continue
        pages.append(_crossed(page, before, fits, drop))
    if not found:
        return None
    if len(found) > MAX_TICKED:
        return f"That fits {len(found)} open items. Please name the one you mean more exactly."
    shown = [f"• {i.text}" for i in found]
    said = "Cancelled" if drop else "Ticked off"
    change = changes.Change(
        t=now.timestamp(), pages=pages, message=f"{said}: {found[0].text}"[:100],
        done="\n".join([f"{said}:", *shown, '"undo" takes it back.']))
    if len(found) == 1:
        return await changes.carry_out(change, msg, gw, store, now)
    changes.ask(store, msg, change)
    return "\n".join([f"That fits {len(found)}:", *shown,
                      f'{"Cancel" if drop else "Tick off"} all of them? Answer "yes" or "no", or '
                      "name one more exactly."])


async def cancelling_said(words: str, gw: Gateway, llm: Llm, settings: Settings, store: Store,
                          now: datetime) -> tuple[str, changes.Change | None]:
    """Cancelling reminders in free wording: what to say, and the change to ask about."""
    items = await _coming(gw, settings)
    if not items:
        return "No reminders coming up.", None
    names = [f"{describe(i.due, i.at)}: {i.text}" for i in items]  # type: ignore[arg-type]
    numbers = list(dict.fromkeys(await which(words, names, llm)))
    if not numbers:
        return ("I'm not sure which one you mean. " + await upcoming(gw, settings, store)), None
    found = [items[n - 1] for n in numbers]
    if theirs := next((i for i in found if shared_todos.is_shared(i.page)), None):
        return _only_read(theirs.text, theirs.page), None
    pages: list[changes.Page] = []
    for page in dict.fromkeys(i.page for i in found):
        before = await gw.wiki_page(page) or ""
        pages.append(_crossed(page, before, [i for i in found if i.page == page], drop=True))
    shown = [f"• {names[n - 1]}" for n in numbers]
    return "\n".join(["I would cancel:", *shown, changes.SHALL_I]), changes.Change(
        t=now.timestamp(), pages=pages, message=f"Cancel reminder: {found[0].text}"[:100],
        done="\n".join(["Cancelled:", *shown, '"undo" takes it back.']))


def _only_read(title: str, page: str) -> str:
    return (f'"{title}" is in {page.removesuffix(".md")}, which I can only read; tick it off '
            "there.")


async def cancel(number: int, msg: InboundMessage, gw: Gateway, store: Store, now: datetime
                 ) -> str:
    listed = json.loads(store.get(LIST_KEY, "[]") or "[]")
    if not 1 <= number <= len(listed):
        return 'Send "reminders" first, then cancel one by its number.'
    page, line, title = listed[number - 1]
    if shared_todos.is_shared(page):
        return _only_read(title, page)
    content = await gw.wiki_page(page) or ""
    lines = content.split("\n")
    if line not in lines:
        return f'"{title}" has changed or is gone; edit it in the wiki.'
    lines[lines.index(line)] = line.replace("[ ]", "[x]", 1) + " → cancelled"
    after = "\n".join(lines)
    await gw.wiki_write(page, after, f"Cancel reminder: {title}", replaces=content)
    changes.record(store, msg, [changes.Page(page=page, before=content, after=after)], now)
    del listed[number - 1]
    store.set(LIST_KEY, json.dumps(listed))
    return f"Cancelled: {title}."


def is_todo(item: todo_mod.Todo, settings: Settings) -> bool:
    """Something to do by a day, and not a "remind: …" for a moment."""
    return item.page != settings.reminders_page


def _key(item: todo_mod.Todo, what: str = "") -> str:
    raw = f"{item.page}|{item.text}|{item.due}|{item.at}" + (f"|{what}" if what else "")
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


async def send_due(gw: Gateway, settings: Settings, store: Store, now: datetime) -> int:
    """Post every open item that is due now (or was, within the catch-up window), and the todos
    whose last day is near or over. Returns how many items."""
    items = [i for i in await all_items(gw, settings) if not i.done and i.due]
    sent = await _send_at_time(items, gw, settings, store, now)
    todos = [i for i in items if is_todo(i, settings)]
    return (sent + await _send_early(todos, gw, settings, store, now)
            + await _ask_overdue(todos, gw, settings, store, now))


async def _send_early(todos: list[todo_mod.Todo], gw: Gateway, settings: Settings, store: Store,
                      now: datetime) -> int:
    """One message for all todos whose last day is a week away, or tomorrow."""
    found: dict[date, list[tuple[str, todo_mod.Todo]]] = {}
    for item in todos:
        assert item.due
        for days in settings.todo_remind_days:
            when = datetime.combine(item.due - timedelta(days=days), EVENING, now.tzinfo)
            key = _key(item, f"{days} days before")
            if now - CATCH_UP <= when <= now and not store.reminder_sent(key):
                found.setdefault(item.due, []).append((key, item))
    for due, rows in sorted(found.items()):
        left = (due - now.date()).days
        when = {0: "today", 1: "tomorrow", 7: "in a week"}.get(left, f"in {left} days")
        text = "\n".join([f"⏰ Last day {when}, {todo_mod.fmt(due)}:",
                          *(f"• {i.text}{shared_todos.where(i)}" for _, i in rows)])
        if any(not shared_todos.is_shared(i.page) for _, i in rows):
            text += '\nWrite "done" and the name once it is done.'
        await gw.send(people.to_display(text, settings.people))
        for key, _ in rows:
            store.mark_reminder(key)
    return sum(map(len, found.values()))


async def _ask_overdue(todos: list[todo_mod.Todo], gw: Gateway, settings: Settings, store: Store,
                       now: datetime) -> int:
    """Ask once about todos that are still open after their last day. Not about old ones from
    before the brain did this, or ones in the family's wikis, which it can't tick off."""
    today = now.date()
    if not (since := store.get(OVERDUE_FROM)):
        since = today.isoformat()
        store.set(OVERDUE_FROM, since)
    start = max(date.fromisoformat(since), today - MAX_OVERDUE)
    ask_at = datetime.combine(today, settings.reminder_time, now.tzinfo)
    if not ask_at <= now <= ask_at + CATCH_UP:
        return 0
    rows = [(key, i) for i in todos if i.due and start <= i.due < today
            and not shared_todos.is_shared(i.page)
            and not store.reminder_sent(key := _key(i, "overdue"))]
    if rows:
        lines = [f"• {i.text}, until {todo_mod.fmt(i.due)}" for _, i in rows]  # type: ignore
        await gw.send(people.to_display("\n".join([
            "Still open, but the last day is over:", *lines,
            'Is it done? Write "done" and the name, or "drop" and the name if it is no longer '
            "needed. I won't ask again."]), settings.people))
        for key, _ in rows:
            store.mark_reminder(key)
    return len(rows)


async def _send_at_time(items: list[todo_mod.Todo], gw: Gateway, settings: Settings, store: Store,
                        now: datetime) -> int:
    sent = 0
    for item in items:
        if is_todo(item, settings) and not item.at:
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
