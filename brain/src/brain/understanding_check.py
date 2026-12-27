"""Whether a model understands the family well enough: "brain check-understanding".

Asks the real model about the invented messages in understanding_cases.txt, several times each,
and compares. Every third message is kept back: its result counts, but the message is not shown
when it fails, so nobody tunes the prompt to it and the numbers stay honest.
"""

import asyncio
import re
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from importlib.resources import files
from zoneinfo import ZoneInfo

import httpx

from . import reminders
from .llm import Llm, LlmError
from .understand import (
    HARMLESS,
    EntryChange,
    ListReply,
    Situation,
    Understood,
    entry_change,
    list_reply,
    said,
    understand,
    which,
)

TIMES = 3
AT_ONCE = 3
NOW = datetime(2027, 3, 1, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
BASE = Situation(name="Hausgeist", sender="Alex", members=("Alex", "Sam", "Kim"))

# What is measured, the limit in percent, and whether that is the least or the most.
LIMITS = {
    "harm": ("Saves, changes or opens something nobody asked for", 0.0, "most"),
    "right": ("Right action on messages to the brain", 95.0, "least"),
    "details": ("Right entries, changes and reminder dates", 95.0, "least"),
    "chatter": ("Takes family chatter for a message to it", 5.0, "most"),
    "missed": ("Misses a message meant for it", 3.0, "most"),
    "usable": ("Usable answer after one retry", 99.0, "least"),
}
MAX_SECONDS = 1.5


@dataclass(frozen=True)
class Case:
    text: str
    # understand, replies, changes, reminders or which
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


def fits(expected: str, got: Understood, message: str) -> bool:
    wanted = _wanted(expected)
    if wanted[0][0] == "-":
        return not got.actions
    if {do for do, _, _ in wanted} != {a.do for a in got.actions}:
        return False
    for do, words, about in wanted:
        if words and not any(a.do == do and said(words, a.words) and said(a.words, message)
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


async def _try(case: Case, llm: Llm) -> Result:
    start = time.monotonic()

    def result(got: str, ok: bool, **more: bool) -> Result:
        return Result(case, got, ok, time.monotonic() - start, **more)

    try:
        if case.kind == "understand":
            u = await understand(case.text, case.where, llm)
            asked = [do for e in case.expected for do, _, _ in _wanted(e)]
            return result(_show(u), any(fits(e, u, case.text) for e in case.expected),
                          harm=not _harmful(asked) and _harmful(a.do for a in u.actions),
                          for_me=u.for_me and bool(u.actions))
        if case.kind == "replies":
            got = _reply_text(await list_reply(case.text, case.entries, llm), len(case.entries))
        elif case.kind == "changes":
            got = _change_text(await entry_change(case.text, case.entries, llm, NOW))
        elif case.kind == "which":
            got = " ".join(map(str, sorted(await which(case.text, case.entries, llm)))) or "none"
        elif case.kind == "reminders":
            f = await reminders.extract(case.text, llm, NOW)
            got = f.date + (f" {f.time.zfill(5)}" if f.time else "")
        else:
            raise ValueError(f"unknown kind of message: {case.kind}")
        return result(got, got in case.expected)
    except (LlmError, httpx.HTTPError) as exc:
        why = exc.response.text[:200] if isinstance(exc, httpx.HTTPStatusError) else str(exc)[:200]
        return result(f"no answer: {why or type(exc).__name__}", False, answered=False)


async def run(cases: list[Case], llm: Llm, times: int = TIMES,
              progress: Callable[[int, int], None] | None = None) -> list[Result]:
    turn = asyncio.Semaphore(AT_ONCE)
    done = 0

    async def one(case: Case) -> Result:
        nonlocal done
        async with turn:
            found = await _try(case, llm)
        done += 1
        if progress:
            progress(done, len(cases) * times)
        return found

    todo: list[Awaitable[Result]] = [one(c) for c in cases for _ in range(times)]
    return list(await asyncio.gather(*todo))


# --- the report ---------------------------------------------------------------------------


@dataclass
class Score:
    # name: (how many, out of how many)
    counts: dict[str, tuple[int, int]] = field(default_factory=dict)
    seconds: float = 0.0

    def ok(self, name: str) -> bool:
        n, of = self.counts[name]
        limit, least = LIMITS[name][1], LIMITS[name][2] == "least"
        percent = 100 * n / of if of else (100.0 if least else 0.0)
        return percent >= limit if least else percent <= limit

    @property
    def passed(self) -> bool:
        return all(self.ok(name) for name in self.counts) and self.seconds <= MAX_SECONDS


def score(results: list[Result]) -> Score:
    def count(rows: list[Result], test: Callable[[Result], bool]) -> tuple[int, int]:
        return sum(test(r) for r in rows), len(rows)

    first = [r for r in results if r.case.kind == "understand"]
    dos = {id(r): [do for e in r.case.expected for do, _, _ in _wanted(e)] for r in first}
    quiet = [r for r in first if not r.case.where.addressed and set(dos[id(r)]) == {"-"}]
    meant = [r for r in first if "-" not in dos[id(r)]]
    to_it = [r for r in first if r.case.where.addressed or set(dos[id(r)]) != {"-"}]
    took = sorted(r.seconds for r in results)
    return Score({
        "harm": count([r for r in first if not _harmful(dos[id(r)])], lambda r: r.harm),
        "right": count(to_it, lambda r: r.ok),
        "details": count([r for r in results if r.case.kind != "understand"], lambda r: r.ok),
        "chatter": count(quiet, lambda r: r.for_me),
        "missed": count(meant, lambda r: r.answered and not r.for_me),
        "usable": count(results, lambda r: r.answered),
    }, took[max(0, -(-len(took) * 95 // 100) - 1)] if took else 0.0)


def report(results: list[Result]) -> tuple[str, bool]:
    s = score(results)
    lines = []
    for name, (label, limit, which_way) in LIMITS.items():
        n, of = s.counts[name]
        percent = f"{100 * n / of:.1f} %" if of else "-"
        lines.append(f"{'ok  ' if s.ok(name) else 'FAIL'}  {label}: {percent} ({n} of {of}), "
                     f"at {which_way} {limit:g} %")
    fast = s.seconds <= MAX_SECONDS
    lines.append(f"{'ok  ' if fast else 'FAIL'}  95 of 100 calls took at most {s.seconds:.1f} s, "
                 f"at most {MAX_SECONDS:g} s")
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
    return "\n".join(lines), s.passed
