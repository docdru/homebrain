"""Which repeating dates are safe to write out. Some rules mean millions of dates, or never end."""

from datetime import date, datetime
from math import prod

import icalendar

TIME_PARTS = ("BYHOUR", "BYMINUTE", "BYSECOND")
MAX_A_DAY = 24
# Every hour since then is counted, so an hourly series may not have started long ago.
MAX_HOURLY_YEARS = 20


class RepeatRefused(ValueError):
    pass


def _rules(comp: icalendar.Event) -> list[icalendar.vRecur]:
    rules = comp.get("RRULE")
    return rules if isinstance(rules, list) else [rules] if rules else []


def _frequency(rule: icalendar.vRecur) -> str:
    if any(int(n) < 1 for n in rule.get("INTERVAL", [])):
        raise RepeatRefused("repeats without moving on")
    return "".join(str(f).upper() for f in rule.get("FREQ", []))


def check_shared(comp: icalendar.Event) -> None:
    """For a file from anywhere: at most one date a day."""
    for rule in _rules(comp):
        if _frequency(rule) in {"SECONDLY", "MINUTELY", "HOURLY"} or any(
                rule.get(part) for part in TIME_PARTS):
            raise RepeatRefused("repeats too often")


def check_family(comp: icalendar.Event, until: date) -> None:
    """For a family calendar, where something may well repeat every few hours."""
    for rule in _rules(comp):
        frequency = _frequency(rule)
        if frequency in {"SECONDLY", "MINUTELY"} or prod(
                len(rule.get(part) or [0]) for part in TIME_PARTS) > MAX_A_DAY:
            raise RepeatRefused("repeats too often")
        if frequency == "HOURLY":
            start = comp.decoded("DTSTART")
            first = start.date() if isinstance(start, datetime) else start
            if any(name.upper().startswith("BY") for name in rule) or (
                    until.year - first.year > MAX_HOURLY_YEARS):
                raise RepeatRefused("repeats too often")
