"""Dates from calendar files (.ics) the family shares in Signal, kept in the brain's own wiki.

The gateway reads the file. The brain shows what is in it and writes nothing until the person who
shared it says so. Each set of dates is one page under Notes/Dates/ with one line per date, which
the family can edit:

    - 2027-01-07: Paper (remind: 2027-01-06 19:00)
    - 2027-03-02 14:30-15:30: Dentist (Main Street 1)
    - 2027-02-08 to 2027-02-19: School holidays

They are not action items, so passed ones don't pile up as open todos. The brief lists the ones
for today and tomorrow, questions get the coming ones, and a date is posted in the group only
when its line has a "remind:" (taken from the reminders in the file). Code does all of it; the
model never sees the file.

A sign in front of the title says what kind of date a line is, so one page can hold all of them:

    - 2027-03-08: School-free day             important: in the brief
    - 2027-06-12: 💡 Summer fair              optional: only in answers
    - 2027-01-10: ⏳ Registration: ski camp   an open deadline: two short mentions in the brief
    - 2027-01-10: ☑ Registration: ski camp    a deadline the family wants: now on the todo list

Many dates from one document or web page (papers.py) get a page of their own. A few go to one of
three shared pages: Important, Optional or Deadlines. Optional has "brief: no" at its top, which
works on any page here: its dates stay out of the brief and only come up in answers.

A list someone pastes, or a document, can also become a set of its own (datelists.py). There the
model copies the dates out of the text; from then on it is the same as a set from a file.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from pathlib import PurePosixPath

from homebrain_contracts import InboundMessage, SharedDate, SharedDates
from pydantic import BaseModel

from . import changes, people
from . import todos as todo_mod
from .gateway_client import FileUnreadable, Gateway
from .llm import Llm
from .reminders import CATCH_UP
from .settings import Settings
from .store import Store
from .understand import entry_change, which

log = logging.getLogger(__name__)

IMPORTANT = "Important"
OPTIONAL = "Optional"
DEADLINES = "Deadlines"
# They collect dates from many documents.
SHARED_PAGES = (IMPORTANT, OPTIONAL, DEADLINES)
# What a line is, in front of its title. No sign: important.
IDEA, OPEN, TAKEN = "💡", "⏳", "☑"
SIGN = re.compile(r"^\s*(?P<sign>[💡⏳☑✅📅])\ufe0f?\s*")
# How many days before an open deadline the brief mentions it.
MENTION_DAYS = (14, 3)
# In a set's "merged:" line, for single dates from papers.py.
DOCUMENTS = "letters and web pages"
OFFER_PREFIX = "dates-offer:"
OFFER_HOURS = 24
MAX_SETS = 50
# With the ones whose dates were removed or merged into another set.
MAX_PAGES = 200
# "save with reminders" posts a date in the group at this time the day before.
REMIND_AT = time(18, 0)
MAX_TITLES_SHOWN = 12
MAX_LISTED = 20
MAX_ALIKE = 5
MAX_POSTED_AT_ONCE = 20
NOT_READABLE = "I can only read calendar files (.ics), PDFs and photos, not other files."

_D = r"\d{4}-\d{2}-\d{2}"
_T = r"\d{1,2}:\d{2}"
LINE = re.compile(rf"^\s*[-*]\s+(?P<day>{_D})(?:\s+to\s+(?P<last>{_D}))?"
                  rf"(?:\s+(?P<at>{_T})(?:\s*[-–]\s*(?P<until>{_T}))?)?:?\s+(?P<title>\S.*?)\s*$")
REMIND = re.compile(rf"\s*\(remind:\s*(?P<when>{_D} {_T}(?:\s*,\s*{_D} {_T})*)\)\s*$",
                    re.IGNORECASE)
SOURCE = re.compile(r'^source:\s*(?P<value>".*")\s*$', re.MULTILINE)
MERGED = re.compile(r"^merged:\s*(?P<value>\[.*\])\s*$", re.MULTILINE)
HEAD = re.compile(r"\A---\n.*?\n---$", re.DOTALL | re.MULTILINE)
QUIET = re.compile(r"^brief:\s*[\"']?(?:no|off|false|nein)\b", re.MULTILINE | re.IGNORECASE)
# "waste (1).ics" is a second download of waste.ics.
COPY = re.compile(r"\s*\(\d+\)$")

SAVE = re.compile(r"^(?:save dates|dates save|termine speichern|speichere (?:die )?termine)"
                  r"(?:\s+(?:as well|too|also|auch))?"
                  r"(?:\s+(?:as|als)\s+(?P<name>(?!well\b).+?))?(?:,?\s+(?:please|bitte))?[.!]*$",
                  re.IGNORECASE)
ADD = re.compile(r"^(?:add (?:the |these )?dates (?:in)?to\s+(?P<name>.+?)"
                 r"|(?:füge )?(?:die )?termine zu\s+(?P<zu>.+?)\s+(?:hinzufügen|hinzu))"
                 r"(?:,?\s+(?:please|bitte))?[.!]*$", re.IGNORECASE)
MERGE = re.compile(r"^(?:merge (?:the )?dates|termine zusammenführen:?)\s+(?P<sets>.+?)"
                   r"(?:,?\s+(?:please|bitte))?[.!?]*$", re.IGNORECASE)
DISCARD = re.compile(r"^(?:discard dates|termine verwerfen|verwirf (?:die )?termine)$",
                     re.IGNORECASE)
FORGET = re.compile(r"^(?:(?:forget|delete|remove) dates|lösche (?:die )?termine|"
                    r"vergiss (?:die )?termine)\s+(?P<name>.+)$", re.IGNORECASE)
YES = {"yes", "yes please", "save", "ok", "okay", "ja", "ja bitte", "speichern"}
NO = {"no", "no thanks", "discard", "nein", "nein danke", "verwerfen"}


@dataclass(frozen=True)
class Saved:
    """One line of a page: a date in the family's time zone."""

    day: date
    title: str
    last: date
    at: time | None = None
    until: time | None = None
    reminders: tuple[datetime, ...] = ()
    group: str = ""
    # IDEA, OPEN, TAKEN, or empty for an important one.
    sign: str = ""
    # On a page that stays out of the brief.
    quiet: bool = False

    @property
    def line(self) -> str:
        when = self.day.isoformat()
        if self.last > self.day:
            when += f" to {self.last.isoformat()}"
        if self.at:
            when += f" {self.at:%H:%M}" + (f"-{self.until:%H:%M}" if self.until else "")
        remind = ", ".join(f"{r:%Y-%m-%d %H:%M}" for r in self.reminders)
        sign = f"{self.sign} " if self.sign else ""
        return f"- {when}: {sign}{self.title}" + (f" (remind: {remind})" if remind else "")

    @property
    def text(self) -> str:
        clock = "all day"
        if self.at:
            clock = f"{self.at:%H:%M}" + (f"–{self.until:%H:%M}" if self.until else "")
        return f"{clock} {self.title} [{self.group}]"


@dataclass
class DateSet:
    """One page of dates. A removed set keeps its page, without dates."""

    page: str
    text: str
    dates: list[Saved] = field(default_factory=list)

    @property
    def name(self) -> str:
        return PurePosixPath(self.page).stem

    @property
    def quiet(self) -> bool:
        """Only for answers, not for the brief."""
        head = HEAD.match(self.text)
        return bool(head and QUIET.search(head[0]))

    @property
    def source(self) -> str | None:
        """What the file called itself, so an updated file finds its page again."""
        m = SOURCE.search(self.text)
        try:
            return json.loads(m["value"]) if m else None
        except ValueError:
            return None

    @property
    def merged(self) -> list[str]:
        """What else was added to it. Such a set is only ever added to, because no single file
        knows everything in it."""
        m = MERGED.search(self.text)
        try:
            return [str(s) for s in json.loads(m["value"])] if m else []
        except ValueError:
            return []

    @property
    def where(self) -> str:
        return self.page.removesuffix(".md")


class Offer(BaseModel):
    """Dates shown to someone who has not said yes or no yet."""

    t: float
    file: str
    name: str
    source: str
    lines: list[str]
    # What the dates are from, if not a calendar file.
    origin: str = ""


# --- lines and pages ----------------------------------------------------------------------


def clean(text: str, limit: int = 120) -> str:
    """Text from a file made safe for one wiki line: no links, markup, mentions or 'remind:'."""
    flat = re.sub(r"[\[\]<>`|]", " ", todo_mod.one_line(text, max(200, limit)))
    flat = re.sub(r"\(\s*remind:", "(", flat, flags=re.IGNORECASE)
    while m := SIGN.match(flat):  # only the brain and the family say what kind a date is
        flat = flat[m.end():]
    return todo_mod.one_line(people.to_wiki(flat, {}), limit)


def from_shared(d: SharedDate, settings: Settings) -> Saved:
    def local(when: datetime) -> datetime:
        return when.astimezone(settings.tz) if when.tzinfo else when.replace(tzinfo=settings.tz)

    title = clean(d.title) or "(no title)"
    if d.location and (place := clean(d.location)):
        title += f" ({place})"
    reminders = tuple(local(r).replace(tzinfo=None, second=0) for r in d.reminders)
    if not isinstance(d.start, datetime):
        last = d.start
        if d.end and not isinstance(d.end, datetime):
            last = max(d.start, d.end - timedelta(days=1))
        return Saved(d.start, title, last, reminders=reminders)
    start = local(d.start)
    end = local(d.end) if isinstance(d.end, datetime) else start
    if end.date() == start.date():
        until = end.time().replace(second=0) if end > start else None
        return Saved(start.date(), title, start.date(), start.time().replace(second=0), until,
                     reminders)
    # Ending at midnight is still the day before.
    last = max(start.date(), (end - timedelta(seconds=1)).date())
    return Saved(start.date(), title, last, start.time().replace(second=0), None, reminders)


def parse_line(line: str, group: str) -> Saved | None:
    m = LINE.match(line)
    if not m:
        return None
    title, sign, reminders = m["title"], "", ()
    if (s := SIGN.match(title)) and title[s.end():]:
        title = title[s.end():]
        sign = {"📅": "", "✅": TAKEN}.get(s["sign"], s["sign"])
    try:
        if r := REMIND.search(title):
            title = title[:r.start()]
            reminders = tuple(datetime.strptime(w.strip(), "%Y-%m-%d %H:%M")
                              for w in r["when"].split(","))
        day = date.fromisoformat(m["day"])
        return Saved(day, title, date.fromisoformat(m["last"]) if m["last"] else day,
                     time.fromisoformat(m["at"].zfill(5)) if m["at"] else None,
                     time.fromisoformat(m["until"].zfill(5)) if m["until"] else None,
                     reminders, group, sign)
    except ValueError:  # 2027-02-30, typed by hand
        return None


def parse_page(page: str, text: str) -> DateSet:
    out = DateSet(page, text)
    quiet = out.quiet
    out.dates = [replace(d, quiet=quiet) for ln in text.splitlines()
                 if (d := parse_line(ln, out.name))]
    return out


async def load(gw: Gateway, settings: Settings) -> list[DateSet]:
    pages = await gw.wiki_list(settings.dates_prefix)
    out: list[DateSet] = []
    for page in pages[:MAX_PAGES]:
        if sum(bool(s.dates) for s in out) >= MAX_SETS:
            break
        if text := await gw.wiki_page(page):
            out.append(parse_page(page, text))
    return out


def all_dates(sets: list[DateSet]) -> list[Saved]:
    """Every date once, also when two sets have it; then the one for the brief counts, and a
    deadline that is on the todo list anywhere is not open."""
    def rank(d: Saved) -> int:
        if d.sign == TAKEN:
            return 1
        return 3 if d.quiet or d.sign == IDEA else 2 if d.sign == OPEN else 0

    seen: dict[tuple[date, date, time | None, time | None, str], Saved] = {}
    for d in sorted((d for s in sets for d in s.dates), key=rank):
        seen.setdefault(exactly(d), d)
    return sorted(seen.values(), key=lambda d: (d.day, d.at or time(0, 0), d.title))


def for_brief(sets: list[DateSet]) -> list[Saved]:
    """The important ones, which the brief shows on their day."""
    return [d for d in all_dates(sets) if not d.sign and not d.quiet]


def closing(sets: list[DateSet], today: date) -> list[str]:
    """Open deadlines to mention today, one line for each day they fall on."""
    out = []
    taken = {exactly(d) for s in sets for d in s.dates if d.sign == TAKEN}
    # Also if another page has the same date as important: that one is shown on its day.
    still_open = all_dates([replace(s, dates=[
        d for d in s.dates if d.sign == OPEN and not d.quiet and exactly(d) not in taken])
        for s in sets])
    for days in sorted(MENTION_DAYS):
        day = today + timedelta(days=days)
        titles = [d.title for d in still_open if d.day == day]
        if titles:
            out.append(f"closes in {days} days, {fmt(day)}: {'; '.join(titles)}")
    return out


def on_day(dates: list[Saved], day: date) -> list[str]:
    return [d.text for d in dates if d.day <= day <= d.last]


def offered(item: Offer) -> list[Saved]:
    return [d for ln in item.lines if (d := parse_line(ln, ""))]


def _merge(existing: DateSet | None, offer: Offer, today: date) -> tuple[list[str], int, int, int]:
    """The page's new date lines, and how many are new, replaced and kept from before.

    The file decides about the days it covers from today on. Everything else on the page stays,
    so next year's file under the same name doesn't drop the rest of this year."""
    signs = {exactly(d): d.sign for d in (existing.dates if existing else [])}
    # The file knows nothing about the signs the family put there.
    new = [replace(d, sign=d.sign or signs.get(exactly(d), "")) for d in offered(offer)]
    first, last = min(d.day for d in new), max(d.day for d in new)
    old = existing.dates if existing else []
    kept = {d.line for d in old if d.last < today or not first <= d.day <= last}
    lines = {d.line for d in new}
    before = {d.line for d in old}
    return (sorted(kept | lines), len(lines - before), len(before - kept - lines),
            len(kept - lines))


def _page_text(existing: DateSet | None, name: str, source: str, sender: str, today: date,
               lines: list[str], intro: str = "", head: str = "") -> str:
    if existing and existing.dates:
        # Keep what the family wrote around the dates.
        rows = existing.text.rstrip("\n").split("\n")
        at = next(i for i, ln in enumerate(rows) if parse_line(ln, ""))
        rest = [ln for ln in rows if not parse_line(ln, "")]
        return "\n".join([*rest[:at], *lines, *rest[at:]]) + "\n"
    return (f"---\ntype: dates\nsource: {json.dumps(source, ensure_ascii=False)}\n{head}---\n\n"
            f"# {name}\n\n"
            + (intro or f"From a calendar file {todo_mod.one_line(sender, 40)} shared in Signal "
                        f"on {today.isoformat()}.")
            + " One date per line; edit freely. A date is posted in the "
            "family group only if its line ends with `(remind: YYYY-MM-DD HH:MM)`. A sign before "
            f"the title says what kind it is: {IDEA} optional, not in the brief; {OPEN} an open "
            f"deadline, for something you can register for; {TAKEN} a deadline that is on the todo "
            "list; no sign: important.\n\n"
            + "\n".join(lines) + "\n")


def _slug(name: str) -> str:
    return " ".join(re.sub(r"[^\w -]", " ", name).split())[:60].strip() or "Dates"


def _find(sets: list[DateSet], name: str, source: str | None = None) -> DateSet | None:
    by_source = [s for s in sets if source and (s.source == source or source in s.merged)]
    by_name = [s for s in sets if s.name.casefold() == name.casefold()]
    return next(iter(by_source + by_name), None)


# --- adding without removing anything -----------------------------------------------------


def exactly(d: Saved) -> tuple[date, date, time | None, time | None, str]:
    """Everything the family reads in a line, so two of these are never different dates."""
    return d.day, d.last, d.at, d.until, d.title.casefold()


@dataclass
class _Added:
    text: str
    new: list[Saved] = field(default_factory=list)
    # How many were there already.
    known: int = 0
    # Known ones that got another reminder.
    reminded: int = 0


def _adding(text: str, new: list[Saved], same: Callable[[Saved], object],
            resign: bool = False) -> _Added:
    """The page with these dates too, all of them at the margin. No line is moved up, down or
    removed; the only changes to one are a reminder that the same date brings along, and its sign
    if the deadline is now on the todo list or, with `resign`, if the family just said what kind it
    is."""
    rows = flat(text).rstrip("\n").split("\n")
    out = _Added("")
    for d in sorted(new, key=lambda d: d.line):
        there = [(i, old) for i, row in enumerate(rows) if (old := parse_line(row, ""))]
        if match := next(((i, old) for i, old in there if same(old) == same(d)), None):
            i, old = match
            out.known += 1
            if (resign or d.sign == TAKEN) and old.sign not in {d.sign, TAKEN}:
                old = replace(old, sign=d.sign)
                rows[i] = old.line
            if more := set(d.reminders) - set(old.reminders):
                rows[i] = replace(old, reminders=tuple(sorted({*old.reminders, *more}))).line
                out.reminded += 1
            continue
        later = next((i for i, old in there if old.line > d.line), None)
        if later is not None:
            rows.insert(later, d.line)
        elif there:
            at = there[-1][0] + 1
            while at < len(rows) and rows[at][:1].isspace():  # a note under the last date
                at += 1
            rows.insert(at, d.line)
        else:
            rows += ["", d.line]
        out.new.append(d)
    out.text = "\n".join(rows) + "\n"
    return out


def notes_below(rows: list[str], i: int) -> list[str]:
    """The indented lines below an entry, which belong to it. An indented date does not: it is an
    entry of its own."""
    end = i + 1
    while (end < len(rows) and rows[end].strip() and rows[end][0].isspace()
           and not parse_line(rows[end], "")):
        end += 1
    return rows[i + 1:end]


ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")


def flat(text: str) -> str:
    """The page with its dates at the margin, and the notes below them moved along. A wiki editor
    may indent all of them, which looks the same in the wiki, or some below another one. Only the
    dates below an entry that is no date, such as "- School", stay below it."""
    out: list[str] = []
    rows = text.split("\n")
    indent = 0  # how much the entry moves left
    for i, row in enumerate(rows):
        own = _indent(row)
        if parse_line(row, ""):
            above = next((r for r in reversed(rows[:i]) if r.strip() and _indent(r) < own), "")
            indent = 0 if ITEM.match(above) and not parse_line(above, "") else own
            out.append(row[indent:])
            continue
        if row.strip() and not own:
            indent = 0
        out.append(row[min(indent, max(own - 2, 0)):])  # a note stays indented, however it was
    return "\n".join(out)


def _indent(row: str) -> int:
    return len(row) - len(row.lstrip())


def with_notes(text: str, d: Saved, below: list[str]) -> str:
    """The page with these indented lines below this date, unless they are there already."""
    rows = text.split("\n")
    there = [(i, x) for i, row in enumerate(rows) if (x := parse_line(row, ""))]
    at = next(i for same in (exactly, same_date) for i, x in there if same(x) == same(d))
    old = notes_below(rows, at)
    end = at + 1 + len(old)
    rows[end:end] = [b for b in below if b not in old]
    return "\n".join(rows)


def _head(text: str, key: str, value: str | None) -> str:
    """The page with this line in its frontmatter, or without it."""
    line = f"{key}: {value}\n" if value is not None else ""
    if not (head := HEAD.match(text)):
        return f"---\ntype: dates\n{line}---\n\n{text}" if line else text
    old = re.sub(rf"^{key}:.*\n", "", head[0], flags=re.MULTILINE)
    return old.removesuffix("---") + line + "---" + text[head.end():]


def _from_elsewhere(existing: DateSet | None, source: str) -> bool:
    """Whether these dates go into a set that other dates are in too, so none may be removed."""
    return bool(existing and existing.dates and (existing.merged or existing.source != source))


def _into(existing: DateSet, new: list[Saved], sources: list[str]) -> _Added:
    out = _adding(existing.text, new, exactly)
    if known := [s for s in dict.fromkeys([*existing.merged, *sources]) if s != existing.source]:
        out.text = _head(out.text, "merged", json.dumps(known, ensure_ascii=False))
    return out


def _alike(target: DateSet, new: list[Saved]) -> list[str]:
    """New dates at the same time as another one: both stay, but one may be superfluous."""
    out = []
    for d in new:
        twin = next((o for o in target.dates if (o.day, o.at) == (d.day, d.at)), None)
        if twin:
            out.append(f'{fmt(d.day)} "{twin.title}" and "{d.title}"')
    if not out:
        return []
    more = f" and {len(out) - MAX_ALIKE} more" if len(out) > MAX_ALIKE else ""
    return [f"At the same time, and I keep both: {'; '.join(out[:MAX_ALIKE])}{more}. You can "
            "also ask me to join the entries on the same date."]


def known(sets: list[DateSet]) -> str:
    names = [s.name for s in sets if s.dates]
    return f"I have: {', '.join(names[:MAX_LISTED])}." if names else "I have no saved dates yet."


async def missing(name: str, gw: Gateway, settings: Settings) -> str | None:
    """What to say if there is no set called this."""
    sets = await load(gw, settings)
    found = _find(sets, _slug(name))
    return None if found and found.dates else (
        f'I have no saved dates called "{name}". {known(sets)}')


def _unquoted(name: str) -> str:
    return name.strip().strip("\"'“”„«»‚‘’").strip()


# What comes after the second name, if they say more than two names.
_MORE = re.compile(r"\s*[,;:.–-]|\s+(?:and|but|then|with|without|while|und|aber|dann|mit|ohne|"
                   r"wobei|dabei)\b", re.IGNORECASE)
_BETWEEN = re.compile(r"\s+(?:into|with|to|in|mit|und|and)\s+", re.IGNORECASE)


def _pairs(sets_said: str) -> list[tuple[str, str]]:
    return [(_unquoted(sets_said[:m.start()]), _unquoted(sets_said[m.end():]))
            for m in _BETWEEN.finditer(sets_said)]


async def says_more(sets_said: str, gw: Gateway, settings: Settings) -> bool:
    """Whether `merge dates A into B …` goes on after two sets there are, with what should become
    of the entries. A name can have an "and" of its own, so the whole text is tried first."""
    full = [s for s in await load(gw, settings) if s.dates]
    pairs = [(a, b) for x, b in _pairs(sets_said) if (a := _find(full, _slug(x)))]
    if any(_find(full, _slug(b)) for _, b in pairs):
        return False
    return any((s := _find(full, _slug(b[:m.start()]))) and s.page != a.page
               for a, b in pairs for m in _MORE.finditer(b))


async def merge(sets_said: str, msg: InboundMessage, gw: Gateway, settings: Settings, store: Store,
                now: datetime) -> str:
    """`merge dates A into B`: show what B would be then, and ask."""
    sets = await load(gw, settings)
    full = [s for s in sets if s.dates]
    said = _pairs(sets_said)
    if not said:
        return f'Which ones? Write "merge dates <name> into <name>". {known(sets)}'
    # A name can have one of these words in it.
    found = [(a, b) for a, b in ((_find(full, _slug(x)), _find(full, _slug(y))) for x, y in said)]
    pair = next(((a, b) for a, b in found if a and b), None)
    if not pair:
        missing = next((said[i][0] if not a else said[i][1] for i, (a, b) in enumerate(found)
                        if a or b), None)
        return (f'I have no saved dates called "{missing}". ' if missing else
                "I don't know these sets. ") + known(sets)
    text, change = merging(*pair, msg, now)
    if change:
        return changes.ask(store, msg, change, text, settings.people)
    return text


def moving(source: DateSet, target: DateSet) -> tuple[_Added, str, bool]:
    """The target with the dates of the source and the notes below them, what is left of the
    source, and whether the dates are marked as optional because the source was."""
    # What was optional because of its page stays optional.
    ideas = source.quiet and not target.quiet
    target, source = (replace(s, text=flat(s.text)) for s in (target, source))
    moved = [replace(d, sign=d.sign or IDEA) if ideas else d for d in source.dates]
    added = _into(target, moved, [x for x in (source.source, *source.merged) if x])
    rows, rest = source.text.rstrip("\n").split("\n"), []
    while rows:
        below = notes_below(rows, 0) if (d := parse_line(rows[0], "")) else []
        if d and below:
            added.text = with_notes(added.text, replace(d, sign=d.sign or IDEA) if ideas else d,
                                    below)
        elif not d:
            rest.append(rows[0])
        del rows[:1 + len(below)]
    emptied = _head(_head("\n".join(rest), "source", None), "merged", None)
    return added, emptied.rstrip(), ideas


def kept_out(source: DateSet) -> str:
    return (f"The ones from {source.name} stay out of the brief: I mark them as optional "
            f"({IDEA}).")


def now_quiet(source: DateSet, target: DateSet) -> str:
    return (f"The brief leaves out the dates in {target.name}, so that changes for the ones from "
            f"{source.name}.")


def merging(source: DateSet, target: DateSet, msg: InboundMessage, now: datetime,
            alike: bool = True) -> tuple[str, changes.Change | None]:
    """What to say, and the change to ask about if there is one. `alike`: also name the entries
    at the same time."""
    if source.page == target.page:
        return "That is the same set twice.", None
    if reserved(source.name):
        return (f"{source.name} has dates from many documents, so I can't empty it. I can merge "
                "another set into it."), None
    added, emptied, ideas = moving(source, target)
    note = (f"{todo_mod.one_line(msg.sender, 40)} moved these dates to {target.name} on "
            f"{now.date().isoformat()}.")
    pages = [changes.Page(page=target.page, before=target.text, after=added.text),
             changes.Page(page=source.page, before=source.text,
                          after=f"{emptied}\n\n{note}\n")]
    total = len(target.dates) + len(added.new)
    change = changes.Change(
        t=now.timestamp(), pages=pages, message=f"Merge dates: {source.name} into {target.name}",
        done=f'Done. {target.where} now has {count(total)}, and {source.name} is empty. "undo" '
             f"takes it back for {changes.UNDO_MINUTES} minutes.")
    out = [f"{target.name} has {count(len(target.dates))}, {source.name} has "
           f"{count(len(source.dates))}."
           + (f" {added.known} {'is' if added.known == 1 else 'are'} the same in both."
              if added.known else "")
           + f" Together that is {count(total)} in {target.name}, and {source.name} will be empty."]
    out += _alike(target, added.new) if alike else []
    if added.reminded:
        out.append(f"{count(added.reminded, 'date gets', 'dates get')} a reminder as well.")
    if ideas:
        out.append(kept_out(source))
    elif target.quiet and not source.quiet:
        out.append(now_quiet(source, target))
    out.append(changes.SHALL_I)
    return "\n".join(out), change


# --- sharing a file -----------------------------------------------------------------------


def _key(msg: InboundMessage) -> str:
    """Offers belong to the person and the chat: only who shared the file can say yes."""
    return f"{OFFER_PREFIX}{'group' if msg.in_group else 'private'}:{msg.sender_id or msg.sender}"


def offers(store: Store, msg: InboundMessage, now: datetime) -> list[Offer]:
    found = [Offer.model_validate(o) for o in json.loads(store.get(_key(msg), "[]") or "[]")]
    cutoff = (now - timedelta(hours=OFFER_HOURS)).timestamp()
    return [o for o in found if o.t >= cutoff]


def set_offers(store: Store, msg: InboundMessage, items: list[Offer]) -> None:
    _set_offers(store, _key(msg), items)


def _set_offers(store: Store, key: str, items: list[Offer]) -> None:
    if items:
        store.set(key, json.dumps([o.model_dump() for o in items]))
    else:
        store.delete(key)


def prune(store: Store, now: datetime) -> None:
    """Forget dates nobody confirmed within a day."""
    cutoff = (now - timedelta(hours=OFFER_HOURS)).timestamp()
    for key in store.keys(OFFER_PREFIX):
        found = [Offer.model_validate(o) for o in json.loads(store.get(key, "[]") or "[]")]
        if any(o.t < cutoff for o in found):
            _set_offers(store, key, [o for o in found if o.t >= cutoff])


def fmt(day: date) -> str:
    return day.strftime("%a %d %b %Y")


def count(n: int, one: str = "date", many: str = "dates") -> str:
    return f"{n} {one if n == 1 else many}"


def _by_title(dates: list[Saved]) -> dict[str, list[Saved]]:
    out: dict[str, list[Saved]] = {}
    for d in dates:
        out.setdefault(d.title, []).append(d)
    return out


async def offer(msg: InboundMessage, gw: Gateway, settings: Settings, store: Store,
                now: datetime) -> str:
    """Show what the shared calendar files contain and ask whether to keep it."""
    pending = offers(store, msg, now)
    indexes = [i for i, f in enumerate(msg.files) if f.calendar]
    sets: list[DateSet] | None = None
    parts: list[str] = []
    offered: set[str] = set()
    for i in indexes:
        file = msg.files[i].name
        try:
            found = await gw.file_dates(msg.id, i)
        except FileUnreadable as exc:
            parts.append(f"I could not read {file}: {exc}.")
            continue
        today = now.date()
        dates = sorted({d for s in found.dates if (d := from_shared(s, settings)).last >= today},
                       key=lambda d: d.line)
        odd = (f"\n({count(found.unreadable, 'entry', 'entries')} in it I could not read.)"
               if found.unreadable else "")
        if not dates:
            parts.append(f"{file} has no dates from today on.{odd}")
            continue
        source = _source(file, found, dates)
        if reserved(source):
            source += " calendar"
        if source in offered:  # two files that call themselves the same
            source = f"{source} {i + 1}"
        if sets is None:
            sets = await load(gw, settings)
        existing = _find(sets, _slug(source), source)
        item = Offer(t=now.timestamp(), file=file, source=source,
                     name=existing.name if existing else _slug(source),
                     lines=[d.line for d in dates])
        pending = [o for o in pending if o.source != source] + [item]
        parts.append(_describe(item, dates, found, existing, today,
                               max(3, MAX_TITLES_SHOWN // len(indexes))) + odd)
        offered.add(source)
    _set_offers(store, _key(msg), pending)
    if offered:
        as_name = ', "save dates as <name>"' if len(pending) == 1 else ""
        parts.append("Shall I keep them in my wiki, for the whole family? Answer "
                     f'"save dates"{as_name} or "discard dates".')
    return "\n\n".join(parts)


async def offer_list(name: str, label: str, origin: str, dates: list[Saved], shown: list[str],
                     notes: list[str], msg: InboundMessage, gw: Gateway, settings: Settings,
                     store: Store, now: datetime) -> str:
    """The same for dates from a pasted list or a document, which become the set `name`."""
    source = _slug(name)
    sets = await load(gw, settings)
    existing = _find(sets, source, source)
    item = Offer(t=now.timestamp(), file=label, source=source, origin=origin,
                 name=existing.name if existing else source, lines=[d.line for d in dates])
    pending = [o for o in offers(store, msg, now) if o.source != source] + [item]
    _set_offers(store, _key(msg), pending)
    out = [f"{item.name}: {count(len(dates))} from {label}.", *shown, *notes]
    if existing and existing.dates:
        out.append(_compared(existing, item, now.date(), "list"))
    if len(pending) == 1:
        ask = (f'Shall I keep them as "{item.name}", for the whole family? Answer "save dates", '
               '"save dates as <name>" for another name, ')
        if any(s.dates and s is not existing and not reserved(s.name) for s in sets):
            ask += '"add dates to <name>" to put them into a set I already have, '
    else:
        ask = (f"Shall I keep them, and the dates from before ({len(pending)} sets)? Answer "
               '"save dates", ')
    return "\n".join(out) + (
        f'\n\n{ask}"save with reminders" to also get a message the evening before each date, or '
        '"discard dates".')


def _compared(existing: DateSet, item: Offer, today: date, what: str) -> str:
    if _from_elsewhere(existing, item.source):
        added = _into(existing, offered(item), [])
        return (f"I already have {existing.name}: {len(added.new)} new, {added.known} there "
                "already. It has dates from elsewhere too, so I only add to it.")
    _, new, gone, kept = _merge(existing, item, today)
    return (f"I already have {existing.name}: {new} new, {gone} no longer in the {what} "
            f"(I'd remove them), {count(kept, 'other stays', 'others stay')}.")


def _source(file: str, found: SharedDates, dates: list[Saved]) -> str:
    """A steady name for the set: the calendar's own or the file's. A file about one thing is
    named after it, because phones export single events under names like "Calendar"."""
    titles = {d.title for d in dates}
    if len(titles) == 1:
        return titles.pop()[:80]
    return clean(found.name or "") or clean(COPY.sub("", PurePosixPath(file).stem)) or "Dates"


def _describe(item: Offer, dates: list[Saved], found: SharedDates, existing: DateSet | None,
              today: date, limit: int) -> str:
    span = fmt(dates[0].day)
    if (last := max(d.last for d in dates)) > dates[0].day:
        span += f" to {fmt(last)}"
    out = [f"{item.file}: {count(len(dates))}, {span}."]
    titles = _by_title(dates)
    for title, ds in list(titles.items())[:limit]:
        when = fmt(ds[0].day) + (f" {ds[0].at:%H:%M}" if ds[0].at else "")
        out.append(f"• {title}: " + (when if len(ds) == 1 else f"{count(len(ds))}, next {when}"))
    if len(titles) > limit:
        out.append(f"• … and {len(titles) - limit} more")
    if n := sum(bool(d.reminders) for d in dates):
        out.append(f"{count(n, 'date has', 'dates have')} a reminder in the file; I'd post "
                   "those in the family group. All of them show up in the brief.")
    if found.until:
        out.append(f"The file goes on after {fmt(found.until)}. I only take the dates up to "
                   "then; share it again later for the rest.")
    if existing and existing.dates:
        out.append(_compared(existing, item, today, "file"))
    return "\n".join(out)


async def save(name: str, msg: InboundMessage, gw: Gateway, settings: Settings, store: Store,
               now: datetime, remind: bool = False, add_only: bool = False) -> str:
    """`remind`: also post each date in the group the evening before. `add_only`: into the set
    called `name`, which must exist."""
    pending = offers(store, msg, now)
    if not pending:
        return ("I have no dates from you waiting. Share a calendar file (.ics) or PDF first; "
                "I keep what's in it for a day until you answer.")
    if name and len(pending) > 1:
        return (f'You shared {len(pending)} sets of dates, so I can\'t give them one name. Answer '
                '"save dates" or "discard dates".')
    if name and reserved(name):
        return (f'"{name}" is my page for dates from letters and web pages. Please choose another '
                'name, e.g. "save dates as Waste".')
    done = []
    changed: list[changes.Page] = []
    while pending:
        item = pending[0]
        if remind:
            item = item.model_copy(update={"lines": [
                (d if d.reminders else replace(d, reminders=evening_before(d.day, now))).line
                for d in offered(item)]})
        sets = await load(gw, settings)
        existing = _find(sets, _slug(name)) if name else _find(sets, item.name, item.source)
        if existing and (add_only or _from_elsewhere(existing, item.source)):
            new_dates = offered(item)
            added = _into(existing, new_dates, [item.source])
            await gw.wiki_write(existing.page, added.text, f"Dates from {msg.sender}",
                                replaces=existing.text)
            pending = pending[1:]
            _set_offers(store, _key(msg), pending)
            changed.append(changes.Page(page=existing.page, before=existing.text,
                                        after=added.text))
            done.append("\n".join([
                f"Added {count(len(added.new))} to {existing.where}."
                + (f" {added.known} there already." if added.known else ""),
                *_alike(existing, added.new)]))
            continue
        title = existing.name if existing else _slug(name or item.name)
        page = existing.page if existing else f"{settings.dates_prefix}{title}.md"
        lines, new, gone, kept = _merge(existing, item, now.date())
        intro = (f"From {item.origin} {todo_mod.one_line(msg.sender, 40)} shared in Signal on "
                 f"{now.date().isoformat()}." if item.origin else "")
        text = _page_text(existing, title, item.source, msg.sender, now.date(), lines, intro)
        await gw.wiki_write(page, text, f"Dates from {msg.sender}",
                            replaces=existing.text if existing else None)
        changed.append(changes.Page(page=page, before=existing.text if existing else "",
                                    after=text))
        # One by one, so a failure later doesn't ask about the saved ones again.
        pending = pending[1:]
        _set_offers(store, _key(msg), pending)
        where = page.removesuffix(".md")
        if existing and existing.dates:
            done.append(f"Updated {where}: {new} new, {gone} removed, {kept} kept from before.")
        else:
            done.append(f"Saved {count(len(lines))} in {where}.")
    if len(changed) == len(done):  # all of it can be taken back
        changes.record(store, msg, changes.joined(changed), now)
        return "\n".join(done) + '\n"undo" takes it back, "dates" lists what I have.'
    return "\n".join(done) + '\n"dates" lists what I have.'


def evening_before(day: date, now: datetime) -> tuple[datetime, ...]:
    """When to remind of a date, unless that has passed."""
    when = datetime.combine(day - timedelta(days=1), REMIND_AT)
    return (when,) if when > now.replace(tzinfo=None) else ()


def remind_at(day: date, now: datetime, settings: Settings, days_before: int | None = None,
              at: str | None = None) -> tuple[datetime, ...]:
    """The same for a day or time they chose. On the day itself it is in the morning."""
    days = 1 if days_before is None else days_before
    clock = REMIND_AT if days else settings.reminder_time
    try:
        clock = time.fromisoformat(at.zfill(5)) if at else clock
    except ValueError:  # 25:00
        pass
    when = datetime.combine(day - timedelta(days=days), clock)
    return (when,) if when > now.replace(tzinfo=None) else ()


def same_date(d: Saved) -> tuple[date, date, time | None, str]:
    """What makes a date the same one, whatever is in the brackets after its title: a letter and a
    web page can both have it."""
    return d.day, d.last, d.at, re.sub(r"\s*\([^()]*\)$", "", d.title).casefold()


def reserved(name: str) -> bool:
    """The pages that collect dates from many documents. A calendar file replaces the days it
    covers, so it may not use one of them."""
    return _slug(name).casefold() in {p.casefold() for p in SHARED_PAGES}


def set_name(title: str) -> str:
    """A name for the set of one document, as its page will be called."""
    name = _slug(title)
    return f"{name} dates" if reserved(name) else name


async def add(name: str, new: list[Saved], sender: str, gw: Gateway, settings: Settings,
              today: date, own: bool = False, resign: bool = False) -> tuple[str, changes.Page]:
    """Add single dates to the page with this name, next to what is there. Returns the page's name,
    and what changed on it, for "undo"."""
    sets = await load(gw, settings)
    page = added_page(name, new, sender, sets, settings, today, own, resign)
    await gw.wiki_write(page.page, page.after, f"Dates from {sender}",
                        replaces=page.before or None)
    return page.name, page


def added_page(name: str, new: list[Saved], sender: str, sets: list[DateSet], settings: Settings,
               today: date, own: bool = False, resign: bool = False) -> changes.Page:
    """The page with this name once these dates are on it. `own`: the set of one document.
    `resign`: the family said what kind of date they are, also for the ones there already."""
    title = next((r for r in SHARED_PAGES if r.casefold() == _slug(name).casefold()),
                 _slug(name))
    existing = _find(sets, title, title)
    page = existing.page if existing else f"{settings.dates_prefix}{title}.md"
    if existing and existing.dates:
        text = _adding(existing.text, new, exactly if own else same_date, resign).text
        if not reserved(title) and DOCUMENTS not in existing.merged:
            # So that a calendar file with this name doesn't remove them again.
            text = _head(text, "merged", json.dumps([*existing.merged, DOCUMENTS],
                                                    ensure_ascii=False))
        return changes.Page(page=page, before=existing.text, after=text)
    intro, head = "Dates from documents and web pages the family shared in Signal.", ""
    if not reserved(title):
        head = f"merged: {json.dumps([DOCUMENTS])}\n"
    if title == OPTIONAL:
        head = "brief: no\n"
        intro = ("Things the family might want to go to, from documents and web pages shared in "
                 "Signal. They are not in the brief, because of the `brief: no` at the top of "
                 "this page; ask me about them.")
    if title == DEADLINES:
        intro = ("Registration deadlines from documents and web pages the family shared in Signal. "
                 f"The brief mentions an open one {' and '.join(map(str, MENTION_DAYS))} days "
                 'before; "want" and its name puts it on the todo list.')
    return changes.Page(page=page, before=existing.text if existing else "", after=_page_text(
        existing, title, title, sender, today, sorted({d.line for d in new}), intro, head))


def discard(msg: InboundMessage, store: Store, now: datetime) -> str:
    waiting = bool(offers(store, msg, now))
    store.delete(_key(msg))
    return "OK, I didn't save them." if waiting else "I have no dates from you waiting."


async def listing(gw: Gateway, settings: Settings, today: date) -> str:
    rows = []
    for s in await load(gw, settings):
        ahead = [d for d in all_dates([s]) if d.last >= today]
        if ahead:
            rows.append(f"• {s.name}: {count(len(ahead))} to come, next {fmt(ahead[0].day)} "
                        f"{ahead[0].title}" + (" (not in the brief)" if s.quiet else ""))
        elif s.dates:
            rows.append(f"• {s.name}: all dates have passed")
    if not rows:
        return "I have no saved dates. Share a calendar file (.ics) or PDF with me to add some."
    more = [f"… and {len(rows) - MAX_LISTED} more"] if len(rows) > MAX_LISTED else []
    return "\n".join(["Saved dates:", *rows[:MAX_LISTED], *more,
                      '"forget dates <name>" removes a set, "merge dates <name> into <name>" '
                      "puts two together."])


async def forget(name: str, msg: InboundMessage, gw: Gateway, settings: Settings, store: Store,
                 now: datetime) -> str:
    found = _find([s for s in await load(gw, settings) if s.dates], _slug(name))
    if not found:
        return f'I have no saved dates called "{name}". "dates" lists them.'
    if reserved(found.name):
        return _many(found)
    page = _emptied(found, msg, now.date())
    await gw.wiki_write(page.page, page.after, f"Remove dates: {found.name}", replaces=page.before)
    changes.record(store, msg, [page], now)
    return f'Removed {count(len(found.dates))} from {found.where}. "undo" brings them back.'


async def removing_said(words: str, msg: InboundMessage, gw: Gateway, llm: Llm,
                        settings: Settings, now: datetime) -> tuple[str, changes.Change | None]:
    """Removing whole sets in free wording: what to say, and the change to ask about."""
    sets = [s for s in await load(gw, settings) if s.dates]
    found = [sets[n - 1] for n in dict.fromkeys(await which(words, [s.name for s in sets], llm))
             ] if sets else []
    if not found:
        return f"Which set of dates do you mean? {known(sets)}", None
    if many := next((s for s in found if reserved(s.name)), None):
        return _many(many), None
    what = " and ".join(f"{s.name} ({count(len(s.dates))})" for s in found)
    return f"I would remove {what}. {changes.SHALL_I}", changes.Change(
        t=now.timestamp(), pages=[_emptied(s, msg, now.date()) for s in found],
        message=f"Remove dates: {', '.join(s.name for s in found)}"[:100],
        done=f'Removed {what}. "undo" brings them back.')


# What a set leaves behind under its old name, so that name can be used again.
_RENAMED = re.compile(r"---\ntype: dates\n---\n\n# [^\n]*\n\n[^\n]* renamed this set to [^\n]* on "
                      r"\d{4}-\d{2}-\d{2}\.\n*")


async def renaming_said(words: str, msg: InboundMessage, gw: Gateway, llm: Llm,
                        settings: Settings, now: datetime) -> tuple[str, changes.Change | None]:
    """A new name for a set: its text moves to a new page. The old one stays and
    says so, because of links to it."""
    sets = await load(gw, settings)
    full = [s for s in sets if s.dates]
    if not full:
        return known(sets), None
    c = await entry_change(words, [s.name for s in full], llm, now)
    if c.op == "unclear" or len(set(c.numbers)) != 1 or not c.title:
        return f'Which set, and what should it be called? {known(sets)}', None
    old, name = full[c.numbers[0] - 1], _slug(clean(_unquoted(c.title)))
    if reserved(old.name) or reserved(name):
        return (f"{old.name if reserved(old.name) else name} is a page for dates from many "
                "documents, so that name can't change or be used."), None
    if name == old.name:
        return f"It is called {name} already.", None
    there = _find([s for s in full if s.page != old.page], name)
    if there:
        return (f'I already have a set called {there.name}. "merge dates {old.name} into '
                f'{there.name}" puts them together.'), None
    page = f"{settings.dates_prefix}{name}.md"
    text = re.sub(rf"^# {re.escape(old.name)}[ \t]*$", lambda _: f"# {name}", old.text, count=1,
                  flags=re.MULTILINE)
    before = await gw.wiki_page(page) or ""
    if before.strip() and not _RENAMED.fullmatch(before):  # never write over what is there
        return (f"There is a page {page.removesuffix('.md')} already, with other text on it. "
                "Please choose another name."), None
    note = (f"---\ntype: dates\n---\n\n# {old.name}\n\n{todo_mod.one_line(msg.sender, 40)} renamed "
            f"this set to {name} on {now.date().isoformat()}.\n")
    return f"I would rename {old.name} to {name}. {changes.SHALL_I}", changes.Change(
        t=now.timestamp(), pages=[changes.Page(page=page, before=before, after=text),
                                  changes.Page(page=old.page, before=old.text, after=note)],
        message=f"Rename dates: {old.name} to {name}"[:100],
        done=f'{old.name} is now called {name}. "undo" takes it back.')


def _many(found: DateSet) -> str:
    return (f"{found.where} has dates from many documents. Please delete the lines you don't "
            "want there.")


def _emptied(found: DateSet, msg: InboundMessage, today: date) -> changes.Page:
    source = json.dumps(found.source or found.name, ensure_ascii=False)
    return changes.Page(page=found.page, before=found.text, after=(
        f"---\ntype: dates\nsource: {source}\n---\n\n# {found.name}\n\n"
        f"{todo_mod.one_line(msg.sender, 40)} removed these dates on "
        f"{today.isoformat()}. They are still in this page's history.\n"))


# --- deadlines the family wants ------------------------------------------------------------

WANT = re.compile(r"^(?:(?:we|i|wir|ich)\s+)?(?:want|wollen|möchten|möchte)\s+(?P<what>.+?)"
                  r"(?:,?\s+(?:please|bitte))?[.!]*$", re.IGNORECASE)
_WANT_FILL = set("the both all these those this and to for of us in register registration sign up "
                 "number numbers die das den der diese dieses beide alle und zu für uns anmelden "
                 "anmeldung nummer nummern bei beim".split())
MAX_WANTED = 12


def todo_line(title: str, day: date, at: time | None, origin: str) -> str:
    return (f"- [ ] {title} ({origin}) due: {day.isoformat()}"
            + (f" at: {at:%H:%M}" if at else ""))


# How the brain names a deadline when it reads a document. The ones saved before deadlines had a
# sign of their own can only be told by it.
_DEADLINE = re.compile(r"[^:]*(?:\b(?:anmelde(?:schluss|frist)|deadline|frist)\b[^:]*|"
                       r"\bregistration\s*)(?::|$)", re.IGNORECASE)
# Where a date or todo is from, at the end of its text.
_ORIGIN = re.compile(r"\s+\((?P<origin>(?:[^()]|\([^()]*\))*)\)$")


def is_deadline(d: Saved) -> bool:
    return d.sign in {OPEN, TAKEN} or bool(_DEADLINE.match(d.title))


def has_todo(todos: list[todo_mod.Todo], d: Saved) -> bool:
    """Whether one of these is for this deadline: the same day and the same name, not only a part
    of it, because "Week 1" is not "Week 10". Where it is from may differ."""
    def plain(text: str) -> str:
        found = todo_mod.parse("", f"- [ ] {text}")  # as a todo's text is read
        return found[0].text.casefold() if found else ""

    names = {plain(d.title)}
    if (m := _ORIGIN.search(d.title)) and "://" in m["origin"]:  # its todo has the page's title
        names.add(plain(d.title[:m.start()]))
    return any(t.due == d.day and {t.text.casefold(), plain(_ORIGIN.sub("", t.text))} & names
               for t in todos)


def named(what: str, text: str) -> bool:
    """Whether "want …" is about the deadline with this text. Bare numbers belong to a list."""
    words = [w for w in re.findall(r"\w+", what.casefold()) if w not in _WANT_FILL]
    return any(not w.isdigit() for w in words) and all(w in text.casefold() for w in words)


async def want(what: str, msg: InboundMessage, gw: Gateway, settings: Settings, store: Store,
               now: datetime) -> str | None:
    """ "want ski camp": put the saved open deadlines with this name on the todo list. More than
    one is shown first. None if there is none, because then it is about something else."""
    sets = await load(gw, settings)
    still_open = {exactly(d) for d in all_dates(sets) if d.sign != TAKEN}

    def fits(d: Saved) -> bool:
        return (d.sign in {OPEN, ""} and is_deadline(d) and d.day >= now.date()
                and exactly(d) in still_open
                and named(what, f"{d.title} {d.group} {d.day.year}"))

    found = all_dates([replace(s, dates=[d for d in s.dates if fits(d)]) for s in sets])
    if not found:
        return None
    if len(found) > MAX_WANTED:
        return (f"That fits {len(found)} open deadlines. Please name the one you want more "
                "exactly.")
    keys = {exactly(d) for d in found}
    pages: list[changes.Page] = []
    todo_page = settings.todo_pages[0]
    before = await gw.wiki_page(todo_page)
    on_list = [t for p in settings.todo_pages if p != settings.reminders_page
               for t in todo_mod.parse(p, await gw.wiki_page(p) or "") if not t.done]
    there = [d for d in found if has_todo(on_list, d)]
    lines = "".join(f"{todo_line(d.title, d.day, d.at, d.group)}\n"
                    for d in found if d not in there)
    if before is None and lines:
        await gw.wiki_append(todo_page, "", f"Todo page for {msg.sender}")
        before = await gw.wiki_page(todo_page) or ""
    if lines:
        pages.append(changes.Page(page=todo_page, before=before or "",
                                  after=f"{(before or '').rstrip()}\n{lines}".lstrip("\n")))
    for s in sets:
        rows = s.text.split("\n")
        for i, row in enumerate(rows):
            if (d := parse_line(row, s.name)) and d.sign in {OPEN, ""} and exactly(d) in keys:
                rows[i] = replace(d, sign=TAKEN).line
        if (after := "\n".join(rows)) != s.text:
            pages.append(changes.Page(page=s.page, before=s.text, after=after))
    shown = [f"• {d.title}, until {fmt(d.day)}"
             + (" (it was there already)" if d in there else "") for d in found]
    change = changes.Change(
        t=now.timestamp(), pages=pages, message=f"{msg.sender} wants: {found[0].title}"[:100],
        done="\n".join([f"On the todo list in {todo_page.removesuffix('.md')}:", *shown,
                        '"undo" takes it back.']))
    if len(found) == 1:
        return await changes.carry_out(change, msg, gw, store, now)
    return changes.ask(store, msg, change, "\n".join([
        f"That fits {len(found)}:", *shown,
        'Put all of them on the todo list? Answer "yes" or "no", or name one more exactly.',
    ]), settings.people)


# --- using the dates ----------------------------------------------------------------------


def for_question(sets: list[DateSet], terms: list[str], today: date) -> list[str]:
    """The coming dates by title: many for what the question names, the next few for the rest."""
    notes = {IDEA: "optional, only an idea", OPEN: "open deadline, nobody has said yes to it",
             TAKEN: "deadline, on the todo list"}
    rows: list[tuple[tuple[bool, bool], str]] = []
    ahead = [d for d in all_dates(sets) if d.last >= today]
    # The same title can be optional once and important another time.
    kinds = {(d.quiet, d.sign): None for d in ahead}
    for title, ds in ((t, ds) for kind in kinds
                      for t, ds in _by_title([d for d in ahead
                                              if (d.quiet, d.sign) == kind]).items()):
        named = f"{title} {ds[0].group}".casefold()
        words = [w for w in re.findall(r"\w+", named) if len(w) > 3]
        # German compounds: "Papier" is asked for as "Papierabfuhr" and the other way round.
        hit = any(t in named or any(w in t for w in words) for t in terms)
        shown = ds[:30 if hit else 3]
        text = ", ".join(fmt(d.day) + (f" to {fmt(d.last)}" if d.last > d.day else "")
                         + (f" {d.at:%H:%M}" if d.at else "") for d in shown)
        if len(ds) > len(shown):
            text += f" and {len(ds) - len(shown)} more until {fmt(ds[-1].day)}"
        idea = ds[0].quiet or ds[0].sign == IDEA
        note = notes.get(IDEA if idea and not ds[0].sign else ds[0].sign)
        rows.append(((not hit, idea), f"{title} [{ds[0].group}]" + (f" ({note})" if note else "")
                     + f": {text}"))
    return [line for _, line in sorted(rows, key=lambda r: r[0])[:40]]


async def send_due(gw: Gateway, settings: Settings, store: Store, now: datetime) -> int:
    """Post the dates whose reminder time has come, all in one message."""
    due: list[tuple[str, str]] = []
    for d in all_dates(await load(gw, settings)):
        if d.last < now.date() or d.sign == TAKEN:  # the todo has reminders of its own
            continue
        for r in d.reminders:
            key = hashlib.sha256(f"date|{d.line}|{r.isoformat()}".encode()).hexdigest()[:32]
            if now - CATCH_UP <= r.replace(tzinfo=settings.tz) <= now and (
                    not store.reminder_sent(key)):
                due.append((key, f"{_when(d, now.date())}: {d.title}"))
    due = due[:MAX_POSTED_AT_ONCE]  # the rest a minute later
    if due:
        # Two reminders for one date can fall together after a sleep; say it once.
        await gw.send("⏰ " + "\n⏰ ".join(dict.fromkeys(text for _, text in due)))
        for key, _ in due:
            store.mark_reminder(key)
    return len(due)


def _when(d: Saved, today: date) -> str:
    days = (d.day - today).days
    label = {0: "Today", 1: "Tomorrow"}.get(days, d.day.strftime("%a %d %b"))
    if days < 0:
        label = f"Since {label}"
    return label + (f" {d.at:%H:%M}" if d.at else "")
