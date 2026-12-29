"""Changing what the brain has saved, in a family member's own words: a date, todo, reminder, note
or fact.

Code lists the entries that could be meant; a narrow model call (`understand.entry_change`) says
which ones by number, and what is new about them. Code checks that, works out the changed lines
and never touches another one. Ticking off, a reminder and important or optional are done at once
if the words clearly name one entry; everything else is shown first.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from difflib import SequenceMatcher

from homebrain_contracts import InboundMessage

from . import changes, dates, people
from . import todos as todo_mod
from .gateway_client import Gateway
from .llm import Llm
from .settings import Settings
from .understand import EntryChange, entry_change

# The model picks from this many at most: those that share the most words with the message.
MAX_ENTRIES = 40
MAX_NOTES = 30
# So all of them fit into the question.
MAX_CHANGED = 12
MAX_TEXT = 120
# A date can still be corrected for a while after it has passed.
PAST = timedelta(days=14)
MAX_AHEAD = timedelta(days=2 * 366)

WHICH = ("I'm not sure which entry you mean, or what should change. Please name it as it is "
         "saved, for example \"move the ski camp to 14 March\". I can change only what I saved "
         "myself, not calendars or your own wikis.")
NOT_TODO = "That is a date, not a todo, so I can't tick it off. I can remove it."
NO_KIND = "Only dates can be important or optional, not {what}."
TODO_REMINDERS = ("A todo with a last day needs no reminder: I post it a week before and the "
                  "evening before.")
WHEN = "When? Please say it with the day, for example \"remind us on Friday to …\"."
NEW_TEXT = "Please say the whole new text in the same message."

Row = tuple[str, int]


@dataclass
class Entry:
    kind: str  # date | todo | reminder | note | fact
    # As the model and the family see it.
    text: str
    # What it can be called.
    names: str
    # Where it is: the page and the number of its first line. A date can be in several sets.
    rows: list[Row]
    saved: dates.Saved | None = None
    todo: todo_mod.Todo | None = None


@dataclass
class Book:
    """The pages, and the entries on them."""

    texts: dict[str, str] = field(default_factory=dict)
    entries: list[Entry] = field(default_factory=list)
    sets: list[dates.DateSet] = field(default_factory=list)


_KINDS = {"date": "date termin", "todo": "todo aufgabe", "reminder": "reminder erinnerung",
          "note": "note notiz", "fact": "fact"}


def _day(day: date) -> str:
    return day.strftime("%a %d %b %Y")


def show_date(d: dates.Saved) -> str:
    when = _day(d.day) + (f" to {_day(d.last)}" if d.last > d.day else "")
    if d.at:
        when += f" {d.at:%H:%M}" + (f"–{d.until:%H:%M}" if d.until else "")
    return f"{d.sign} {when}: {d.title}".strip()


def _show_todo(t: todo_mod.Todo, kind: str) -> str:
    when = (_day(t.due) if t.due else "") + (f" {t.at:%H:%M}" if t.at else "")
    if kind == "reminder":
        return f"reminder: {when} {t.text}"
    return f"todo: {t.text}" + (f", until {when}" if when else "")


async def load(gw: Gateway, settings: Settings, now: datetime) -> Book:
    book = Book(sets=await dates.load(gw, settings))
    same: dict[tuple, Entry] = {}
    for s in book.sets:
        book.texts[s.page] = s.text
        for i, row in enumerate(s.text.split("\n")):
            d = dates.parse_line(row, s.name)
            if not d or d.last < now.date() - PAST:
                continue
            if there := same.get(dates.exactly(d)):
                there.rows.append((s.page, i))
                assert there.saved
                there.saved = replace(there.saved, quiet=there.saved.quiet and s.quiet)
                continue
            d = replace(d, quiet=s.quiet)
            words = "deadline frist" if d.sign in {dates.OPEN, dates.TAKEN} else ""
            same[dates.exactly(d)] = Entry("date", f"{show_date(d)} [{s.name}]",
                                           f"{d.title} {s.name} {words}", [(s.page, i)], d)
    book.entries += sorted(same.values(), key=lambda e: e.saved.day if e.saved else date.max)
    for page in settings.reminder_sources:
        text = book.texts[page] = await gw.wiki_page(page) or ""
        kind = "reminder" if page == settings.reminders_page else "todo"
        rows = text.split("\n")
        for t in todo_mod.parse(page, text):
            if not t.done and t.line in rows:
                book.entries.append(Entry(kind, _show_todo(t, kind), t.text,
                                          [(page, rows.index(t.line))], todo=t))
    for page, kind in ((settings.notes_page, "note"), (settings.conventions_page, "fact")):
        text = book.texts[page] = await gw.wiki_page(page) or ""
        found = [(i, _content(row, kind)[1]) for i, row in enumerate(text.split("\n"))
                 if row.startswith("- ")]
        book.entries += [Entry(kind, f"{kind}: {t[:MAX_TEXT]}", t, [(page, i)])
                         for i, t in found[-MAX_NOTES:]]
    return book


# --- which one ---------------------------------------------------------------------------------


_FILL = set("the and for our please bitte der die das den dem des und ist sind ein eine einen auf "
            "aus uns mir mich that this was with not from can could you kannst du important "
            "wichtig optional remind erinnere erinner remove delete lösche change move make mach "
            "set done erledigt take out date termin only nur nicht".split())


def _alike(a: str, b: str) -> bool:
    if a == b:
        return True
    # "ski" and "Skilager", "Frist" and "Anmeldefrist"
    if a.startswith(b) or b.startswith(a) or (min(len(a), len(b)) >= 4 and (a in b or b in a)):
        return True
    return (min(len(a), len(b)) >= 5 and a[0] == b[0] and abs(len(a) - len(b)) <= 2
            and SequenceMatcher(None, a, b).ratio() >= 0.85)


def _score(words: str, e: Entry) -> int:
    """How many words of the message are in the entry's name, typos included."""
    names = set(re.findall(r"\w+", f"{e.names} {_KINDS[e.kind]}".casefold()))
    asked = {w for w in re.findall(r"\w+", words.casefold()) if len(w) >= 3 and w not in _FILL}
    return sum(any(_alike(w, n) for n in names if len(n) >= 3) for w in asked)


def likely(words: str, entries: Sequence[Entry]) -> list[Entry]:
    if len(entries) <= MAX_ENTRIES:
        return list(entries)
    best = sorted(range(len(entries)), key=lambda i: -_score(words, entries[i]))[:MAX_ENTRIES]
    return [entries[i] for i in sorted(best)]


def named(words: str, chosen: Entry, entries: Sequence[Entry]) -> bool:
    """Whether the message clearly names this entry and no other."""
    mine = _score(words, chosen)
    return mine > 0 and all(_score(words, e) < mine for e in entries if e is not chosen)


# --- the new lines -----------------------------------------------------------------------------


class Impossible(Exception):
    """What to tell the family instead of changing something."""


_NOTE = re.compile(r"^- \d{4}-\d{2}-\d{2} \d{2}:\d{2} · [^:]+: ")
_FACT_END = re.compile(r" \([^()]*, \d{4}-\d{2}-\d{2}\)\s*$")


def _content(row: str, kind: str) -> tuple[str, str, str]:
    """What is before the text, the text, and what is after it."""
    start = m[0] if kind == "note" and (m := _NOTE.match(row)) else "- "
    end = m[0] if kind == "fact" and (m := _FACT_END.search(row)) else ""
    return start, row[len(start):len(row) - len(end)].strip(), end


def _new_day(c: EntryChange, now: datetime) -> date | None:
    if not c.date:
        return None
    try:
        day = date.fromisoformat(c.date)
    except ValueError as exc:
        raise Impossible("I could not read that date.") from exc
    if day < now.date():
        raise Impossible(f"{_day(day)} has passed, so I changed nothing.")
    if day > now.date() + MAX_AHEAD:
        raise Impossible(f"{_day(day)} is too far away, so I changed nothing.")
    return day


def _new_time(c: EntryChange) -> time | None:
    try:
        return time.fromisoformat(c.time.zfill(5)) if c.time else None
    except ValueError as exc:
        raise Impossible("I could not read that time.") from exc


# How the brain names a deadline when it reads a document. The ones saved before deadlines had a
# sign of their own can only be told by it.
_DEADLINE = re.compile(r"[^:]*(?:\b(?:anmelde(?:schluss|frist)|deadline|frist)\b[^:]*|"
                       r"\bregistration\s*)(?::|$)", re.IGNORECASE)
IS_IMPORTANT = "No sign in front means important: the brief shows it on its day."


def _is_deadline(d: dates.Saved) -> bool:
    return d.sign in {dates.OPEN, dates.TAKEN} or bool(_DEADLINE.match(d.title))


def _date(d: dates.Saved, c: EntryChange, settings: Settings, now: datetime) -> dates.Saved:
    new = d
    if day := _new_day(c, now):
        moved = day - d.day
        shifted = [r + moved for r in d.reminders]
        new = replace(new, day=day, last=d.last + moved, reminders=tuple(
            r for r in shifted if r > now.replace(tzinfo=None)))
    if (at := _new_time(c)) is not None:
        until = None
        if d.at and d.until:
            end = datetime.combine(new.day, at) + (
                datetime.combine(new.day, d.until) - datetime.combine(new.day, d.at))
            until = end.time() if end.date() == new.day and end.time() > at else None
        new = replace(new, at=at, until=until)
    if c.title:
        if not (title := dates.clean(c.title)):
            raise Impossible(NEW_TEXT)
        new = replace(new, title=title)
    if c.kind in {"important", "want"}:
        new = replace(new, sign=dates.TAKEN if _is_deadline(d) else "")
    elif c.kind == "optional":
        if d.sign == dates.TAKEN:
            raise Impossible(f'"{d.title}" is on the todo list. "drop <name>" takes it off.')
        new = replace(new, sign="" if d.quiet else dates.IDEA)
    if c.remind is False:
        new = replace(new, reminders=())
    elif c.remind or c.days_before is not None:
        if new.sign != dates.TAKEN:  # the todo is posted anyway
            when = dates.remind_at(new.day, now, settings, c.days_before)
            if not when:
                raise Impossible("The time for that reminder has passed, so I changed nothing.")
            new = replace(new, reminders=when)
    return new


def _todo(t: todo_mod.Todo, kind: str, c: EntryChange, settings: Settings, now: datetime) -> str:
    """The new line of a todo or reminder."""
    if c.kind and not (c.date or c.time or c.title or c.remind):
        raise Impossible(NO_KIND.format(what=f"{kind}s"))
    day, at = _new_day(c, now), _new_time(c)
    if not (day or at is not None or c.title):
        raise Impossible(TODO_REMINDERS if kind == "todo" and t.due else WHEN)
    line = t.line
    if c.title:
        title = people.to_wiki(todo_mod.one_line(todo_mod.AT.sub("", todo_mod.DUE.sub(
            "", c.title)), 200), settings.people).strip()
        if not title:
            raise Impossible(NEW_TEXT)
        start = re.match(r"^\s*[-*]\s+\[ \]\s+", line)
        assert start
        by = re.search(r" \([^()]*\)$", t.text)  # who asked for it, or where it is from
        line = (f"{start[0]}{title}{by[0] if by else ''}"
                + (f" due: {t.due.isoformat()}" if t.due else "")
                + (f" at: {t.at:%H:%M}" if t.at else ""))
    if day:
        line = (todo_mod.DUE.sub(f"due: {day.isoformat()}", line, count=1) if t.due
                else f"{line.rstrip()} due: {day.isoformat()}"
                + (f" at: {t.at:%H:%M}" if t.at and not todo_mod.AT.search(line) else ""))
    if at is not None:
        if not (day or t.due):
            raise Impossible(WHEN)
        line = (todo_mod.AT.sub(f"at: {at:%H:%M}", line, count=1) if t.at else
                todo_mod.DUE.sub(lambda m: f"{m[0]} at: {at:%H:%M}", line, count=1))
    new = todo_mod.parse(t.page, line)[0]
    when = new.at or (settings.reminder_time if kind == "reminder" else time(23, 59))
    if new.due and datetime.combine(new.due, when, settings.tz) <= now:
        raise Impossible("That time has passed, so I changed nothing.")
    return line


class _Pages:
    """The pages while lines change. Numbers of lines stay as they were loaded."""

    def __init__(self, book: Book) -> None:
        self.before = book.texts
        self.rows: dict[str, list[str | None]] = {}

    def of(self, page: str) -> list[str | None]:
        return self.rows.setdefault(page, list(self.before[page].split("\n")))

    def remove(self, page: str, i: int) -> list[str]:
        """Also takes the indented lines below, which belong to the entry."""
        rows = self.of(page)
        end = i + 1
        while end < len(rows) and (row := rows[end]) and row.strip() and row[0].isspace():
            end += 1
        gone = [r for r in rows[i:end] if r is not None]
        rows[i:end] = [None] * (end - i)
        return gone

    def text(self, page: str) -> str:
        return "\n".join(r for r in self.of(page) if r is not None)

    def changed(self) -> list[changes.Page]:
        return [changes.Page(page=p, before=self.before[p], after=after)
                for p in self.rows if (after := self.text(p)) != self.before[p]]


def _work_out(c: EntryChange, chosen: list[Entry], book: Book, msg: InboundMessage,
              settings: Settings, now: datetime) -> tuple[list[str], list[str], list[changes.Page]]:
    """(what changes, line by line; what else to say; the pages)"""
    pages = _Pages(book)
    shown: list[str] = []
    notes: list[str] = []
    todos: list[str] = []
    to_important: list[tuple[dates.Saved, list[str]]] = []
    for e in chosen:
        # In full, also where the model saw only the start of it.
        plain = f"{e.kind}: {e.names}" if e.kind in {"note", "fact"} else e.text
        if c.op == "remove":
            gone: list[str] = []  # the notes below it, from every page it is on
            for page, i in e.rows:
                if e.todo:
                    pages.of(page)[i] = f"{e.todo.line.replace('[ ]', '[x]', 1)} → cancelled"
                else:
                    gone += [f"  {b.strip()}" for b in pages.remove(page, i)[1:]]
            shown += [f"• {plain}", *dict.fromkeys(gone)]
            if e.saved and e.saved.sign == dates.TAKEN:
                notes.append("It is on the todo list too, and stays there.")
        elif c.op == "done":
            if not e.todo:
                raise Impossible(NOT_TODO if e.saved else NO_DONE)
            for page, i in e.rows:
                pages.of(page)[i] = e.todo.line.replace("[ ]", "[x]", 1)
            shown.append(f"• {plain}")
        elif e.saved:
            d = e.saved
            new = _date(d, c, settings, now)
            move = d.quiet and c.kind in {"important", "want"} and new.sign != dates.TAKEN
            if new == d and not move:
                notes.append(f"{show_date(d)} is like that already.")
                if c.kind in {"important", "want"} and not d.sign:
                    notes.append(IS_IMPORTANT)
                continue
            below: list[str] = []
            for page, i in e.rows:
                if move:
                    below += [b for b in pages.remove(page, i)[1:] if b not in below]
                else:
                    pages.of(page)[i] = new.line
            if move:
                to_important.append((new, below))
            if new.sign == dates.TAKEN and d.sign != dates.TAKEN:
                if any(t.due in {d.day, new.day} and d.title.casefold() in t.text.casefold()
                       for e2 in book.entries if (t := e2.todo)):
                    notes.append(f"{d.title}: the todo list has it already.")
                else:
                    todos.append(dates.todo_line(new.title, new.day, new.at, d.group))
                    notes.append(f"{dates.TAKEN} means: it goes on the todo list. I post it a week "
                                 "before and the evening before.")
            elif new.sign == dates.TAKEN and (new.day, new.at, new.title) != (
                    d.day, d.at, d.title):
                notes.append("The todo for it stays as it is.")
            elif c.kind == "optional":
                notes.append("The brief leaves it out from now on.")
            elif c.kind and (d.quiet or d.sign == dates.IDEA):
                notes.append("The brief shows it from now on.")
            elif c.kind and not new.sign:
                notes.append(f"Important already. {IS_IMPORTANT}")
            # The todo is posted instead of these.
            remind = "" if new.sign == dates.TAKEN else ", ".join(
                f"{r:%a %d %b %H:%M}" for r in new.reminders)
            after = show_date(new) + (f" (reminder: {remind})" if remind else "")
            if d.reminders and not remind and new.sign != dates.TAKEN:
                after += " (no reminder)"
            shown.append(f"• {show_date(d)} → {after}")
        elif e.todo:
            page, i = e.rows[0]
            line = _todo(e.todo, e.kind, c, settings, now)
            pages.of(page)[i] = line
            shown.append(f"• {plain} → {_show_todo(todo_mod.parse(page, line)[0], e.kind)}")
        else:
            if not c.title:
                raise Impossible(NEW_TEXT)
            page, i = e.rows[0]
            row = pages.of(page)[i] or ""
            start, _, end = _content(row, e.kind)
            new_text = people.to_wiki(todo_mod.one_line(c.title), settings.people)
            gone = [f"  {b.strip()}" for b in pages.remove(page, i)[1:]]
            pages.of(page)[i] = f"{start}{new_text}{end}"
            shown += [f"• {plain}", *gone, f"→ {new_text}"] if gone else [f"• {plain} → {new_text}"]
    if todos:
        page = settings.todo_pages[0]
        text = pages.text(page)
        for line in todos:
            text = changes.with_line(text, line)
        pages.rows[page] = list(text.split("\n"))
    out = pages.changed()
    if to_important:
        target = dates.added_page(
            dates.IMPORTANT, [d for d, _ in to_important], msg.sender,
            [dates.parse_page(s.page, pages.text(s.page)) for s in book.sets],
            settings, now.date())
        for d, below in to_important:
            target.after = _with_notes(target.after, d, below)
        out = changes.joined([*out, target])
        # It is written first: until the end, a date is there twice rather than missing.
        out.sort(key=lambda p: p.page != target.page)
    return shown, list(dict.fromkeys(notes)), out


def _with_notes(text: str, d: dates.Saved, below: list[str]) -> str:
    """The page with these indented lines below this date, unless they are there already."""
    rows = text.split("\n")
    same = dates.same_date(d)
    at = next(i for i, row in enumerate(rows)
              if (there := dates.parse_line(row, "")) and dates.same_date(there) == same)
    end = at + 1
    while end < len(rows) and rows[end].strip() and rows[end][0].isspace():
        end += 1
    rows[end:end] = [b for b in below if b not in rows[at + 1:end]]
    return "\n".join(rows)


NO_DONE = "Only todos and reminders can be ticked off."
_SAY = {"remove": ("I would remove:", "Removed:"), "done": ("I would tick off:", "Ticked off:"),
        "change": ("I would change:", "Changed:"), "move": ("I would change:", "Changed:")}


async def change(words: str, msg: InboundMessage, gw: Gateway, llm: Llm, settings: Settings,
                 now: datetime) -> tuple[str, changes.Change | None, bool]:
    """What to say, the change if there is one, and whether it needs no yes."""
    book = await load(gw, settings, now)
    listed = likely(words, book.entries)
    if not listed:
        return "I have saved nothing yet that I could change.", None, False
    c = await entry_change(words, [e.text for e in listed], llm, now)
    if c.op == "unclear":
        return WHICH, None, False
    chosen = [listed[n - 1] for n in dict.fromkeys(c.numbers)]
    if len(chosen) > MAX_CHANGED:
        return (f"That fits {len(chosen)} entries. Please name fewer at a time, at most "
                f"{MAX_CHANGED}."), None, False
    if c.title and len(chosen) > 1:
        return "Please rename one at a time.", None, False
    try:
        shown, notes, pages = _work_out(c, chosen, book, msg, settings, now)
    except Impossible as exc:
        return str(exc), None, False
    if not pages:
        return "\n".join(notes) or WHICH, None, False
    ask, done = _SAY[c.op]
    # New values and removing are always shown first: the model can misread them.
    sure = (c.op != "remove" and not (c.date or c.time or c.title) and len(chosen) == 1
            and named(words, chosen[0], book.entries))
    return "\n".join([ask, *shown, *notes, changes.SHALL_I]), changes.Change(
        t=now.timestamp(), pages=pages, message=f"{done} {chosen[0].text}"[:100],
        done="\n".join([done, *shown, *notes, '"undo" takes it back.'])), sure
