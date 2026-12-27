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

Dates from documents and web pages (papers.py) go to one of two pages there: Important, or
Optional for things the family might want to go to. The second one has "brief: no" at its top, which
works on any page here: its dates stay out of the brief and only come up in answers.

A list someone pastes, or a document, can also become a set of its own (datelists.py). There the
model copies the dates out of the text; from then on it is the same as a set from a file.
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from pathlib import PurePosixPath

from homebrain_contracts import InboundMessage, SharedDate, SharedDates
from pydantic import BaseModel

from . import people
from . import todos as todo_mod
from .gateway_client import FileUnreadable, Gateway
from .reminders import CATCH_UP
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)

IMPORTANT = "Important"
OPTIONAL = "Optional"
OFFER_PREFIX = "dates-offer:"
OFFER_HOURS = 24
MAX_PAGES = 50
# "save with reminders" posts a date in the group at this time the day before.
REMIND_AT = time(18, 0)
MAX_TITLES_SHOWN = 12
MAX_LISTED = 20
MAX_POSTED_AT_ONCE = 20
NOT_READABLE = "I can only read calendar files (.ics), PDFs and photos, not other files."

_D = r"\d{4}-\d{2}-\d{2}"
_T = r"\d{1,2}:\d{2}"
LINE = re.compile(rf"^\s*[-*]\s+(?P<day>{_D})(?:\s+to\s+(?P<last>{_D}))?"
                  rf"(?:\s+(?P<at>{_T})(?:\s*[-–]\s*(?P<until>{_T}))?)?:?\s+(?P<title>\S.*?)\s*$")
REMIND = re.compile(rf"\s*\(remind:\s*(?P<when>{_D} {_T}(?:\s*,\s*{_D} {_T})*)\)\s*$",
                    re.IGNORECASE)
SOURCE = re.compile(r'^source:\s*(?P<value>".*")\s*$', re.MULTILINE)
HEAD = re.compile(r"\A---\n.*?\n---$", re.DOTALL | re.MULTILINE)
QUIET = re.compile(r"^brief:\s*[\"']?(?:no|off|false|nein)\b", re.MULTILINE | re.IGNORECASE)
# "waste (1).ics" is a second download of waste.ics.
COPY = re.compile(r"\s*\(\d+\)$")

SAVE = re.compile(r"^(?:save dates|dates save|termine speichern|speichere (?:die )?termine)"
                  r"(?:\s+(?:as|als)\s+(?P<name>.+))?$", re.IGNORECASE)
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

    @property
    def line(self) -> str:
        when = self.day.isoformat()
        if self.last > self.day:
            when += f" to {self.last.isoformat()}"
        if self.at:
            when += f" {self.at:%H:%M}" + (f"-{self.until:%H:%M}" if self.until else "")
        remind = ", ".join(f"{r:%Y-%m-%d %H:%M}" for r in self.reminders)
        return f"- {when}: {self.title}" + (f" (remind: {remind})" if remind else "")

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


def clean(text: str) -> str:
    """Text from a file made safe for one wiki line: no links, markup, mentions or 'remind:'."""
    flat = re.sub(r"[\[\]<>`|]", " ", todo_mod.one_line(text, 200))
    flat = re.sub(r"\(\s*remind:", "(", flat, flags=re.IGNORECASE)
    return todo_mod.one_line(people.to_wiki(flat, {}), 120)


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


def _parse_line(line: str, group: str) -> Saved | None:
    m = LINE.match(line)
    if not m:
        return None
    title, reminders = m["title"], ()
    try:
        if r := REMIND.search(title):
            title = title[:r.start()]
            reminders = tuple(datetime.strptime(w.strip(), "%Y-%m-%d %H:%M")
                              for w in r["when"].split(","))
        day = date.fromisoformat(m["day"])
        return Saved(day, title, date.fromisoformat(m["last"]) if m["last"] else day,
                     time.fromisoformat(m["at"].zfill(5)) if m["at"] else None,
                     time.fromisoformat(m["until"].zfill(5)) if m["until"] else None,
                     reminders, group)
    except ValueError:  # 2027-02-30, typed by hand
        return None


def parse_page(page: str, text: str) -> DateSet:
    out = DateSet(page, text)
    out.dates = [d for ln in text.splitlines() if (d := _parse_line(ln, out.name))]
    return out


async def load(gw: Gateway, settings: Settings) -> list[DateSet]:
    pages = await gw.wiki_list(settings.dates_prefix)
    out = []
    for page in pages[:MAX_PAGES]:
        if text := await gw.wiki_page(page):
            out.append(parse_page(page, text))
    return out


def all_dates(sets: list[DateSet]) -> list[Saved]:
    """Every date once, also when two sets have it; then the one for the brief counts."""
    seen: dict[tuple[date, time | None, str], Saved] = {}
    for s in sorted(sets, key=lambda s: s.quiet):
        for d in s.dates:
            seen.setdefault((d.day, d.at, d.title.casefold()), d)
    return sorted(seen.values(), key=lambda d: (d.day, d.at or time(0, 0), d.title))


def on_day(dates: list[Saved], day: date) -> list[str]:
    return [d.text for d in dates if d.day <= day <= d.last]


def _merge(existing: DateSet | None, offer: Offer, today: date) -> tuple[list[str], int, int, int]:
    """The page's new date lines, and how many are new, replaced and kept from before.

    The file decides about the days it covers from today on. Everything else on the page stays,
    so next year's file under the same name doesn't drop the rest of this year."""
    new = [d for ln in offer.lines if (d := _parse_line(ln, ""))]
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
        at = next(i for i, ln in enumerate(rows) if _parse_line(ln, ""))
        rest = [ln for ln in rows if not _parse_line(ln, "")]
        return "\n".join([*rest[:at], *lines, *rest[at:]]) + "\n"
    return (f"---\ntype: dates\nsource: {json.dumps(source, ensure_ascii=False)}\n{head}---\n\n"
            f"# {name}\n\n"
            + (intro or f"From a calendar file {todo_mod.one_line(sender, 40)} shared in Signal "
                        f"on {today.isoformat()}.")
            + " One date per line; edit freely. A date is posted in the "
            "family group only if its line ends with `(remind: YYYY-MM-DD HH:MM)`.\n\n"
            + "\n".join(lines) + "\n")


def _slug(name: str) -> str:
    return " ".join(re.sub(r"[^\w -]", " ", name).split())[:60].strip() or "Dates"


def _find(sets: list[DateSet], name: str, source: str | None = None) -> DateSet | None:
    by_source = [s for s in sets if source and s.source == source]
    by_name = [s for s in sets if s.name.casefold() == name.casefold()]
    return next(iter(by_source + by_name), None)


# --- sharing a file -----------------------------------------------------------------------


def _key(msg: InboundMessage) -> str:
    """Offers belong to the person and the chat: only who shared the file can say yes."""
    return f"{OFFER_PREFIX}{'group' if msg.in_group else 'private'}:{msg.sender_id or msg.sender}"


def offers(store: Store, msg: InboundMessage, now: datetime) -> list[Offer]:
    found = [Offer.model_validate(o) for o in json.loads(store.get(_key(msg), "[]") or "[]")]
    cutoff = (now - timedelta(hours=OFFER_HOURS)).timestamp()
    return [o for o in found if o.t >= cutoff]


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
    existing = _find(await load(gw, settings), source, source)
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
    else:
        ask = (f"Shall I keep them, and the dates from before ({len(pending)} sets)? Answer "
               '"save dates", ')
    return "\n".join(out) + (
        f'\n\n{ask}"save with reminders" to also get a message the evening before each date, or '
        '"discard dates".')


def _compared(existing: DateSet, item: Offer, today: date, what: str) -> str:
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
               now: datetime, remind: bool = False) -> str:
    """`remind`: also post each date in the group the evening before."""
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
    while pending:
        item = pending[0]
        if remind:
            item = item.model_copy(update={"lines": [
                (d if d.reminders else replace(d, reminders=evening_before(d.day, now))).line
                for ln in item.lines if (d := _parse_line(ln, ""))]})
        sets = await load(gw, settings)
        existing = _find(sets, _slug(name)) if name else _find(sets, item.name, item.source)
        title = existing.name if existing else _slug(name or item.name)
        page = existing.page if existing else f"{settings.dates_prefix}{title}.md"
        lines, new, gone, kept = _merge(existing, item, now.date())
        intro = (f"From {item.origin} {todo_mod.one_line(msg.sender, 40)} shared in Signal on "
                 f"{now.date().isoformat()}." if item.origin else "")
        await gw.wiki_write(page, _page_text(existing, title, item.source, msg.sender, now.date(),
                                       lines, intro),
                            f"Dates from {msg.sender}")
        # One by one, so a failure later doesn't ask about the saved ones again.
        pending = pending[1:]
        _set_offers(store, _key(msg), pending)
        where = page.removesuffix(".md")
        if existing and existing.dates:
            done.append(f"Updated {where}: {new} new, {gone} removed, {kept} kept from before.")
        else:
            done.append(f"Saved {count(len(lines))} in {where}.")
    return "\n".join(done) + '\n"dates" lists what I have.'


def evening_before(day: date, now: datetime) -> tuple[datetime, ...]:
    """When to remind of a date, unless that has passed."""
    when = datetime.combine(day - timedelta(days=1), REMIND_AT)
    return (when,) if when > now.replace(tzinfo=None) else ()


def _same(d: Saved) -> tuple[date, time | None, str]:
    """What makes a date the same one, whatever is in the brackets after its title."""
    return d.day, d.at, re.sub(r"\s*\([^()]*\)$", "", d.title).casefold()


def reserved(name: str) -> bool:
    """The pages that collect dates from many documents. A calendar file replaces the days it
    covers, so it may not use one of them."""
    return _slug(name).casefold() in {IMPORTANT.casefold(), OPTIONAL.casefold()}


async def add(name: str, new: list[Saved], sender: str, gw: Gateway, settings: Settings,
              today: date) -> str:
    """Add single dates to the page with this name, next to what is there. Returns the page."""
    title = _slug(name)
    existing = _find(await load(gw, settings), title, title)
    page = existing.page if existing else f"{settings.dates_prefix}{title}.md"
    # A date that is there already keeps its line, unless this one brings a reminder.
    old = {_same(d): d for d in (existing.dates if existing else [])}
    for d in new:
        if _same(d) not in old or d.reminders:
            old[_same(d)] = d
    intro, head = "Dates from documents and web pages the family shared in Signal.", ""
    if title == OPTIONAL:
        head = "brief: no\n"
        intro = ("Things the family might want to go to, from documents and web pages shared in "
                 "Signal. They are not in the brief, because of the `brief: no` at the top of "
                 "this page; ask me about them.")
    await gw.wiki_write(page, _page_text(existing, title, title, sender, today,
                                         sorted(d.line for d in old.values()), intro, head),
                        f"Dates from {sender}")
    return page.removesuffix(".md")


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
                      '"forget dates <name>" removes a set.'])


async def forget(name: str, msg: InboundMessage, gw: Gateway, settings: Settings,
                 today: date) -> str:
    found = _find([s for s in await load(gw, settings) if s.dates], _slug(name))
    if not found:
        return f'I have no saved dates called "{name}". "dates" lists them.'
    if reserved(found.name):
        return (f"{found.page.removesuffix('.md')} has dates from many documents. Please delete "
                "the lines you don't want there.")
    source = json.dumps(found.source or found.name, ensure_ascii=False)
    await gw.wiki_write(found.page,
                        f"---\ntype: dates\nsource: {source}\n---\n\n# {found.name}\n\n"
                        f"{todo_mod.one_line(msg.sender, 40)} removed these dates on "
                        f"{today.isoformat()}. They are still in this page's history.\n",
                        f"Remove dates: {found.name}")
    return f"Removed {count(len(found.dates))} from {found.page.removesuffix('.md')}."


# --- using the dates ----------------------------------------------------------------------


def for_question(sets: list[DateSet], terms: list[str], today: date) -> list[str]:
    """The coming dates by title: many for what the question names, the next few for the rest."""
    quiet = {s.name for s in sets if s.quiet}
    rows: list[tuple[tuple[bool, bool], str]] = []
    ahead = [d for d in all_dates(sets) if d.last >= today]
    for title, ds in _by_title(ahead).items():
        named = f"{title} {ds[0].group}".casefold()
        words = [w for w in re.findall(r"\w+", named) if len(w) > 3]
        # German compounds: "Papier" is asked for as "Papierabfuhr" and the other way round.
        hit = any(t in named or any(w in t for w in words) for t in terms)
        shown = ds[:30 if hit else 3]
        text = ", ".join(fmt(d.day) + (f" to {fmt(d.last)}" if d.last > d.day else "")
                         + (f" {d.at:%H:%M}" if d.at else "") for d in shown)
        if len(ds) > len(shown):
            text += f" and {len(ds) - len(shown)} more until {fmt(ds[-1].day)}"
        rows.append(((not hit, ds[0].group in quiet), f"{title} [{ds[0].group}]: {text}"))
    return [line for _, line in sorted(rows, key=lambda r: r[0])[:40]]


async def send_due(gw: Gateway, settings: Settings, store: Store, now: datetime) -> int:
    """Post the dates whose reminder time has come, all in one message."""
    due: list[tuple[str, str]] = []
    for d in all_dates(await load(gw, settings)):
        if d.last < now.date():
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
