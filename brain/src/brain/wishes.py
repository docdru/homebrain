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

from . import (
    audience,
    changes,
    conventions,
    datelists,
    dates,
    entries,
    listreplies,
    papers,
    people,
    reminders,
    rework,
)
from . import todos as todo_mod
from .gateway_client import Gateway
from .llm import Llm
from .settings import Settings
from .store import Store
from .understand import (
    Action,
    Situation,
    Understood,
    from_message,
    is_long,
    may,
    which,
)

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
# The model proposes the new entries from the whole message. Merging comes first.
REWORKS = ("merge_sets", "rework_set")
SAVES = {"note": "note", "todo": "todo", "reminder": "remind"}

NOT_UNDERSTOOD = ("I could not work out what you want just now. Please try again, or use one of "
                  'these, which always work: "note: …", "todo: …", "remind: Friday 9:00 …", '
                  '"todos", "reminders", "dates", "help".')
NOT_POSSIBLE = ("I can't do that. I can change only what I keep myself: notes, todos, reminders, "
                "facts and saved dates. I can't change a calendar, the shopping list or your own "
                "wikis, and I can't write to others, call, book or buy anything.")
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
                    store: Store, now: datetime, addressed: bool = True) -> Situation:
    """`addressed`: it is said to the brain."""
    try:
        members = (await gw.capabilities()).members
    except Exception:  # noqa: BLE001 - the names only help
        members = []
    return Situation(
        name=settings.name, sender=msg.sender,
        members=sorted({*members, *settings.people} - {settings.name}),
        private=not msg.in_group, addressed=addressed,
        list_entries=sum(len(p.items) for p in papers.pending(store, msg, now)),
        dates_offered=sum(len(o.lines) for o in dates.offers(store, msg, now)),
        asked=changes.asked(store, msg, now) is not None,
        shared=[(s.kind, 0 if s.id == msg.id else max(1, int((now.timestamp() - s.t) // 60)))
                for s in papers.shared_lately(store, msg, now)],
        earlier=earlier,
        heard=audience.recent(store, now) if msg.in_group else ())


def vague(words: str) -> bool:
    """ "that": it says nothing without what was said before."""
    return all(w in _VAGUE for w in re.findall(r"\w+", words.casefold()))


def _to_save(action: Action, text: str, alone: bool) -> tuple[str, bool]:
    """The words to save as they are in the message, and whether that is certain."""
    words = action.words.strip()
    if vague(words):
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
    # These read the whole message, so what looks like a second one belongs to the first.
    first = next((a for do in REWORKS for a in got.actions if a.do == do), None)
    wanted = [a for a in got.actions if a.do not in REWORKS or a is first or is_long(text)]
    actions, more = wanted[:MAX_ACTIONS], wanted[MAX_ACTIONS:]
    if not actions and where.asked:
        out.done.append('My question from before is still open. Please answer "yes" or "no".')
        return out
    saved: list[changes.Page] = []
    to_ask: list[Action] = []
    for a in actions:
        how = may(a.do, where)
        if how == "ignore":
            continue
        if a.do == "answer":
            out.answer = True
        elif a.do == "change_entry" or (how == "ask" and not (
                a.do == "merge_sets" and (where.list_entries or where.dates_offered))):
            to_ask.append(a)
        else:
            try:
                await _do(a, text, len(actions) == 1, msg, run, out, saved, to_ask, gw, llm,
                          settings, store, now)
            except Exception as exc:
                if not out.done:
                    raise
                log.warning("message %s, one of several requests: %s", msg.id, type(exc).__name__)
                out.done.append("The rest did not work. Please ask me for it again.")
                break
    if saved and not any('"undo"' in d for d in out.done):
        out.done.append('"undo" takes it back.')
    for a in to_ask:
        if out.question:
            more.append(a)
            continue
        try:
            shown, change, sure = await _worked_out(a, text, len(actions) == 1, msg, gw, llm,
                                                    settings, store, now)
            if change and sure:
                before = list(saved)
                changes.forget(store, msg)
                shown, change = await changes.carry_out(change, msg, gw, store, now), None
                _keep_undo(before, saved, msg, store, now)
        except Exception as exc:
            if not out.done:
                raise
            log.warning("message %s, one of several requests: %s", msg.id, type(exc).__name__)
            shown, change = "The rest did not work. Please ask me for it again.", None
        if change:
            shown = changes.ask(store, msg, change, shown, settings.people, follows=bool(saved))
        if change and shown != changes.TOO_LONG:
            out.question = shown
            if change.reworked and not asks_too(actions):
                out.answer = False  # "join them …" was taken for a question of its own
        else:
            out.done.append(shown)
    if more:
        left = ", ".join(changes.quote(a.words, 100) if a.words else a.do.replace("_", " ")
                         for a in more)
        out.done.append(f"That was too much at once for me. Please ask me again for: {left}.")
    if not actions:
        out.answer = True  # "thank you for that"
    return out


# Asking for an answer: "when is …", "tell me about …", "is the party in there"
ASKS = re.compile(r"\b(?:who|what|when|where|which|why|how|tell|show|say|explain|list|find|check|"
                   r"wer|was|wann|wo|wohin|woher|welche[rsnm]?|warum|wieso|wie|wieviele?|sage?|"
                   r"zeige?|nenne?|erkläre?|such|suche|schau|prüfe?)\b|"
                   r"^(?:is|are|do|does|did|has|have|ist|sind|hat|haben|gibt)\b", re.IGNORECASE)
# What `rework` does with entries.
_CHANGES = re.compile(r"\b(?:merg|join|combin|shorten|reword|renam|leav|remov|delet|drop|keep|"
                      r"mov|put|sort|make|making|zusammen|verbind|kürz|umbenenn|lass|weglass|entfern|"
                      r"lösch|behalt|verschieb|mach)\w*", re.IGNORECASE)


def asks_too(actions: list[Action]) -> bool:
    """Whether there is something to answer beside a change of a set of dates. The model said so;
    only if its words are clearly one more thing to do with the entries ("join those on the same
    date"), they belong to the change."""
    words = next((a.words.strip() for a in actions if a.do == "answer"), None)
    return words is not None and (bool(ASKS.search(words)) or not _CHANGES.search(words))


def _keep_undo(before: list[changes.Page], saved: list[changes.Page], msg: InboundMessage,
               store: Store, now: datetime) -> None:
    """One "undo" for everything in this message."""
    saved[:] = changes.joined([*before, *changes.last(store, msg, now)])
    if saved:
        changes.record(store, msg, saved, now)


def _all_of_it(a: Action, text: str, alone: bool) -> str:
    """The words for a second call. The whole message, if it is only about this."""
    return text if (alone and not is_long(text)) or not a.words.strip() else a.words


def _all_said(a: Action, text: str) -> str:
    """Also what they say in another sentence, such as what to do with the entries of two sets."""
    return a.words if is_long(text) and a.words.strip() else text


async def _add_waiting(words: str, msg: InboundMessage, gw: Gateway, llm: Llm, settings: Settings,
                       store: Store, now: datetime) -> str | None:
    """ "Merge this with School dates", about dates the brain just showed. None if they mean two
    saved sets."""
    sets = [s for s in await dates.load(gw, settings) if s.dates]
    found = await which(words, [s.name for s in sets], llm) if sets else []
    if len(found) > 1:
        return None
    if not found:
        have = f"I have: {', '.join(s.name for s in sets)}." if sets else "I have none yet."
        return f"Which set should I add them to? {have}"
    name = sets[found[0] - 1].name
    out = []
    if papers.pending(store, msg, now):
        out.append(await papers.save(papers.Choice(save=True, todos=False), msg, gw, settings,
                                     store, now, name=name))
    if dates.offers(store, msg, now):
        before = changes.last(store, msg, now) if out else []
        out.append(await dates.save(name, msg, gw, settings, store, now, add_only=True))
        changes.record(store, msg, changes.joined([*before, *changes.last(store, msg, now)]), now)
    return "\n".join(out)


async def _do(a: Action, text: str, alone: bool, msg: InboundMessage,
              run: Callable[[str, str], Awaitable[str | None]], out: Outcome,
              saved: list[changes.Page], to_ask: list[Action], gw: Gateway, llm: Llm,
              settings: Settings, store: Store, now: datetime) -> None:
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
                _keep_undo(before, saved, msg, store, now)
            if a.do != "reminder":  # that reply already says what and when
                reply = f"{a.do.capitalize()}: {changes.quote(words)}\n{reply}"
            out.done.append(reply or "")
    elif a.do == "undo":
        out.done.append(await run("undo", "") or "")
        saved.clear()
    elif a.do == "reply_to_list":
        before = list(saved)
        changes.forget(store, msg)
        try:
            out.done.append(await listreplies.answer(_all_of_it(a, text, alone), text, msg, gw,
                                                     llm, settings, store, now))
        finally:
            _keep_undo(before, saved, msg, store, now)
    elif a.do == "merge_sets":
        before = list(saved)
        changes.forget(store, msg)
        try:
            reply = await _add_waiting(_all_of_it(a, text, alone), msg, gw, llm, settings, store,
                                       now)
        finally:
            _keep_undo(before, saved, msg, store, now)
        if reply:
            out.done.append(reply)
        else:
            to_ask.append(a)
    elif a.do == "read_document":
        found = await papers.pick(_all_of_it(a, text, alone), msg, llm, store, now)
        out.done.append(found if isinstance(found, str) else await papers.read(
            found, text, msg, gw, llm, settings, store, now))
    elif a.do == "make_dates_set":
        wanted = await datelists.request(text, msg, llm, store, now, sure=True)
        if wanted:
            out.done.append(await datelists.offer(wanted, msg, gw, llm, settings, store, now))
        else:  # the closer look says that it is something else
            out.answer = True
    else:
        out.done.append(NOT_POSSIBLE)


async def _worked_out(a: Action, text: str, alone: bool, msg: InboundMessage, gw: Gateway,
                      llm: Llm, settings: Settings, store: Store, now: datetime
                      ) -> tuple[str, changes.Change | None, bool]:
    """What to say, the change if there is one, and whether it needs no yes after all."""
    if a.do == "change_entry":
        return await entries.change(_all_of_it(a, text, alone), msg, gw, llm, settings, now)
    return *await _to_ask(a, text, alone, msg, gw, llm, settings, store, now), False


async def _to_ask(a: Action, text: str, alone: bool, msg: InboundMessage, gw: Gateway, llm: Llm,
                  settings: Settings, store: Store, now: datetime
                  ) -> tuple[str, changes.Change | None]:
    words = a.words.strip() or text
    if a.do == "cancel_reminder":
        return await reminders.cancelling_said(words, gw, llm, settings, store, now)
    if a.do in REWORKS:
        said, change = await rework.said(_all_said(a, text), msg, gw, llm, settings, now,
                                         merge=a.do == "merge_sets")
        if dates.offers(store, msg, now) or papers.pending(store, msg, now):
            said = f"{rework.WAITING}\n{said}"
        return said, change
    if a.do == "remove_set":
        return await dates.removing_said(words, msg, gw, llm, settings, now)
    if a.do == "switch_answering":
        return await _switching(words, msg, llm, settings, store, now)
    if a.do == "rename_set":
        return await dates.renaming_said(_all_of_it(a, text, alone), msg, gw, llm, settings, now)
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
