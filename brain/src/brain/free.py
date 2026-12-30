"""The free steps (assistant.py) in a private chat, if BRAIN_FREE_STEPS is "private".

Most messages are simple: a question, "show the todos", one reminder. For those the first, quick
call of understand.py is enough, and today's code answers or saves them. Everything else goes to
the free steps, which take longer: several things at once, changes, merging, a correction, or
something that goes on from what was said before.
"""

import asyncio
import logging
import re
from collections import Counter
from datetime import datetime

from homebrain_contracts import InboundMessage

from . import assistant, changes, wishes
from .gateway_client import Gateway
from .llm import Llm, LlmError
from .settings import Settings
from .store import Store
from .understand import HARMLESS, Situation, Understood, from_message, is_long

log = logging.getLogger(__name__)

# After this it gives up. Nothing is written until it is done.
SECONDS = 120
TOO_SLOW = ("That took me too long, so I changed nothing. Please ask me again, or for a smaller "
            "part of it.")
# What the free steps can't do: documents and lists that wait, and how it answers in the group.
ONLY_CODE = {"read_document", "make_dates_set", "reply_to_list", "switch_answering"}
READS = HARMLESS - {"not_possible"}
# More words around what to save than these can mean something else as well.
MAX_AROUND = 7
# It goes on from something said before, which the quick step doesn't know in full.
_GOES_ON = re.compile(r"^\W*(?:no|nope|not|nein|nee|nicht|doch|and|und|also|auch|but|aber|or|oder|"
                      r"actually|sorry|instead|stattdessen|lieber|rather|then|dann|same|the same|"
                      r"genauso|ebenso)\b", re.IGNORECASE)
# The quick step has no name for forgetting the chat, and could take it for "undo" or a question.
_FORGETS = re.compile(r"\b(?:forget|clear|erase|delete|reset|afresh|vergiss|vergessen|lösch\w*|"
                      r"leer\w*|von vorne?)\b", re.IGNORECASE)
# A todo with a last day needs its "due:".
_BY_WHEN = re.compile(r"\d|\b(?:until|till|by|before|bis|vor|due|today|tonight|tomorrow|heute|"
                      r"morgen|übermorgen|week|woche|month|monat|(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
                      r"montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag)s?\b",
                      re.IGNORECASE)


# Has a fixed name and is in an app of its own. The free steps would put it on the todo list.
_SHOPPING = re.compile(r"\b(?:shopping[ -]?(?:list|app)|einkaufs(?:liste|zettel|app))\b",
                       re.IGNORECASE)


def wants(got: Understood | None) -> list[str]:
    """What the quick step found that belongs on the brain's pages."""
    return [f'{a.do} "{a.words}"' for a in (got.actions if got else [])
            if a.do not in HARMLESS | ONLY_CODE | {"undo"}]


def on(settings: Settings, msg: InboundMessage) -> bool:
    return settings.free_steps == "private" and not msg.in_group


def _open(chat: list[dict]) -> bool:
    """Whether the last thing the brain said was, or had, a question."""
    return bool(chat) and bool(chat[-1].get("asks"))


def waits(store: Store, settings: Settings, msg: InboundMessage, chat: list[dict]
          ) -> bool:
    """Then "yes" or "ok" is an answer, not small talk."""
    return on(settings, msg) and _open(chat)


def is_simple(got: Understood, text: str, where: Situation, chat: list[dict]) -> bool:
    """Whether the quick step understood all of it, and today's code can do it at once. If in
    doubt it is not: the free steps are slower, but see the pages and the chat."""
    do = {a.do for a in got.actions}
    if do & ONLY_CODE or ("merge_sets" in do and (where.list_entries or where.dates_offered)):
        return True  # not simple, but only that code can do it
    if not do or _FORGETS.search(text):
        return False
    answers_us = where.asked or _open(chat)
    if do == {"not_possible"} and _SHOPPING.search(text):
        return True
    if do <= READS:
        # Telling something is no question: maybe a correction, or something to remember.
        return "answer" not in do or "?" in text or (
            not answers_us and bool(wishes.ASKS.search(text)))
    if len(got.actions) > 1:
        return False
    action = got.actions[0]
    if action.do == "undo":
        return True
    if action.do not in wishes.SAVES or answers_us or _GOES_ON.match(text):
        return False
    if action.do == "todo" and _BY_WHEN.search(text):
        return False
    if wishes.vague(action.words) or not from_message(action.words, text):
        return False
    words = re.findall(r"\w+", action.words.casefold())
    around = Counter(re.findall(r"\w+", text.casefold())) - Counter(words)
    return is_long(text) or around.total() <= MAX_AROUND


async def work(text: str, got: Understood | None, chat: list[dict], msg: InboundMessage,
               gw: Gateway, llm: Llm, settings: Settings, now: datetime
               ) -> assistant.Outcome | None:
    """None if the model gave nothing usable. Then today's code is left."""
    asks = got is not None and any(a.do in READS for a in got.actions) and len(got.actions) > 1
    try:
        async with asyncio.timeout(SECONDS):
            return await assistant.work(
                text, msg.sender, gw, llm, settings, now, [(t["who"], t["text"]) for t in chat],
                about=assistant.PRIVATE.format(sender=msg.sender)
                + (f" {assistant.ANSWERED}" if asks else ""), wants=wants(got))
    except TimeoutError:
        log.warning("message %s: the free steps took too long", msg.id)
        return assistant.Outcome(TOO_SLOW)
    except LlmError:  # what the model wrote can hold family data, so it isn't logged
        log.warning("message %s: no usable step", msg.id)
        return None


async def carry_out(out: assistant.Outcome, msg: InboundMessage, gw: Gateway, settings: Settings,
                    store: Store, now: datetime) -> tuple[list[str], str | None]:
    """Do it, or ask. Returns the parts of the reply, and the question that waits for a "yes"."""
    if out.say is not None:
        changes.drop(store, msg)  # a "yes" is about what is said now
    if not out.change:
        return [out.say] if out.say else [], None
    if out.ask:
        asked = changes.ask(store, msg, out.change, f"{out.say}\n{changes.SHALL_I}",
                            settings.people)
        return ([asked], None) if asked == changes.TOO_LONG else ([], asked)
    changes.forget(store, msg)
    return [await changes.carry_out(out.change, msg, gw, store, now)], None


def rest(got: Understood | None) -> Understood:
    """What is only to be shown or answered, beside what the free steps did."""
    if not got or len(got.actions) < 2:  # a request that was taken for a question
        return Understood(for_me=True)
    return got.model_copy(update={"actions": [
        a for a in got.actions if a.do in READS
        and (a.do != "answer" or wishes.asks_too(got.actions))]})
