"""Changing the entries of a set of dates freely: join them, reword them, leave some out.

Here the model gets room and code sets the limits. The model sees the entries of the sets the
family named and the whole request, and proposes what the new entries are, each with the numbers
of the old ones it replaces. Code decides what may come of that:

- only pages of saved dates change, and only after a "yes"
- joining entries keeps all their words unless the family wants other texts; if the proposal loses
  some, code joins the texts itself
- every line that says something else than before, or goes, is shown first; if they don't all fit in
  one message, the rest stay as they are and the answer says so. Joined entries that keep every
  word are done anyway, and named by their day if there is no room for them
- an entry the model doesn't mention stays; one it makes up, or uses twice, is not used
- times, reminders, notes below an entry and what kind it is come from the old entries

Titles can be from somebody else's document. The worst one can do here is a wrong proposal, which
the family sees.
"""

import logging
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from homebrain_contracts import InboundMessage

from . import changes, dates
from .dates import IDEA, OPEN, TAKEN, DateSet, Saved, count, fmt, parse_line
from .gateway_client import Gateway
from .llm import Llm, LlmError
from .people import to_display
from .settings import Settings
from .understand import NewEntry, Rework, rework, which

log = logging.getLogger(__name__)

# In the short command "merge dates A into B", what sounds like more than two names.
MORE = re.compile(r"\b(?:same|join|combine|gleiche[nmrs]?|zusammenfassen)\b", re.IGNORECASE)
# How much of the question the new lines may take. The rest of it is short.
MAX_SHOWN = 1600
MAX_DAYS = 8
# A joined entry can be longer than one from a document.
MAX_TITLE = 500
MAX_ENTRIES = 120
MAX_AHEAD = timedelta(days=550)
NOT_WORKED_OUT = "I could not work out what should happen to the single entries, so they all stay."
PART = ("I could not do everything you asked with the entries. What I would do is only what you "
        "see here.")
KINDS = ("Where the old ones were of different kinds, the new one is important (no sign) if one of "
         f"them was, or else an open deadline ({OPEN}).")
WAITING = ("The dates I showed you before are not saved yet. Tell me which set to add them to, if "
           "you want to keep them.")


@dataclass
class _Result:
    text: str
    # The new entries and the ones that go, as the family sees them.
    shown: list[str] = field(default_factory=list)
    out: list[str] = field(default_factory=list)
    # How many changes would not fit in the question.
    left: int = 0
    # Joined entries that keep every word and are not in `shown`: the day, and how many they were.
    joined: list[tuple[date, int]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def lines(self) -> list[str]:
        return [*self.shown, *(["Left out:", *self.out] if self.out else [])]


def _show(d: Saved) -> str:
    when = fmt(d.day) + (f" to {fmt(d.last)}" if d.last > d.day else "")
    if d.at:
        when += f" {d.at:%H:%M}" + (f"–{d.until:%H:%M}" if d.until else "")
    remind = ", ".join(f"{r:%a %d %b %H:%M}" for r in d.reminders)
    return f"{d.sign} {when}: {d.title}".strip() + (
        f" (reminder: {remind})" if remind and d.sign != TAKEN else "")


def _when(d: Saved) -> tuple:
    return d.day, d.last, d.at, d.until


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def _join(old: list[Saved]) -> str:
    """The texts of these entries as one, with what they all start with ("Deadline: ") once."""
    titles = list({d.title.casefold(): d.title for d in old}.values())
    start = titles[0].partition(": ")[0] + ": "
    if len(titles) > 1 and all(t.casefold().startswith(start.casefold()) for t in titles):
        return start + "; ".join(t[len(start):] for t in titles)
    return "; ".join(titles)


def _title(c: NewEntry, old: list[Saved], reword: bool) -> str:
    whole = _join(old)
    title = dates.clean(c.text, MAX_TITLE) if c.text else whole
    if len(old) > 1 and not reword and _words(whole) - _words(title):
        return whole  # nobody asked to lose any of it
    return title


def _new(c: NewEntry, old: list[Saved], now: datetime, reword: bool) -> Saved | None:
    """The new entry, or None if it can't be used."""
    title = _title(c, old, reword)
    base, keep = old[0], old
    if c.date:
        try:
            day = date.fromisoformat(c.date)
        except ValueError:
            return None
        base = next((d for d in old if d.day == day), base)
        if day != base.day:
            if not now.date() <= day <= now.date() + MAX_AHEAD:
                return None
            moved = day - base.day
            # On another day, only the reminders of the entry it comes from make sense.
            base = replace(base, day=day, last=base.last + moved,
                           reminders=tuple(at for r in base.reminders
                                           if (at := r + moved) > now.replace(tzinfo=None)))
            keep = [base]
    signs = {d.sign for d in old}
    sign = next(s for s in ("", OPEN, IDEA, TAKEN) if s in signs)
    reminders = base.reminders if len(old) == 1 else tuple(sorted(
        {r for d in keep for r in d.reminders if r > now.replace(tzinfo=None)}))
    new = replace(base, title=title, sign=sign, reminders=reminders)
    back = parse_line(new.line, base.group)
    return new if title and back and (back.title, back.day) == (new.title, new.day) else None


def _seen(old: list[Saved], new: Saved) -> bool:
    """Whether the new line shows everything that the old ones said."""
    text = new.title.casefold()
    if len(old) > 1:
        return all(_when(d) == _when(new) for d in old) and (
            {w for d in old for w in _words(d.title)} == _words(text))
    return all(_when(d) == _when(new) and all(
        p in text for p in d.title.casefold().split(": ", 1)) for d in old)


class _Page:
    """The rows of a page while entries change. Numbers of rows stay."""

    def __init__(self, text: str) -> None:
        self.rows: list[str | None] = list(text.split("\n"))

    def below(self, i: int) -> list[str]:
        """The notes below an entry."""
        end = i + 1
        while end < len(self.rows) and (row := self.rows[end]) and row.strip() and (
                row[0].isspace() and not parse_line(row, "")):
            end += 1
        return [r for r in self.rows[i + 1:end] if r is not None]

    def take(self, i: int) -> list[str]:
        """Remove an entry; returns the notes below it."""
        below = self.below(i)
        self.rows[i:i + 1 + len(below)] = [None] * (1 + len(below))
        return below

    @property
    def text(self) -> str:
        return "\n".join(r for r in self.rows if r is not None)


def join_days(text: str, now: datetime) -> tuple[str, int, list[date], list[date]]:
    """The page with one entry for all that are on the same day at the same time, every word and
    note kept. Also: how many entries were joined, and the days that still have several, because
    of other times or because only some are on the todo list; and the days where entries of
    different kinds became one (KINDS)."""
    page = _Page(dates.flat(text))
    groups: dict[tuple, list[tuple[int, Saved]]] = {}
    for i, row in enumerate(page.rows):
        if row and (d := parse_line(row, "")):
            groups.setdefault((*_when(d), d.sign == TAKEN), []).append((i, d))
    joined = 0
    mixed: list[date] = []
    for group in groups.values():
        old = [d for _, d in group]
        if len(group) < 2 or not (new := _new(NewEntry(old=[1]), old, now, False)):
            continue
        below = [b for i, _ in group for b in page.take(i)]
        page.rows[group[0][0]] = "\n".join([new.line, *dict.fromkeys(below)])
        joined += len(group)
        if len({d.sign for d in old}) > 1:
            mixed.append(new.day)
    days = [when[0] for when in groups]
    return page.text, joined, sorted({d for d in days if days.count(d) > 1}), mixed


def _carry_out(plan: Rework, text: str, listed: list[tuple[int, Saved]], settings: Settings,
               now: datetime, merge: bool = False) -> _Result:
    page = _Page(text)
    todo: list[tuple[list[int], Saved, str, bool]] = []
    res = _Result(text)
    used: set[int] = set()
    size, partly, kinds, on_list = 0, not plan.complete, False, False
    apart: list[date] = []
    kept_texts = False

    def fits(shown: str) -> bool:
        nonlocal size
        more = len(to_display(shown, settings.people)) + 1
        if size + more > MAX_SHOWN:
            return False
        size += more
        return True

    for c in plan.entries:
        numbers = sorted(set(c.old))
        if not numbers or used & set(numbers) or not all(1 <= n <= len(listed) for n in numbers):
            partly = True
            continue
        old = [listed[n - 1][1] for n in numbers]
        if merge and len(old) == 1 and not plan.reword and c.text:
            if dates.clean(c.text, MAX_TITLE) != old[0].title:
                kept_texts = True
            c = c.model_copy(update={"text": ""})  # they asked for no other texts
        if len({d.sign == TAKEN for d in old}) > 1:
            apart.append(old[0].day)
            continue
        new = _new(c, old, now, plan.reword)
        if not new:
            partly = True
            continue
        used |= set(numbers)
        if len(old) == 1 and new == old[0]:
            continue
        seen = _seen(old, new)
        shown = f"• {_show(new)}"
        if not seen:
            shown += f"\n  instead of: {' | '.join(_show(d) for d in old)}"
        todo.append((numbers, new, shown, seen and len(old) > 1))
    # What needs a look gets the room first.
    fit = {id(t) for t in sorted(todo, key=lambda t: t[3]) if fits(t[2])}
    for t in todo:
        numbers, new, shown, keeps_all = t
        old = [listed[n - 1][1] for n in numbers]
        if id(t) in fit:
            res.shown.append(shown)
        elif keeps_all:
            res.joined.append((new.day, len(old)))
        else:
            res.left += 1
            continue
        below = [b for n in numbers for b in page.take(listed[n - 1][0])]
        page.rows[listed[numbers[0] - 1][0]] = "\n".join([new.line, *dict.fromkeys(below)])
        kinds = kinds or len({d.sign for d in old}) > 1
        on_list = on_list or new.sign == TAKEN
    for n in dict.fromkeys(plan.leave_out):
        if n in used or not 1 <= n <= len(listed):
            partly = True
            continue
        used.add(n)
        i, d = listed[n - 1]
        shown = "\n".join([f"• {_show(d)}", *(f"  {b.strip()}" for b in page.below(i))])
        if fits(shown):
            page.take(i)
            res.out.append(shown)
            on_list = on_list or d.sign == TAKEN
        else:
            res.left += 1
    if res.joined:
        days = [f"{fmt(day)} ({n})" for day, n in res.joined]
        res.notes.append(
            "Joined in the same way, with every word kept: " + ", ".join(days[:MAX_DAYS])
            + (f" and {len(days) - MAX_DAYS} more" if len(days) > MAX_DAYS else "") + ".")
    if apart:
        res.notes.append(f"I keep entries on {', '.join(map(fmt, sorted(set(apart))))} apart, "
                         f"because only some of them are on the todo list ({TAKEN}).")
    if kinds:
        res.notes.append(KINDS)
    if on_list:
        res.notes.append(f"The todos for the ones with {TAKEN} stay as they are.")
    if res.left:
        res.notes.append(f"{count(res.left, 'more change does', 'more changes do')} not fit in "
                         "this message, so those entries stay for now. After your \"yes\", ask me "
                         "again for the rest.")
    if kept_texts:
        res.notes.append("I keep the texts of single entries as they are. If you want other ones, "
                         "tell me which.")
    if partly:
        res.notes.append(PART)
    res.text = page.text
    return res


async def _work_out(words: str, text: str, names: dict[tuple, str], group: str, llm: Llm,
                    settings: Settings, now: datetime, merge: bool = False) -> _Result:
    """What becomes of the entries on this page. `names`: which set an entry is from."""
    listed = sorted(((i, d) for i, row in enumerate(text.split("\n"))
                     if (d := parse_line(row, group)) and d.last >= now.date()),
                    key=lambda e: (e[1].day, e[1].at is not None, e[1].at or 0, e[0]))
    if not listed:
        return _Result(text)
    if len(listed) > MAX_ENTRIES:
        return _Result(text, notes=[f"With {len(listed)} entries to come I can't change single "
                                    "ones in one go."])
    try:
        plan = await rework(words, [
            f"{_show(replace(d, reminders=()))} [{names.get(dates.exactly(d), group)}]"
            for _, d in listed], llm, now)
    except LlmError:
        log.warning("no usable proposal for the entries of a set")
        return _Result(text, notes=[NOT_WORKED_OUT])
    return _carry_out(plan, text, listed, settings, now, merge)


async def said(words: str, msg: InboundMessage, gw: Gateway, llm: Llm, settings: Settings,
               now: datetime, merge: bool) -> tuple[str, changes.Change | None]:
    """Merging two sets, or changing the entries of one, or both, in free wording: what to say,
    and the change to ask about. The first set they name goes into the second."""
    sets = [s for s in await dates.load(gw, settings) if s.dates]
    if not sets:
        return dates.known(sets), None
    found = [sets[n - 1] for n in dict.fromkeys(await which(words, [s.name for s in sets], llm))]
    if len(found) > 2:
        return "Please name at most two sets at a time.", None
    if len(found) == 2:
        return await _merge(words, found[0], found[1], msg, llm, settings, now)
    if not found:
        return f"Which {'two sets' if merge else 'set'} do you mean? {dates.known(sets)}", None
    if merge:
        return (f"Which set should I merge with {found[0].name}? {dates.known(sets)} To change "
                f'only this one, say "change the entries in {found[0].name}: …".'), None
    return await _change(words, found[0], llm, settings, now)


async def _merge(words: str, source: DateSet, target: DateSet, msg: InboundMessage, llm: Llm,
                 settings: Settings, now: datetime) -> tuple[str, changes.Change | None]:
    plain, change = dates.merging(source, target, msg, now)
    if not change:
        return plain, None
    page = change.pages[0]
    names = {dates.exactly(d): s.name for s in (source, target) for d in s.dates}
    res = await _work_out(words, page.after, names, target.name, llm, settings, now, True)
    if not res.lines:
        rows = plain.split("\n")
        return "\n".join([*rows[:-1], *res.notes, rows[-1]]), change
    total = len(dates.parse_page(target.page, res.text).dates)
    short, _ = dates.merging(source, target, msg, now, alike=False)
    return "\n".join([
        short.removesuffix(changes.SHALL_I).rstrip(),
        f"Then I change these, which leaves {count(total)}:", *res.lines, *res.notes,
        changes.SHALL_I]), change.model_copy(update={
            "pages": [page.model_copy(update={"after": res.text}), *change.pages[1:]],
            "reworked": True,
            "done": f"Done. {target.where} now has {count(total)}, and {source.name} is empty. "
                    f'"undo" takes it back for {changes.UNDO_MINUTES} minutes.'})


async def _change(words: str, here: DateSet, llm: Llm, settings: Settings, now: datetime
                  ) -> tuple[str, changes.Change | None]:
    res = await _work_out(words, dates.flat(here.text), {}, here.name, llm, settings, now)
    if not res.lines:
        return "\n".join([f"I found nothing to change in {here.name}.", *res.notes]), None
    total = len(dates.parse_page(here.page, res.text).dates)
    return "\n".join([
        f"I would change {here.name}, from {count(len(here.dates))} to {total}:", *res.lines,
        *res.notes, changes.SHALL_I]), changes.Change(
            t=now.timestamp(), reworked=True, message=f"Change dates: {here.name}"[:100],
            pages=[changes.Page(page=here.page, before=here.text, after=res.text)],
            done=f'Done. {here.where} now has {count(total)}. "undo" takes it back.')
