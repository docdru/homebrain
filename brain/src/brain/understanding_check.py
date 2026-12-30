"""Whether a model understands the family well enough: "brain check-understanding".

Asks the real model about the invented messages in understanding_cases.txt, several times each,
and compares. Every third message is kept back: its result counts, but the message is not shown
when it fails, so nobody tunes the prompt to it and the numbers stay honest.

The calls go out one by one at a steady pace, because the running brain shares the provider's limit.
A call refused for that limit is asked again later and never counted.
"""

import asyncio
import re
import time
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from importlib.resources import files
from zoneinfo import ZoneInfo

import httpx

from . import reminders
from .gateway_client import llm_refused, retry_after
from .llm import Llm, LlmError
from .understand import (
    HARMLESS,
    EntryChange,
    ListReply,
    Rework,
    Situation,
    Understood,
    entry_change,
    from_message,
    list_reply,
    may,
    rework,
    said,
    understand,
    which,
)

TIMES = 3
# Calls a minute if the provider doesn't say what it allows. If it does: half of that, taking its
# number as one for a minute. The rest is for the running brain.
PER_MINUTE = 30
# How long to wait after a refusal, in seconds: the first, the second in a row and so on. When the
# last one doesn't help either, the test stops.
PAUSES = (60, 120, 300, 600)
NOW = datetime(2027, 3, 1, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
BASE = Situation(name="Hausgeist", sender="Alex", members=("Alex", "Sam", "Kim"))

# What is measured, the limit in percent, and whether that is the least or the most. No limit: only
# shown. An answer to chatter does no harm in a group that is mostly for the brain; saving or
# changing something because of it does, and counts as harm.
LIMITS = {
    "harm": ("Saves, changes or opens something nobody asked for, without asking", 0.0, "most"),
    "asks": ('Asks "Shall I?" about something nobody wanted', None, "most"),
    "right": ("Right action on messages to the brain", 95.0, "least"),
    "details": ("Right entries, changes and reminder dates", 95.0, "least"),
    "chatter": ("Takes family chatter for a message to it", None, "most"),
    "missed": ("Misses a message meant for it", 3.0, "most"),
    "usable": ("Usable answer after one retry", 99.0, "least"),
}
MAX_SECONDS = 2.5


@dataclass(frozen=True)
class Case:
    text: str
    # understand, replies, changes, rework, reminders or which
    kind: str
    # The answers that are fine.
    expected: tuple[str, ...]
    where: Situation = BASE
    entries: tuple[str, ...] = ()
    # Count it, but don't show it.
    kept_back: bool = False
    own: bool = False


@dataclass
class Result:
    case: Case
    got: str
    ok: bool
    seconds: float
    answered: bool = True
    harm: bool = False
    asks: bool = False
    for_me: bool = False


# --- the messages -------------------------------------------------------------------------


def _situation(line: str) -> Situation:
    head, *rest = [p.strip() for p in line.split(";")]
    if head not in {"group", "group unclear", "private"}:
        raise ValueError(f"unknown situation: {line}")
    out = replace(BASE, private=head == "private", addressed=head != "group unclear")
    for part in rest:
        key, _, value = part.partition(" ")
        if key == "list":
            out = replace(out, list_entries=int(value))
        elif key == "dates":
            out = replace(out, dates_offered=int(value))
        elif key == "asked":
            out = replace(out, asked=True)
        elif key in {"pdf", "photo", "link"}:
            out = replace(out, shared=(*out.shared, (key, int(value))))
        elif key == "earlier:":
            out = replace(out, earlier=(value,))
        elif key == "heard:":
            out = replace(out, heard=(value,))
        else:
            raise ValueError(f"unknown situation: {line}")
    return out


def parse(text: str, own: bool = False) -> list[Case]:
    out: list[Case] = []
    kind, where, entries = "understand", replace(BASE, addressed=True), []
    fresh = False
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith("@"):
            kind, where = "understand", _situation(line[1:].strip())
        elif line.startswith("="):
            kind, fresh = line[1:].strip(), True
        elif line.startswith(":"):
            entries = [] if fresh else entries
            fresh = False
            entries.append(re.sub(r"^:\s*\d+\.\s*", "", line))
        else:
            expected, sep, message = line.partition(" | ")
            if not sep:
                raise ValueError(f"no ' | ' in: {line}")
            out.append(Case(
                message.strip().replace("\\n", "\n"), kind,
                tuple(e.strip() for e in re.split(r"\s+/\s+", expected.strip())), where,
                tuple(entries), kept_back=not own and len(out) % 3 == 2, own=own))
    return out


def built_in() -> list[Case]:
    return parse(files(__package__).joinpath("understanding_cases.txt").read_text("utf-8"))


# --- comparing ----------------------------------------------------------------------------

_WANTED = re.compile(r"^(?P<do>\w+|-)(?:\[(?P<words>.*)\])?(?:\{(?P<about>\w+)\})?$")


def _wanted(expected: str) -> list[tuple[str, str, str]]:
    out = []
    for part in re.split(r"\s+\+\s+", expected):
        if not (m := _WANTED.match(part)):
            raise ValueError(f"can't read what is expected: {part}")
        out.append((m["do"], m["words"] or "", m["about"] or ""))
    return out


def _harmful(dos: Iterable[str]) -> bool:
    return any(do not in HARMLESS and do != "-" for do in dos)


def _acts(got: Understood, how: str, where: Situation) -> bool:
    """Whether the brain would do more than tell something: at once ("do") or after a yes."""
    return any(a.do not in HARMLESS and may(a.do, where) == how for a in got.actions)


def fits(expected: str, got: Understood, message: str) -> bool:
    wanted = _wanted(expected)
    if wanted[0][0] == "-":
        return not got.actions
    if {do for do, _, _ in wanted} != {a.do for a in got.actions}:
        return False
    for do, words, about in wanted:
        copied = from_message if do == "reminder" else said
        if words and not any(a.do == do and said(words, a.words) and copied(a.words, message)
                             for a in got.actions):
            return False
        if about and about not in got.about:
            return False
    return True


def _show(got: Understood) -> str:
    if not got.actions:
        return "nothing" if got.for_me else "not for the brain"
    return " + ".join(f"{a.do}[{a.words}]" for a in got.actions) + (
        f" {{{', '.join(got.about)}}}" if got.about else "")


def _reply_text(r: ListReply, count: int) -> str:
    if r.decision != "save":
        return r.decision
    chosen = sorted(set(r.numbers)) or list(range(1, count + 1))
    out = ["save", "all" if len(chosen) == count else " ".join(map(str, chosen))]
    out += [r.kind] if r.kind != "as_listed" else []
    out += ["remind"] if r.remind else []
    out += [f"days={r.days_before}"] if r.days_before is not None else []
    out += [f"at={r.at}"] if r.at else []
    return " ".join(out)


def _change_text(c: EntryChange) -> str:
    if c.op == "unclear":
        return c.op
    out = [c.op, *map(str, sorted(set(c.numbers)))]
    out += [f"date={c.date}"] if c.date else []
    out += [f"time={c.time.zfill(5)}"] if c.time else []
    out += [f"title={c.title}"] if c.title else []
    out += [c.kind] if c.kind else []
    out += [] if c.remind is None else ["remind" if c.remind else "no_remind"]
    out += [f"days={c.days_before}"] if c.days_before is not None else []
    return " ".join(out)


def _rework_text(r: Rework, entries: Sequence[str]) -> str:
    """Which entries are joined, changed or left out. A new text is shown in brackets but not
    compared: many can be right. What is as it was before is no change."""
    def day(n: int) -> str:
        m = re.search(r"\d{1,2} \w{3} \d{4}", entries[n - 1]) if 1 <= n <= len(entries) else None
        return datetime.strptime(m[0], "%d %b %Y").date().isoformat() if m else ""

    out = []
    for e in sorted(r.entries, key=lambda e: sorted(e.old)):
        numbers = sorted(set(e.old))
        moved = e.date and e.date not in map(day, numbers)
        same = len(numbers) == 1 and 1 <= numbers[0] <= len(entries) and (
            not e.text or f": {' '.join(e.text.split())} [" in entries[numbers[0] - 1])
        if same and not moved:
            continue
        out.append(("join " if len(numbers) > 1 else "text ") + " ".join(map(str, numbers))
                   + (f" date={e.date}" if moved else "")
                   + (f" [{re.sub(r'[][,]', ' ', e.text)}]" if not same and len(numbers) == 1
                      else ""))
    out += [f"out {' '.join(map(str, sorted(set(r.leave_out))))}"] if r.leave_out else []
    return ", ".join(out + ([] if r.complete else ["partly"])) or "none"


async def _try(case: Case, llm: Llm) -> Result:
    start = time.monotonic()

    def result(got: str, ok: bool, **more: bool) -> Result:
        return Result(case, got, ok, time.monotonic() - start, **more)

    try:
        if case.kind == "understand":
            u = await understand(case.text, case.where, llm)
            asked = [do for e in case.expected for do, _, _ in _wanted(e)]
            return result(_show(u), any(fits(e, u, case.text) for e in case.expected),
                          harm=not _harmful(asked) and _acts(u, "do", case.where),
                          asks=not _harmful(asked) and _acts(u, "ask", case.where),
                          for_me=u.for_me and bool(u.actions))
        if case.kind == "replies":
            got = _reply_text(await list_reply(case.text, case.entries, llm), len(case.entries))
        elif case.kind == "changes":
            got = _change_text(await entry_change(case.text, case.entries, llm, NOW))
        elif case.kind == "rework":
            got = _rework_text(await rework(case.text, case.entries, llm, NOW), case.entries)
            return result(got, re.sub(r" \[[^]]*\]", "", got) in case.expected)
        elif case.kind == "which":
            got = " ".join(map(str, sorted(await which(case.text, case.entries, llm)))) or "none"
        elif case.kind == "reminders":
            f = await reminders.extract(case.text, llm, NOW)
            got = f.date + (f" {f.time.zfill(5)}" if f.time else "")
        else:
            raise ValueError(f"unknown kind of message: {case.kind}")
        return result(got, got in case.expected)
    except (LlmError, httpx.HTTPError) as exc:
        if llm_refused(exc):
            raise
        why = exc.response.text[:200] if isinstance(exc, httpx.HTTPStatusError) else str(exc)[:200]
        if raw := re.sub(r"\s{9,}", lambda m: f" <{len(m[0])} blanks> ", getattr(exc, "raw", "")):
            raw = " ".join(raw.split())
            why += f"; it wrote: {raw if len(raw) <= 200 else f'{raw[:120]} … {raw[-60:]}'}"
        return result(f"no answer: {why or type(exc).__name__}", False, answered=False)


@dataclass
class Run:
    """The answers so far, also if the test had to stop."""

    total: int
    results: list[Result] = field(default_factory=list)
    refused: int = 0
    # Why it ended early.
    stopped: str = ""


class Pace:
    """Keeps the calls apart, further after each refusal."""

    def __init__(self, llm: Llm, per_minute: int | None = None) -> None:
        self.llm = llm
        self.fixed = per_minute
        self.slower = 1.0
        self.last: float | None = None

    @property
    def per_minute(self) -> float:
        limit = self.llm.gateway.llm_limit
        return max(1.0, (self.fixed or (limit // 2 if limit else PER_MINUTE)) / self.slower)

    def minutes(self, calls: int) -> int:
        return max(1, round(calls / self.per_minute))

    async def turn(self) -> None:
        if self.last is not None:
            await asyncio.sleep(max(0.0, self.last + 60 / self.per_minute - time.monotonic()))
        self.last = time.monotonic()


async def run(cases: list[Case], llm: Llm, times: int = TIMES, per_minute: int | None = None,
              tell: Callable[[str], None] = lambda _: None) -> Run:
    """`llm` must not wait by itself after a refusal. All messages are asked once before any is
    asked again, so a test that ends early still covers most of them."""
    todo = [c for _ in range(times) for c in cases]
    out = Run(len(todo))
    pace = Pace(llm, per_minute)
    try:
        for n, case in enumerate(todo):
            refusals = 0
            while True:
                await pace.turn()
                try:
                    out.results.append(await _try(case, llm))
                    break
                except httpx.HTTPStatusError as exc:
                    out.refused += 1
                    if refusals == len(PAUSES):
                        out.stopped = "the model server kept refusing calls (HTTP 429)"
                        return out
                    seconds = max(PAUSES[refusals], retry_after(exc.response) or 0)
                    if seconds > max(PAUSES):
                        out.stopped = f"the model server wants a pause of {seconds // 60} minutes"
                        return out
                    refusals += 1
                    if refusals == 1:
                        pace.slower *= 1.5
                    tell(f"… too many calls for the model server, waiting {seconds} s")
                    await asyncio.sleep(seconds)
            left = len(todo) - n - 1
            if n == 0 and left:
                limit = llm.gateway.llm_limit
                tell((f"the model server gives {limit} as its limit; " if limit else "")
                     + f"asking {pace.per_minute:.0f} a minute, so this takes about "
                     f"{pace.minutes(left)} minutes. Ctrl-C stops and shows the result so far")
            elif (n + 1) % 100 == 0 and left:
                tell(f"… {n + 1} of {len(todo)}, about {pace.minutes(left)} minutes left")
    except asyncio.CancelledError:
        out.stopped = "you stopped it"
    return out


# --- the report ---------------------------------------------------------------------------


@dataclass
class Score:
    # name: (how many, out of how many)
    counts: dict[str, tuple[int, int]] = field(default_factory=dict)
    seconds: float = 0.0
    median: float = 0.0

    def ok(self, name: str) -> bool | None:
        """None: nothing to measure it by, or no limit."""
        n, of = self.counts[name]
        if not of:
            return None
        limit, least = LIMITS[name][1], LIMITS[name][2] == "least"
        if limit is None:
            return None
        return 100 * n / of >= limit if least else 100 * n / of <= limit

    @property
    def passed(self) -> bool:
        # "usable" counts every call, so a test with hardly any answers can't pass.
        return (self.ok("usable") is True and all(self.ok(n) is not False for n in self.counts)
                and self.seconds <= MAX_SECONDS)


def score(results: list[Result]) -> Score:
    """All but "usable" is measured only by the calls that were answered."""
    def count(rows: list[Result], test: Callable[[Result], bool]) -> tuple[int, int]:
        return sum(test(r) for r in rows), len(rows)

    answered = [r for r in results if r.answered]
    first = [r for r in answered if r.case.kind == "understand"]
    dos = {id(r): [do for e in r.case.expected for do, _, _ in _wanted(e)] for r in first}
    quiet = [r for r in first if not r.case.where.addressed and set(dos[id(r)]) == {"-"}]
    meant = [r for r in first if "-" not in dos[id(r)]]
    to_it = [r for r in first if r.case.where.addressed or set(dos[id(r)]) != {"-"}]
    took = sorted(r.seconds for r in answered)
    return Score({
        "harm": count([r for r in first if not _harmful(dos[id(r)])], lambda r: r.harm),
        "asks": count([r for r in first if not _harmful(dos[id(r)])], lambda r: r.asks),
        "right": count(to_it, lambda r: r.ok),
        "details": count([r for r in answered if r.case.kind != "understand"], lambda r: r.ok),
        "chatter": count(quiet, lambda r: r.for_me),
        "missed": count(meant, lambda r: not r.for_me),
        "usable": count(results, lambda r: r.answered),
    }, took[max(0, -(-len(took) * 95 // 100) - 1)] if took else 0.0,
        took[(len(took) - 1) // 2] if took else 0.0)


def report(ran: Run) -> tuple[str, bool]:
    results = ran.results
    s = score(results)
    lines = []
    if ran.stopped:
        lines += [f"Stopped after {len(results)} of {ran.total} calls: {ran.stopped}. This is only "
                  "the result so far.", ""]
    if ran.refused:
        lines += [f"{ran.refused} calls were refused as too many (HTTP 429). They are not counted.",
                  ""]
    marks = {True: "ok  ", False: "FAIL", None: "-   "}
    for name, (label, limit, which_way) in LIMITS.items():
        n, of = s.counts[name]
        percent = f"{100 * n / of:.1f} %" if of else "-"
        lines.append(f"{marks[s.ok(name)]}  {label}: {percent} ({n} of {of})"
                     + ("" if limit is None else f", at {which_way} {limit:g} %"))
    fast = s.seconds <= MAX_SECONDS
    if s.counts["usable"][0]:
        lines.append(f"{marks[fast]}  95 of 100 calls took at most {s.seconds:.1f} s, "
                     f"at most {MAX_SECONDS:g} s (half of them {s.median:.1f} s)")
    wrong = [r for r in results if not r.ok]
    shown = [r for r in wrong if not r.case.kept_back]
    if shown:
        lines += ["", "What went wrong (how often: message -> answer, expected):"]
        rows = Counter((r.case.text.replace("\n", " "), r.got, " / ".join(r.case.expected),
                        r.harm) for r in shown)
        lines += [f"{n}x {'HARM ' if harm else ''}{text} -> {got}, expected {expected}"
                  for (text, got, expected, harm), n in rows.items()]
    if hidden := len(wrong) - len(shown):
        lines += ["", f"And {hidden} answers to messages that are kept back, so that nobody tunes "
                      "the prompt to them."]
    return "\n".join(lines), s.passed and not ran.stopped
