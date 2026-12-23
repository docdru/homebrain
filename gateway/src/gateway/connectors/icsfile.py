"""Dates out of a calendar file (.ics) that a family member shared in Signal.

The file may come from anywhere, so it is only ever parsed here: size, number of entries and
repeat rules are limited, and what leaves is a flat list of dates with their titles.
"""

from datetime import UTC, date, datetime, time, timedelta

import icalendar
import recurring_ical_events
from homebrain_contracts import SharedDate, SharedDates

MAX_BYTES = 512 * 1024
MAX_ENTRIES = 2000
MAX_SERIES = 100
MAX_DATES = 500
MAX_ALARMS = 3
# Repeating dates are written out this far ahead: a yearly file shared months early still fits.
AHEAD = timedelta(days=550)
# Rules that could expand to millions of dates.
TOO_FREQUENT = {"SECONDLY", "MINUTELY", "HOURLY"}
TOO_FINE = ("BYSECOND", "BYMINUTE", "BYHOUR")

DATE_FIELDS = {"DTSTART", "DTEND", "DURATION", "RRULE", "RDATE", "EXDATE", "RECURRENCE-ID"}


class NotACalendar(Exception):
    """The message is safe to pass on: it never quotes the file."""


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _day(when: date | datetime) -> date:
    return when.date() if isinstance(when, datetime) else when


def _text(value: object, limit: int = 200) -> str:
    return " ".join(str(value).split())[:limit] if value is not None else ""


def _check_rules(comp: icalendar.Event) -> None:
    rules = comp.get("RRULE")
    for rule in rules if isinstance(rules, list) else [rules] if rules else []:
        freq = {str(f).upper() for f in rule.get("FREQ", [])}
        if freq & TOO_FREQUENT or any(rule.get(key) for key in TOO_FINE):
            raise ValueError("repeats too often")


def _alarms(comp: icalendar.Event, start: date | datetime, end: date | datetime | None,
            repeats: bool) -> list[datetime]:
    """When the file itself asks for a reminder, as clock times like the date's own."""
    def moment(when: date | datetime) -> datetime:
        return when if isinstance(when, datetime) else datetime.combine(when, time(0, 0))

    out: set[datetime] = set()
    for alarm in comp.walk("VALARM"):
        if str(alarm.get("ACTION", "")).upper() not in {"DISPLAY", "AUDIO"}:
            continue
        try:
            trigger = alarm.decoded("TRIGGER")
        except (KeyError, ValueError):
            continue
        if isinstance(trigger, timedelta):
            related = str(alarm["TRIGGER"].params.get("RELATED", "START")).upper()
            out.add(moment(end if related == "END" and end else start) + trigger)
        elif isinstance(trigger, datetime) and not repeats:
            out.add(trigger)
    # Clock times and UTC times don't compare; the order only has to be stable.
    return sorted(out, key=lambda d: d.isoformat())[:MAX_ALARMS]


def _shared_date(comp: icalendar.Event, repeats: bool) -> SharedDate:
    start = comp.decoded("DTSTART")
    end = comp.decoded("DTEND") if comp.get("DTEND") else None
    return SharedDate(title=_text(comp.get("SUMMARY")) or "(no title)", start=start, end=end,
                      location=_text(comp.get("LOCATION")) or None,
                      reminders=_alarms(comp, start, end, repeats))


def _expand(entries: list[icalendar.Event], start: date, end: date
            ) -> tuple[list[SharedDate], bool]:
    """One event with its repeats and moved dates, and whether it goes on after `end`."""
    for comp in entries:
        if any(str(name).upper() in DATE_FIELDS for name, _ in comp.errors):
            raise ValueError("unreadable field")
        _check_rules(comp)
    one = icalendar.Calendar()
    for comp in entries:
        one.add_component(comp)
    repeats = any(comp.get("RRULE") or comp.get("RDATE") for comp in entries)
    query = recurring_ical_events.of(one)

    def between(a: date, b: date) -> list[icalendar.Event]:
        return [c for c in query.between(a, b)
                if str(c.get("STATUS", "")).upper() != "CANCELLED"]

    dates = [_shared_date(c, repeats) for c in between(start, end)]
    later = between(end, end + timedelta(days=400)) if repeats else [
        c for c in entries if _day(c.decoded("DTSTART")) >= end]
    # Something running across the end is in both; only a new start counts as later.
    return dates, any(_day(c.decoded("DTSTART")) >= end for c in later)


def parse(data: bytes, today: date) -> SharedDates:
    """The file's dates from yesterday on (the family's day may differ from the gateway's)."""
    if len(data) > MAX_BYTES:
        raise NotACalendar("the file is too large")
    try:
        calendars = icalendar.Calendar.from_ical(_decode(data), multiple=True)
    except Exception as exc:  # noqa: BLE001 - whatever a broken file does to the parser
        raise NotACalendar("it is not a readable calendar file") from exc
    calendars = [c for c in calendars if c.name == "VCALENDAR"]
    if not calendars:
        raise NotACalendar("it is not a readable calendar file")
    events = [e for cal in calendars for e in cal.walk("VEVENT")]
    if len(events) > MAX_ENTRIES or sum(bool(e.get("RRULE")) for e in events) > MAX_SERIES:
        raise NotACalendar("it has too many entries")

    groups: dict[str, list[icalendar.Event]] = {}
    for i, comp in enumerate(events):
        groups.setdefault(str(comp.get("UID") or f"no-uid-{i}"), []).append(comp)
    start, end = today - timedelta(days=1), today + AHEAD
    dates: list[SharedDate] = []
    starts: list[date] = []
    unreadable, cut = 0, False
    for entries in groups.values():
        try:
            found, goes_on = _expand(entries, start, end)
            starts.extend(_day(c.decoded("DTSTART")) for c in entries)
        except Exception:  # noqa: BLE001 - one odd entry must not lose the others
            unreadable += len(entries)
            continue
        dates.extend(found)
        cut = cut or goes_on
    dates.sort(key=lambda d: (_day(d.start), _clock(d.start), d.title))
    until = end - timedelta(days=1)
    if len(dates) > MAX_DATES:
        dates, cut = dates[:MAX_DATES], True
        until = _day(dates[-1].start)
    name = next((n for c in calendars if (n := _text(c.get("X-WR-CALNAME") or c.get("NAME"),
                                                    80))), None)
    return SharedDates(name=name, dates=dates, first=min(starts, default=None),
                       until=until if cut else None, unreadable=unreadable)


def _clock(when: date | datetime) -> datetime:
    if not isinstance(when, datetime):
        return datetime.combine(when, time(0, 0), UTC)
    return when.astimezone(UTC) if when.tzinfo else when.replace(tzinfo=UTC)
