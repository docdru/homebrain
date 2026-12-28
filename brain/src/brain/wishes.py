"""Requests to the brain in a family member's own words.

understand.py says what they want, from a closed list. Code decides here whether that is done at
once or after a "yes" (`understand.may`), and does it with the same functions as the short
commands ("note: …", "todos"). Text is only saved if it is in the message exactly like that;
otherwise the brain shows it and asks. What a "yes" does is worked out before the question, so the
model is not asked again.
"""

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

from homebrain_contracts import InboundMessage

from . import audience, changes, conventions, datelists, dates, papers, people, reminders
from . import todos as todo_mod
from .gateway_client import Gateway
from .llm import Llm
from .settings import Settings
from .store import Store
from .understand import Action, Situation, Understood, from_message, is_long, may, which

log = logging.getLogger(__name__)

FACT_CHARS = 300
TODO_CHARS = 500
MAX_ACTIONS = 3
# In a long message the model gives only the first ten words of what to save, or about that many.
FIRST_WORDS = 8

# What to do -> the short command that does the same.
SHOWS = {"show_todos": "todos", "show_my_todos": "mytodos", "show_reminders": "reminders",
         "show_birthdays": "birthdays", "show_shopping": "shopping", "show_dates": "dates",
         "show_brief": "brief", "show_new_features": "changelog", "show_help": "help"}
SAVES = {"note": "note", "todo": "todo", "reminder": "remind"}

NOT_UNDERSTOOD = ("I could not work out what you want just now. Please try again, or use one of "
                  'these, which always work: "note: …", "todo: …", "remind: Friday 9:00 …", '
                  '"todos", "reminders", "dates", "help".')
NOT_POSSIBLE = ("I can't do that. I can change only what I keep myself: notes, todos, reminders, "
                "facts and saved dates. I can't change a calendar, the shopping list or your own "
                "wikis, and I can't write to others, call, book or buy anything.")
# Not in free wording yet.
ENTRIES = ("I can't change a single entry that way yet. \"done <name>\" ticks off a todo, "
           '"drop <name>" cancels it, and "want <name>" puts a registration deadline on the todo '
           "list. Everything else you can change on its page in my wiki.")
RENAME = "I can't rename a set of dates yet. You can do that on its page in my wiki."
LIST_REPLY = ("I'm not sure which ones you mean. Please answer my list with \"save all\", "
              '"save 1 3", "save all with reminders" or "discard".')
DATES_REPLY = ('Please answer with "save dates", "save dates as <name>", "save with reminders" '
               'or "discard dates".')
# "Write that down": the brain can't use its own answers, so it asks.
_VAGUE = set("that this it these those them das dies diese es the die den der ihn sie bitte please "
             "all alles".split())


@dataclass
class Outcome:
    # What was done or can't be done, in order.
    done: list[str] = field(default_factory=list)
    # "Shall I?", for the one thing that waits for a yes.
    question: str = ""
    # The message also has a question for the answer step.
    answer: bool = False


# --- lines for the wiki, also for the short commands ------------------------------------------


def _note_lines(text: str) -> str:
    """The note with its line breaks, indented so all of it belongs to one list entry."""
    rows: list[str] = []
    for row in (" ".join(ln.split()) for ln in text.strip().splitlines()):
        if row or rows[-1]:
            rows.append(row)
    # Two spaces at the end of a line are a line break in Markdown.
    return "  \n".join(f"  {row}" if i and row else row for i, row in enumerate(rows))


def note_line(text: str, sender: str, settings: Settings, now: datetime) -> str:
    return (f"- {now:%Y-%m-%d %H:%M} · {sender}: "
            f"{people.to_wiki(_note_lines(text), settings.people)}")


def todo_line(text: str, settings: Settings) -> str:
    return f"- [ ] {people.to_wiki(todo_mod.one_line(text, TODO_CHARS), settings.people)}"


def fact_line(text: str, sender: str, settings: Settings, now: datetime) -> str:
    fact = people.to_wiki(todo_mod.one_line(text, FACT_CHARS), settings.people)
    return f"- {fact} ({sender}, {now:%Y-%m-%d})"


# --- understanding ----------------------------------------------------------------------------


async def situation(msg: InboundMessage, earlier: list[str], gw: Gateway, settings: Settings,
                    store: Store, now: datetime) -> Situation:
    """For a message that is said to the brain."""
    try:
        members = (await gw.capabilities()).members
    except Exception:  # noqa: BLE001 - the names only help
        members = []
    return Situation(
        name=settings.name, sender=msg.sender,
        members=sorted({*members, *settings.people} - {settings.name}),
        private=not msg.in_group, addressed=True,
        list_entries=sum(len(p.items) for p in papers.pending(store, msg, now)),
        dates_offered=sum(len(o.lines) for o in dates.offers(store, msg, now)),
        asked=changes.asked(store, msg, now) is not None,
        shared=[(s.kind, int((now.timestamp() - s.t) // 60))
                for s in papers.shared_lately(store, msg, now)],
        earlier=earlier,
        heard=audience.recent(store, now) if msg.in_group else ())


def _to_save(action: Action, text: str, alone: bool) -> tuple[str, bool]:
    """The words to save as they are in the message, and whether that is certain."""
    words = action.words.strip()
    if all(w in _VAGUE for w in re.findall(r"\w+", words.casefold())):
        return "", False
    m = re.search(r"\s+".join(re.escape(w) for w in words.split()), text, re.IGNORECASE)
    if not m:
        return words, False
    if is_long(text) and len(words.split()) >= FIRST_WORDS:
        return text[m.start():].strip(), alone
    return m.group(), True


# --- doing it ---------------------------------------------------------------------------------


async def carry_out(got: Understood, text: str, where: Situation, msg: InboundMessage,
                    run: Callable[[str, str], Awaitable[str | None]], gw: Gateway, llm: Llm,
                    settings: Settings, store: Store, now: datetime) -> Outcome:
    """`run` does what a short command does, given its kind and text."""
    out = Outcome()
    actions, more = got.actions[:MAX_ACTIONS], got.actions[MAX_ACTIONS:]
    if not actions and where.asked:
        out.done.append('My question from before is still open. Please answer "yes" or "no".')
        return out
    saved: list[changes.Page] = []
    to_ask: list[Action] = []
    for a in actions:
        how = may(a.do, where)
        if how == "ignore":
            continue
        if a.do in {"answer", "read_document"}:  # documents: only in the usual words so far
            out.answer = True
        elif how == "ask":
            to_ask.append(a)
        else:
            try:
                await _do(a, text, len(actions) == 1, where, msg, run, out, saved, to_ask, store,
                          now)
            except Exception as exc:
                if not out.done:
                    raise
                log.warning("message %s, one of several requests: %s", msg.id, type(exc).__name__)
                out.done.append("The rest did not work. Please ask me for it again.")
                break
    if saved:
        out.done.append('"undo" takes it back.')
    for a in to_ask:
        if out.question:
            more.append(a)
            continue
        try:
            shown, change = await _worked_out(a, text, len(actions) == 1, msg, where, gw, llm,
                                              settings, store, now)
        except Exception as exc:
            if not out.done:
                raise
            log.warning("message %s, one of several requests: %s", msg.id, type(exc).__name__)
            shown, change = "The rest did not work. Please ask me for it again.", None
        if change:
            changes.ask(store, msg, change)
            out.question = shown
        else:
            out.done.append(shown)
    if more:
        left = ", ".join(changes.quote(a.words, 100) if a.words else a.do.replace("_", " ")
                         for a in more)
        out.done.append(f"That was too much at once for me. Please ask me again for: {left}.")
    if not actions:
        out.answer = True  # "thank you for that"
    return out


async def _do(a: Action, text: str, alone: bool, where: Situation, msg: InboundMessage,
              run: Callable[[str, str], Awaitable[str | None]], out: Outcome,
              saved: list[changes.Page], to_ask: list[Action], store: Store, now: datetime
              ) -> None:
    if a.do in SHOWS:
        reply = await run(SHOWS[a.do], "")
        if reply and reply not in out.done:
            out.done.append(reply)
    elif a.do in SAVES:
        words, certain = (a.words, from_message(a.words, text)) if a.do == "reminder" else (
            _to_save(a, text, alone))
        if a.do == "reminder" and not certain and alone:
            words, certain = text, True  # its day and time are read out of the words anyway
        if not words:
            out.done.append(f"What should I write down as a {a.do}? I can't use my own answers "
                            "for that, so please say it in the same message.")
        elif not certain:
            to_ask.append(a)
        else:
            before = list(saved)
            changes.forget(store, msg)
            try:
                reply = await run(SAVES[a.do], words)
            finally:
                # One "undo" for everything in this message.
                saved[:] = changes.joined([*before, *changes.last(store, msg, now)])
                if saved:
                    changes.record(store, msg, saved, now)
            if a.do != "reminder":  # that reply already says what and when
                reply = f"{a.do.capitalize()}: {changes.quote(words)}\n{reply}"
            out.done.append(reply or "")
    elif a.do == "undo":
        out.done.append(await run("undo", "") or "")
        saved.clear()
    elif a.do == "reply_to_list":
        out.done.append(LIST_REPLY if where.list_entries else DATES_REPLY)
    elif a.do == "make_dates_set":
        out.done.append(datelists.explain(where.name))
    elif a.do == "change_entry":
        out.done.append(ENTRIES)
    else:
        out.done.append(NOT_POSSIBLE)


async def _worked_out(a: Action, text: str, alone: bool, msg: InboundMessage, where: Situation,
                      gw: Gateway, llm: Llm, settings: Settings, store: Store, now: datetime
                      ) -> tuple[str, changes.Change | None]:
    """What to say about something that needs a yes, and the change if there is one."""
    words = a.words.strip() or text
    if a.do == "cancel_reminder":
        return await reminders.cancelling_said(words, gw, llm, settings, store, now)
    if a.do == "merge_sets":
        return await dates.merging_said(words, bool(where.dates_offered or where.list_entries),
                                        msg, gw, llm, settings, now)
    if a.do == "remove_set":
        return await dates.removing_said(words, msg, gw, llm, settings, now)
    if a.do == "switch_answering":
        return await _switching(words, msg, llm, settings, store, now)
    if a.do == "rename_set":
        return RENAME, None
    if a.do == "reminder":
        return ("I'm not sure about the reminder. Please say it again, e.g. "
                f"{reminders.EXAMPLE}."), None
    words, _ = _to_save(a, text, alone)
    if not words:
        return (f"What should I write down as a {a.do}? I can't use my own answers for that, so "
                "please say it in the same message."), None
    if a.do == "fact":
        page, line = settings.conventions_page, fact_line(words, msg.sender, settings, now)
        words = todo_mod.one_line(words, FACT_CHARS)
        what, start = "remember for good", conventions.header(settings.name)
    elif a.do == "todo":
        page, line = settings.todo_pages[0], todo_line(words, settings)
        what, start = "add this todo", ""
    else:
        page, line = settings.notes_page, note_line(words, msg.sender, settings, now)
        what, start = "note", ""
    before = await gw.wiki_page(page) or ""
    return f"I would {what}: {changes.quote(words)}\n{changes.SHALL_I}", changes.Change(
        t=now.timestamp(), pages=[changes.Page(
            page=page, before=before, after=changes.with_line(before or start, line))],
        message=f"{a.do.capitalize()} from {msg.sender}",
        done=f'Saved in {page.removesuffix(".md")}. "undo" takes it back.')


async def _switching(words: str, msg: InboundMessage, llm: Llm, settings: Settings, store: Store,
                     now: datetime) -> tuple[str, changes.Change | None]:
    if not msg.in_group:
        return "Please write that in the family group, so everyone knows.", None
    both = ["answer every message in the group, always, also without the name",
            "answer only by name, when spoken to"]
    found = await which(words, both, llm)
    if len(found) != 1:
        return ('Write "answer all" and I answer everything here, or "answer by name" and I '
                "answer only when you speak to me."), None
    on = found[0] == 1
    how = ("answer here without my name, except when you write to each other" if on else
           f'answer here only when you write "{settings.name}, …", mention me or reply to me')
    if on == audience.answers_all(store):
        return f"I already {how}.", None
    return f"From now on I would {how}. {changes.SHALL_I}", changes.Change(
        t=now.timestamp(), pages=[], message="", done=f'OK, from now on I {how}. "undo" changes '
        "it back.", answer_all=on)
