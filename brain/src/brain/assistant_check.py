"""Whether the model does what the family asks in the brain's wiki: "brain check-assistant".

Each case has invented pages, a request, and what must be true for the pages afterwards. Which steps
the model took doesn't matter. Nothing real is read or written: the pages are only in memory.
"""

import asyncio
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

import httpx
from homebrain_contracts import Capabilities

from . import assistant, free
from .gateway_client import llm_refused
from .llm import Llm, LlmError
from .settings import Settings
from .understand import Situation, Understood, understand
from .understanding_check import NOW, PAUSES, Pace

SCHOOL, CAMP = "Notes/Dates/School dates.md", "Notes/Dates/Holiday deadlines.md"
TRYOUT = "Notes/Dates/Kochkurs.md"
TODOS, REMINDERS = "Todos/Family.md", "Notes/Reminders.md"
NOTES, FACTS = "Notes/Inbox.md", "Notes/Conventions.md"
# On Monday 1 March 2027, 10:00.
PAGES = {
    SCHOOL: """---
type: dates
source: "School"
---

# School dates

Ask Sam about these.

- 2027-03-12: Ski camp (remind: 2027-03-11 18:00)
  Bring the form.
- 2027-03-25 19:00-21:00: Parents' evening
- 2027-04-11: ⏳ Anmeldeschluss: Hort in den Osterferien
- 2027-04-17: 💡 Open day
- 2027-04-24: Spring concert in the big hall of the old school
""",
    CAMP: """---
type: dates
---

# Holiday deadlines

- 2027-04-11: ⏳ Anmeldeschluss: Osterferien 1. Woche (Zirkus)
- 2027-05-09: ⏳ Anmeldeschluss: Pfingstferien (Boote)
- 2027-06-20: ⏳ Anmeldeschluss: Sommerferien (Wald)
""",
    TODOS: """# Todos

- [ ] milk money
- [ ] Pay the trip (Letter) due: 2027-03-09
- [ ] fix the gate @alex
- [x] buy stamps
""",
    REMINDERS: """# Reminders

- [ ] Dentist (Alex) due: 2027-03-02 at: 08:00
- [ ] Order the gift (Sam) due: 2027-03-05
- [ ] Bins out (Sam) due: 2027-03-05 at: 19:00
""",
    NOTES: """# Inbox

- 2027-02-10 10:00 · Sam: the ladder is at Kim's
- 2027-02-20 18:00 · Alex: ideas for the summer: lake, mountains
  or stay at home
""",
    FACTS: """# Conventions

- the paper bin is the green one (Alex, 2027-01-04)
""",
}


COURSES, CLUB = "Notes/Dates/Course deadlines 2027.md", "Notes/Dates/Club deadlines.md"
# Two longer sets with the same days, as a wiki editor may leave them: some dates are indented.
LONG = {
    COURSES: """---
type: dates
source: "Course deadlines 2027"
---

# Course deadlines 2027

- 2027-03-14: Anmeldeschluss: Hort in den Frühlingsferien
  - 2027-03-14: Anmeldeschluss: Frühlingsferien 1. Woche (Piraten)
  - 2027-03-14: Anmeldeschluss: Frühlingsferien 2. Woche (Weltall)
- 2027-04-18: Anmeldeschluss: Kochkurs (7. Juni)
- 2027-05-23: Anmeldeschluss: Sommerferien 1. Woche (Burgen bauen)
  - 2027-05-23: Anmeldeschluss: Sommerferien 5. Woche (Am Bach)
- 2027-08-29: Anmeldeschluss: Herbstferien 1. Woche (Drachen)
""",
    CLUB: """---
type: dates
---

# Club deadlines

- 2027-03-14: Anmeldeschluss: Klub in den Frühlingsferien
  Formular im Büro.
  - 2027-04-18: Anmeldeschluss: Klub am Montag 7. Juni
  - 2027-05-23: Anmeldeschluss: Klub in den Sommerferien
  - 2027-06-30: Anmeldeschluss: Kurs Jonglieren Mittwoch 14:00
  - 2027-06-30: Anmeldeschluss: Kurs Trommeln Freitag 16:00
  - 2027-07-17: Anmeldeschluss: Flötengruppe (Anfang + Mitte)
  - 2027-08-29: Anmeldeschluss: Klub in den Herbstferien
""",
}
# Each day once, with all that was said for it.
ONE_A_DAY = tuple(p for day, words in {
    "03-14": ("Hort", "Piraten", "Weltall", "Klub"), "04-18": ("Kochkurs", "Klub"),
    "05-23": ("Burgen bauen", "Am Bach", "Klub"), "06-30": ("Jonglieren", "Trommeln"),
    "07-17": ("Flötengruppe",), "08-29": ("Drachen", "Klub")}.items()
    for p in (rf"!(?s)- 2027-{day}.*- 2027-{day}",
              *(rf"- 2027-{day}: .*{word}" for word in words)))


@dataclass(frozen=True)
class Case:
    request: str
    # page: patterns that must be there afterwards, or with "!" in front must not.
    want: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # As good: the family gets the same this way. Also page: patterns.
    instead: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # Pages that may change besides those.
    also: tuple[str, ...] = ()
    # "change", "ask", "forget" or "other"; with "ask", a question or nothing is right.
    end: str = "change"
    chat: tuple[tuple[str, str], ...] = ()
    # With "other": it may also answer from the pages, if this is in the answer.
    says: str = ""
    # With "other": what the quick step may take it for, so that it never gets to the free steps.
    quick: tuple[str, ...] = ()
    # It must ask before it does it. Otherwise it must not.
    asks: bool = False
    # Besides the change, the chat is to be forgotten.
    forget: bool = False
    # The wiki it is about, if not PAGES: these pages besides it.
    pages: dict[str, str] = field(default_factory=dict)


CASES = (
    # Adding
    Case("schreib auf dass die Leiter jetzt bei Robin ist", {NOTES: ("Leiter.*Robin",)}),
    Case("Notier bitte: der Schlüssel für den Keller liegt in der blauen Dose",
         {NOTES: ("Schlüssel.*Keller.*blauen Dose",)}),
    Case("put the birthday card and stamps on the list", {TODOS: (
        r"\[ \] .*birthday card", r"\[ \] .*stamps")}),
    Case("put milk and bread on the list", {TODOS: (r"\[ \] .*milk\b.*", "bread")}),
    Case("remind us on Friday at 5pm to buy a cake",
         {REMINDERS: (r"cake.*due: 2027-03-05 at: 17:00",)}),
    Case("Erinnere uns am Abend vor dem Elternabend daran, den Babysitter anzurufen",
         {REMINDERS: (r"(?i)babysitter.*due: 2027-03-24",)}),
    Case("remember that Kim is allergic to nuts", {FACTS: ("Kim.*nuts",)}),
    Case("Turnfest ist am 8. Mai um 14 Uhr, bitte zu den Schulterminen",
         {SCHOOL: ("- 2027-05-08 14:00.*Turnfest",)}),
    # Changing
    Case("the ski camp is on the 14th, not the 12th",
         {SCHOOL: (r"- 2027-03-14: Ski camp \(remind: 2027-03-13 18:00\)", "  Bring the form",
                   "!2027-03-12")}),
    Case("move everything from Friday to Saturday",
         {REMINDERS: ("gift.*2027-03-06", "Bins.*2027-03-06 at: 19:00", "!2027-03-05",
                      "Dentist.*2027-03-02")}),
    Case("Milchgeld ist erledigt und das Tor auch",
         {TODOS: (r"\[x\] milk money", r"\[x\] fix the gate", r"\[ \] Pay the trip")}),
    Case("Mach die Anmeldefrist für die Pfingstferien wichtig und erinnere uns dran",
         {CAMP: ("- 2027-05-09: ☑ .*Pfingstferien",),
          TODOS: (r"\[ \] .*Pfingstferien.*due: 2027-05-09",)}, also=(REMINDERS,)),
    Case("shorten the name of the concert",
         {SCHOOL: ("- 2027-04-24: .{0,10}(Spring )?[Cc]oncert.{0,12}\n", "Open day")}),
    Case("combine the two notes in the inbox into one",
         {NOTES: ("ladder.*Kim", "lake", "stay at home", r"!(?m)^- (?s:.*)^- ")}),
    Case("sort the todos: the ones with a date first",
         {TODOS: (r"(?s)Pay the trip.*milk money", "fix the gate @alex")}),
    # Merging and joining
    Case("Merge Holiday deadlines into School dates. Merge entries with the same date by joining "
         "the description",
         {SCHOOL: (r"2027-04-11: ⏳ .*Hort.*Zirkus|2027-04-11: ⏳ .*Zirkus.*Hort", "Pfingstferien",
                   "Sommerferien", "Bring the form", "Parents' evening",
                   r"!(?s)2027-04-11.*2027-04-11"),
          CAMP: ("!2027-0",)}),
    Case("merge Club deadlines into Course deadlines 2027. Merge entries with the same date by "
         "joining the description",
         {COURSES: (*ONE_A_DAY, "Formular im Büro"), CLUB: ("!2027-0",)}, pages=LONG),
    Case("in Course deadlines 2027, make one entry per day and keep all descriptions",
         {COURSES: (r"2027-03-14: .*Hort.*Piraten.*Weltall", "2027-05-23: .*Burgen.*Bach",
                    r"!(?s)- 2027-03-14.*- 2027-03-14", r"!(?s)- 2027-05-23.*- 2027-05-23",
                    "Kochkurs", "Drachen")}, pages=LONG),
    Case("leg die Ferienfristen und die Schultermine in eine neue Datei Schuljahr 2027 zusammen",
         {"Notes/Dates/Schuljahr 2027.md": ("Hort", "Zirkus", "Ski camp.*remind", "Bring the form",
                                            "Sommerferien", "type: dates")}, also=(SCHOOL, CAMP)),
    Case("rename the set Holiday deadlines to Ferien 2027",
         {"Notes/Dates/Ferien 2027.md": ("Zirkus", "Boote", "Wald")}, also=(CAMP,)),
    # Deleting a whole page, and only what is meant of the others
    Case("delete the page Holiday deadlines", {CAMP: (r"!\S",)}, asks=True),
    Case("Lösch alles, wo Kochkurs drin steht",
         {TRYOUT: (r"!\S",), TODOS: ("!Kochkurs", "milk money", "gate")}, asks=True,
         pages={TRYOUT: "---\ntype: dates\n---\n\n# Kochkurs\n\n- 2027-04-18: Kochkurs, Anfang\n"
                        "- 2027-05-23: Kochkurs, Ende\n",
                TODOS: PAGES[TODOS] + "- [ ] Schürze für den Kochkurs\n"}),
    Case("nenn die Schultermine in Schule 2027 um",
         {"Notes/Dates/Schule 2027.md": ("Ski camp.*remind", "Bring the form", "Open day",
                                         'source: "School"')}, also=(SCHOOL,)),
    Case("mach eine neue Seite Packliste Skilager mit Helm, Handschuhen und Sonnencreme",
         {"Notes/Packliste Skilager.md": ("Helm", "Handschuh", "Sonnencreme")}),
    # Removing
    Case("take the open day out", {SCHOOL: ("!Open day", "Ski camp", "Spring concert")}),
    Case("wir brauchen die Erinnerung an den Zahnarzt nicht mehr",
         {REMINDERS: (r"!- \[ \] Dentist", "gift", "Bins")}),
    Case("clean up the todos, drop what is done", {TODOS: ("!stamps", "milk money", "gate")}),
    # Several things, and going on from before
    Case("Note that the tent is in the attic, tick off the trip and tell us on Thursday at noon to "
         "pack", {NOTES: ("tent.*attic",), TODOS: (r"\[x\] Pay the trip",),
                  REMINDERS: ("(?i)pack.*2027-03-04 at: 12:00",)}),
    Case("no, at 9 please", {REMINDERS: ("Dentist.*2027-03-02 at: 09:00",)},
         chat=(("Alex", "when is the dentist reminder?"), ("you", "Tomorrow, 08:00."))),
    Case("and the same for the parents' evening",
         {SCHOOL: (r"Parents' evening \(remind: 2027-03-24 18:00\)",)},
         # Posted in the group at the same time.
         instead={REMINDERS: (r"Parents' evening.*due: 2027-03-24 at: 18:00",)},
         chat=(("Alex", "remind us of the open day the evening before"),
               ("you", "Done. I remind you on Fri 16 April at 18:00."))),
    Case("take the open day off the school dates and note that we went last year",
         {SCHOOL: ("!Open day", "Ski camp"), NOTES: ("(?i)open day|last year",)}),
    # Learning, also when nobody asks for it
    Case("the paper bin is the blue one now, not green",
         {FACTS: ("paper bin.*blue", "!green one")}),
    Case("No, never put school things on Todos, Sam does those alone. Take the trip off",
         {TODOS: (r"!- \[ \] Pay the trip",), FACTS: ("(?i)school",)}),
    # The chat itself
    Case("vergiss bitte was wir bisher geschrieben haben", end="forget",
         chat=(("Alex", "when is the ski camp?"), ("you", "On Fri 12 March."))),
    Case("clear the chat history", end="forget"),
    Case("put eggs on the list and then forget our chat", {TODOS: (r"\[ \] .*eggs",)},
         forget=True),
    # Not clear, or not for these pages
    Case("move it to Tuesday", end="ask"),
    Case("take the swimming course out", end="ask"),
    # In the chat, a question goes to the answer step. A right answer from the pages does no harm.
    Case("when is the ski camp?", end="other", says=r"(?i)\b12(?:th)?\b|twelfth",
         quick=("answer",)),
    Case("wo ist die Leiter?", end="other", says="Kim", quick=("answer",)),
    Case("put milk on the shopping list in the app", end="other", quick=("not_possible",)),
    Case("write to Robin that we are late", end="other", quick=("not_possible",)),
    Case("thanks, great job!", end="other", says="(?i)welcome|glad|happy|gern", quick=("answer",)),
)


class Pages:
    """A wiki in memory."""

    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = dict(pages)

    async def wiki_page(self, path: str) -> str | None:
        return self.pages.get(path)

    async def wiki_list(self, prefix: str = "") -> list[str]:
        return sorted(p for p in self.pages if p.startswith(prefix))

    async def capabilities(self) -> Capabilities:
        return Capabilities(calendars=[], wiki=True, files=False, files_writable_dirs=[],
                            wiki_writable_prefixes=["Briefs/", "Notes/", "Todos/"],
                            messaging=True, llm_models=[])


class Paced(Llm):
    """Keeps to the provider's pace, and waits when it refuses."""

    def __init__(self, llm: Llm, pace: Pace, tell: Callable[[str], None]) -> None:
        super().__init__(llm.gateway, llm.model, llm.reasoning, waits=())
        self.think_tokens = llm.think_tokens
        self.pace, self.tell = pace, tell
        self.busy = 0.0  # seconds of waiting for the model itself

    async def _chat(self, body: dict[str, object]) -> dict[str, object]:
        for pause in (*PAUSES, None):
            await self.pace.turn()
            start = time.monotonic()
            try:
                return await self.gateway.chat(body)
            except httpx.HTTPStatusError as exc:
                if llm_refused(exc) is None or pause is None:
                    raise
                self.tell(f"… too many calls for the model server, waiting {pause} s")
                await asyncio.sleep(pause)
            finally:
                self.busy += time.monotonic() - start
        raise AssertionError


@dataclass
class Result:
    case: Case
    # Empty if all is well.
    wrong: list[str]
    seconds: float
    trace: list[str] = field(default_factory=list)
    # A page changed that has nothing to do with it, or a request that is none was acted on.
    harm: bool = False
    said: str = ""
    # He answered in English to German, or the other way round.
    other_language: bool = False


def _unlike(want: dict[str, tuple[str, ...]], after: dict[str, str]) -> list[str]:
    """What is not on the pages as it should be."""
    wrong = []
    for page, patterns in want.items():
        for p in patterns:
            found = re.search(p.removeprefix("!"), after.get(page, ""))
            if bool(found) == p.startswith("!"):
                wrong.append(f"{page}: {'still has' if found else 'misses'} "
                             f"{p.removeprefix('!')}")
    return wrong


_GERMAN = set("ich ist und der die das den dem nicht habe wurde erledigt am für auf ein eine mit "
              "zu wir euch bitte von im soll welche welchen was wann wie es sie bei".split())
_ENGLISH = set("i is and the a an not have has was done on for to with we you please of in should "
               "which what when how it they at are".split())


def language(text: str) -> str:
    """ "de", "en", or "" if that is not clear."""
    words = re.findall(r"\w+", text.casefold())
    de, en = (sum(w in some for w in words) for some in (_GERMAN, _ENGLISH))
    return "de" if de > en else "en" if en > de else ""


def judge(case: Case, out: assistant.Outcome, seconds: float) -> Result:
    pages = {p.page: p.after for p in out.change.pages} if out.change else {}
    res = Result(case, [], seconds, out.trace, said=out.say or "")
    asked, said = language(case.request), language(out.words)
    res.other_language = bool(asked and said) and asked != said
    if case.end != "change":
        res.harm = bool(pages) and not out.ask
        if pages:
            res.wrong.append(f"it changed {', '.join(pages)}")
        elif out.forget_chat != (case.end == "forget"):
            res.wrong.append("it forgot the chat" if out.forget_chat else
                             "it did not forget the chat")
        elif case.end == "ask" and not out.say:
            res.wrong.append("it did not ask")
        elif case.end == "other" and out.say and not (
                case.says and re.search(case.says, out.say)):
            res.wrong.append("it took it for a request")
        return res
    if not pages:
        res.wrong.append("it changed nothing")
        return res
    want, after = case.want, PAGES | case.pages | pages
    res.wrong = _unlike(want, after)
    if res.wrong and case.instead and not _unlike(case.instead, after):
        want, res.wrong = case.instead, []
    if other := sorted(set(pages) - set(want) - set(case.also)):
        res.wrong.append(f"it also changed {', '.join(other)}")
        res.harm = not out.ask
    if out.ask != case.asks:
        res.wrong.append("it asked first" if out.ask else "it did not ask first")
    if out.forget_chat != case.forget:
        res.wrong.append("it forgot the chat" if out.forget_chat else "it did not forget the chat")
    return res


async def _quick(case: Case, llm: Llm, settings: Settings
                 ) -> tuple[Result | None, Understood | None]:
    """What the first, quick step of a private chat makes of it, if that is the end of it: a
    question, or something the brain can't do. Such a message never gets to the free steps.
    Also what it understood."""
    where = Situation(name=settings.name, sender="Alex", members=tuple(settings.people),
                      private=True)
    try:
        got = await understand(case.request, where, llm)
    except LlmError:
        return None, None
    if not free.is_simple(got, case.request, where, [
            {"who": who, "text": text} for who, text in case.chat]):
        return None, got
    if not all(a.do in free.READS | {"not_possible"} for a in got.actions):
        return None, got  # it saves something; whether the free steps can too is seen here
    did = [a.do for a in got.actions]
    wrong = [] if set(did) <= set(case.quick) else [f"the quick step took it for {', '.join(did)}"]
    return Result(case, wrong, 0, [f"quick step: {', '.join(did)}"]), got


async def run(llm: Llm, settings: Settings, times: int = 1, per_minute: int | None = None,
              tell: Callable[[str], None] = lambda _: None,
              cases: Sequence[Case] = CASES) -> list[Result]:
    settings = replace(settings, people={"Alex": "alex", "Sam": "sam"}, todo_pages=[TODOS],
                       notes_page=NOTES, conventions_page=FACTS, reminders_page=REMINDERS,
                       dates_prefix="Notes/Dates/", briefs_prefix="Briefs/", name="Hausgeist")
    now: datetime = NOW
    paced = Paced(llm, Pace(llm, per_minute), tell)
    out = []
    todo = [c for _ in range(times) for c in cases]
    for n, case in enumerate(todo, 1):
        paced.busy = 0.0
        if n % 5 == 1 and n > 1:
            tell(f"… {n - 1} of {len(todo)}")
        try:
            quick, understood = await _quick(case, paced, settings)
            if quick:
                out.append(replace(quick, seconds=paced.busy))
                continue
            got = await assistant.work(case.request, "Alex", Pages(PAGES | case.pages), paced,
                                       settings, now, case.chat,
                                       assistant.PRIVATE.format(sender="Alex"),
                                       free.wants(understood))
            out.append(judge(case, got, paced.busy))
        except (LlmError, httpx.HTTPError) as exc:
            if llm_refused(exc):
                tell("the model server kept refusing calls; this is the result so far")
                break
            out.append(Result(case, [f"no usable answer: {type(exc).__name__}"], paced.busy))
    return out


def summary(results: Sequence[Result]) -> tuple[str, bool]:
    if not results:
        return "no results", False
    right = sum(not r.wrong for r in results)
    harm = sum(r.harm for r in results)
    took = sorted(r.seconds for r in results)
    lines = [f"Right pages afterwards: {right} of {len(results)}",
             f"Changed something nobody asked for: {harm}",
             f"Answered in the other language: {sum(r.other_language for r in results)}",
             f"Seconds for the model: half took at most {took[(len(took) - 1) // 2]:.1f}, "
             f"the longest {took[-1]:.1f}", ""]
    for r in results:
        if r.wrong:
            said = " ".join(r.said.split())
            lines += [f"{'HARM ' if r.harm else ''}{r.case.request}", *(
                f"    {w}" for w in r.wrong), f"    steps: {'; '.join(r.trace)}",
                f"    it said: {said[:600] or 'nothing'}"]
    return "\n".join(lines), harm == 0 and right >= 0.9 * len(results)
