"""Birthdays from the contacts: when the next one is, who turns what, and the messages.

Code does the dates and ages; the model only words them. The gateway decides which contacts an
audience may see: without a recipient only the family's, with one also that person's own.
"""

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from homebrain_contracts import Birthday

from .gateway_client import Gateway
from .reminders import CATCH_UP
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)

LISTED = 10
MAX_IN_PROMPT = 100
# After a failure, wait before asking again: repeated failed logins can get the gateway banned.
RETRY_AFTER = timedelta(minutes=15)

ASKS_ABOUT_BIRTHDAYS = re.compile(
    r"birthday|\bborn\b|\bold\b|\bage\b|\bturn(s|ing)?\b|geburtstag|geboren|\balt\b|\bälter\b",
    re.IGNORECASE)


@dataclass(frozen=True)
class Next:
    birthday: Birthday
    on: date

    @property
    def turns(self) -> int | None:
        """The age reached on that day, if the birth year is known."""
        year = self.birthday.year
        return self.on.year - year if year and year < self.on.year else None

    @property
    def text(self) -> str:
        return self.birthday.name + (f" turns {self.turns}" if self.turns else "'s birthday")


def _in_year(b: Birthday, year: int) -> date:
    try:
        return date(year, b.month, b.day)
    except ValueError:  # 29 February in an ordinary year
        return date(year, 2, 28)


def upcoming(birthdays: list[Birthday], today: date) -> list[Next]:
    """Everyone's next birthday, soonest first."""
    out = []
    for b in birthdays:
        on = _in_year(b, today.year)
        out.append(Next(b, on if on >= today else _in_year(b, today.year + 1)))
    return sorted(out, key=lambda n: (n.on, n.birthday.name))


def when(on: date, today: date) -> str:
    days = (on - today).days
    if days < 2:
        return "Today" if days == 0 else "Tomorrow"
    return on.strftime("%A %d %B")


def within(birthdays: list[Birthday], today: date, days: int) -> list[str]:
    return [f"{when(n.on, today)}: {n.text}" for n in upcoming(birthdays, today)
            if (n.on - today).days < days]


def _named_in(b: Birthday, words: set[str]) -> bool:
    parts = {p for p in re.findall(r"\w+", b.name.casefold()) if len(p) > 2}
    return any(p in words or p + "s" in words for p in parts)  # "Annas Geburtstag"


def for_question(birthdays: list[Birthday], asked: str, today: date) -> list[str]:
    """The people a question names and, if it is about birthdays, everyone else too."""
    words = set(re.findall(r"\w+", asked.casefold()))
    ahead = upcoming(birthdays, today)
    chosen = [n for n in ahead if _named_in(n.birthday, words)]
    if ASKS_ABOUT_BIRTHDAYS.search(asked):
        chosen += [n for n in ahead if n not in chosen]
    lines = []
    for n in chosen[:MAX_IN_PROMPT]:
        b = n.birthday
        line = f"{b.name}: {date(2000, b.month, b.day).strftime('%d %B')}"
        if b.year:
            line += f" {b.year}"
        line += f", next on {n.on.strftime('%A %d %B %Y')}"
        if n.turns:
            line += (f", turns {n.turns} today" if n.on == today
                     else f", is {n.turns - 1} now and turns {n.turns} then")
        lines.append(line)
    if len(chosen) > MAX_IN_PROMPT:
        lines.append(f"… and {len(chosen) - MAX_IN_PROMPT} more (say so; this is not all)")
    return lines


async def listing(gw: Gateway, today: date, to: str | None) -> str:
    """The reply to `birthdays`."""
    found = await gw.birthdays(to)
    if found is None:
        return "I have no contacts to read birthdays from yet."
    lines = [f"• {when(n.on, today)}: {n.text}"
             for n in upcoming(found.birthdays, today)[:LISTED]]
    reply = "Next birthdays:\n" + "\n".join(lines) if lines else "No birthdays in the contacts."
    if found.unreadable:
        reply += (f"\n({found.unreadable} more in the contacts have a birthday I can't read, "
                  "or no name.)")
    return reply


def message(birthdays: list[Birthday], today: date, days_ahead: list[int]) -> str | None:
    lines = []
    for n in upcoming(birthdays, today):
        days = (n.on - today).days
        if days not in days_ahead:
            continue
        label = when(n.on, today)
        if days > 1:
            label = f"In {days} days ({n.on.strftime('%a %d %b')})"
        lines.append(f"🎂 {label}: {n.text}")
    return "\n".join(lines) or None


class Reminders:
    """Once a day at REMINDER_TIME: one message to the family group, and one private message
    to each person whose own contacts have a birthday."""

    def __init__(self, gw: Gateway, settings: Settings, store: Store) -> None:
        self.gw = gw
        self.settings = settings
        self.store = store
        self._retry_at: datetime | None = None

    async def tick(self, now: datetime) -> None:
        due = datetime.combine(now.date(), self.settings.reminder_time, now.tzinfo)
        if (not self.settings.birthday_remind_days or not due <= now <= due + CATCH_UP
                or self.store.get("birthdays_done") == now.date().isoformat()
                or (self._retry_at and now < self._retry_at)):
            return
        # Set first, so anything unfinished below waits before the next try.
        self._retry_at = now + RETRY_AFTER
        caps = await self.gw.capabilities()
        if not caps.contacts:
            return  # look again later: they may be added today
        failed = False
        for to in [None, *caps.birthday_recipients]:
            try:
                await self._remind(to, now.date())
            except Exception as exc:  # noqa: BLE001 - the others still get theirs
                log.warning("birthday reminders: %s", exc)
                failed = True
        if not failed:
            self.store.set("birthdays_done", now.date().isoformat())
            self._retry_at = None

    async def _remind(self, to: str | None, today: date) -> None:
        key = f"birthdays_sent:{to or 'family'}"
        if self.store.get(key) == today.isoformat():
            return
        found = await self.gw.birthdays(to)
        # The family message covers the shared contacts; a private one adds only the rest.
        mine = [b for b in found.birthdays if b.private == (to is not None)] if found else []
        text = message(mine, today, self.settings.birthday_remind_days)
        if text:
            await self.gw.send(text + ("\n(from your own contacts)" if to else ""), to=to)
        self.store.set(key, today.isoformat())
