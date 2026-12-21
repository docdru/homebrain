"""Reminders in the brain's own calendar, which the family subscribes to on their phones.

Code decides that a reminder is created (the family wrote "remind: …"); the model only reads
the date, time and title out of that one message, and code checks what it returns.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from homebrain_contracts import Event, OwnEventCreate
from pydantic import BaseModel, Field

from .gateway_client import Gateway
from .llm import Llm, LlmError
from .settings import Settings
from .store import Store

LIST_KEY = "reminder_list"
MAX_AHEAD = timedelta(days=366)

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


def check(fields: ReminderFields, now: datetime) -> Planned:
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
    return Planned(title=" ".join(fields.title.split()), day=day, at=at)


def to_event(p: Planned, settings: Settings, requested_by: str) -> OwnEventCreate:
    note = f"Asked for by {requested_by} in the family chat."
    if p.at:
        start = datetime.combine(p.day, p.at, settings.tz)
        return OwnEventCreate(title=p.title, start=start, end=start + timedelta(minutes=30),
                              description=note, alarm_minutes_before=0)
    alert = settings.all_day_alert
    return OwnEventCreate(title=p.title, start=p.day, description=note,
                          alarm_minutes_before=-(alert.hour * 60 + alert.minute))


def describe(p: Planned) -> str:
    when = p.day.strftime("%a %d %b")
    return f"{when} {p.at.strftime('%H:%M')}" if p.at else f"{when} (all day)"


async def create(text: str, sender: str, gw: Gateway, llm: Llm, settings: Settings) -> str:
    now = datetime.now(settings.tz)
    try:
        fields = await llm.structured(
            EXTRACT_SYSTEM.format(today=now.strftime("%A %Y-%m-%d"), tz=settings.tz.key),
            text, ReminderFields, max_tokens=200)
    except LlmError:
        return "I could not work out when. Try e.g. \"remind: Friday 9:00 order the gift\"."
    try:
        planned = check(fields, now)
    except ReminderRejected as exc:
        return f"{exc} Try e.g. \"remind: Friday 9:00 order the gift\"."
    await gw.own_event_create(to_event(planned, settings, sender))
    return (f"Reminder set: {describe(planned)}, {planned.title}. "
            "It is in the Home Brain calendar. \"reminders\" lists them.")


def _when(e: Event, settings: Settings) -> str:
    if isinstance(e.start, datetime):
        return e.start.astimezone(settings.tz).strftime("%a %d %b %H:%M")
    return e.start.strftime("%a %d %b")


async def upcoming(gw: Gateway, settings: Settings, store: Store) -> str:
    assert settings.own_calendar
    now = datetime.now(settings.tz)
    events = await gw.events(now - timedelta(hours=1), now + timedelta(days=60),
                             calendars=[settings.own_calendar])
    store.set(LIST_KEY, json.dumps([[e.uid, e.title] for e in events[:20]]))
    if not events:
        return "No reminders in the next 60 days."
    lines = [f"{i}. {_when(e, settings)}: {e.title}" for i, e in enumerate(events[:20], 1)]
    return ("Reminders:\n" + "\n".join(lines)
            + "\n\"cancel reminder 2\" removes number 2.")


async def cancel(number: int, gw: Gateway, store: Store) -> str:
    listed = json.loads(store.get(LIST_KEY, "[]") or "[]")
    if not 1 <= number <= len(listed):
        return "Send \"reminders\" first, then cancel one by its number."
    uid, title = listed[number - 1]
    if not await gw.own_event_delete(uid):
        return f"\"{title}\" was already gone."
    del listed[number - 1]
    store.set(LIST_KEY, json.dumps(listed))
    return f"Cancelled: {title}."
