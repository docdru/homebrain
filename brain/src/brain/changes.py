"""Changes to the brain's own wiki pages: showing them first where needed, and undoing them.

A change is worked out completely before anyone is asked: the text of every page before and after.
Only that is written after a yes, and only to pages that still are as they were. The pages from
before stay here for half an hour, so "undo" can put them back.
"""

import json
from collections.abc import Sequence
from datetime import datetime, timedelta

from homebrain_contracts import InboundMessage
from pydantic import BaseModel

from . import audience
from .gateway_client import Gateway, PageChanged
from .people import to_display
from .store import Store

ASKED_PREFIX = "change-asked:"
DONE_PREFIX = "change-done:"
ASKED_MINUTES = 10
UNDO_MINUTES = 30

UNDO = {"undo", "undo that", "undo it", "rückgängig", "rückgängig machen",
        "mach das rückgängig"}
# Said to the brain, these are a yes or no to "Shall I?" too, besides dates.YES and dates.NO.
YES = {"ja gerne", "gerne", "ja klar", "klar", "ja mach das", "mach das", "mach", "ja genau",
       "genau", "sure", "yes sure", "yes do it", "do it", "yes do", "go ahead", "yes go ahead",
       "please do", "yep", "yeah"}
NO = {"no don't", "don't", "don’t", "no don’t", "lieber nicht", "nein lieber nicht", "doch nicht",
      "nicht", "nope", "nö", "stop", "cancel", "abbrechen"}
SHALL_I = 'Shall I? Answer "yes" or "no".'
CHANGED = ("Someone has edited {page} in the meantime, so I changed nothing. Please ask me "
           "again.")


class Page(BaseModel):
    page: str
    # Empty: there was no such page.
    before: str
    # Empty: it is deleted.
    after: str

    @property
    def name(self) -> str:
        return self.page.removesuffix(".md")


class Change(BaseModel):
    t: float
    # In the order they are written.
    pages: list[Page]
    # For the wiki's history, and for the family once it is done.
    message: str
    done: str
    # Not on a page: whether to answer everything in the group.
    answer_all: bool | None = None
    # Who was asked about it, once somebody was.
    asker: str = ""
    # When something else from the same message was saved at once. "undo" then takes back both.
    follows: float | None = None
    # The model proposed new entries from the whole message (rework.py).
    reworked: bool = False


def quote(text: str, limit: int = 300) -> str:
    """The family's text as the brain shows it back, long ones with only start and end."""
    if len(text) > limit:
        text = f"{text[:limit - 100].rstrip()} … {text[-100:].lstrip()}"
    return f"“{text}”"


# One Signal message holds 4000 characters.
MAX_REPLY = 4000
# Of a question: what is left is enough for the other parts of the reply, shortened.
MAX_QUESTION = 2800
TOO_LONG = ("That is too much to show in one message, so I changed nothing. Please name fewer at a "
            "time, or change it in the wiki.")


def fit(parts: Sequence[str], people: dict[str, str], question: str | None = None) -> str:
    """One message out of these. What was done is written by now, so a reply that is too long must
    not fail: the longest parts lose lines from their middle, and keep how they start and end.
    Measured as it is sent, with names (`people`) in place of logins. A `question` comes last
    and is never cut, because a "yes" answers all of it; `ask` limits how long it can be."""
    rows = [p.split("\n") for p in [*parts, question] if p]
    whole = [rows.pop()] if question else []
    cut = "… (too long for one message)"

    def size(part: list[str]) -> int:
        return len(to_display("\n".join(part), people)) + 2

    while rows and sum(map(size, [*rows, *whole])) > MAX_REPLY:
        longest = max(rows, key=size)
        if len(longest) > 3:
            at = len(longest) - 2
            if longest[at] == cut:
                del longest[at - 1]
            else:
                longest[at] = cut
        else:
            i = max(range(len(longest)), key=lambda i: len(to_display(longest[i], people)))
            if len(longest[i]) < 10:  # only names are left, so cutting it gains nothing
                rows.remove(longest)
            else:
                longest[i] = longest[i][:len(longest[i]) * 2 // 3] + " …"
    return "\n\n".join("\n".join(part) for part in [*rows, *whole])


def with_line(before: str, line: str) -> str:
    """The page once this line is added at its end, as the gateway adds it."""
    gap = "" if not before or before.endswith("\n") else "\n"
    return f"{before}{gap}{line.rstrip(chr(10))}\n"


def _chat(msg: InboundMessage) -> str:
    """Only the person who asked can say yes or undo it, in the same chat. In a wiki chat, each of
    its people can."""
    if msg.wiki_chat:
        return f"wiki-chat:{msg.wiki_chat}"
    return f"{'group' if msg.in_group else 'private'}:{msg.sender_id or msg.sender}"


def _get(store: Store, key: str, now: datetime, minutes: int) -> Change | None:
    raw = store.get(key)
    change = Change.model_validate_json(raw) if raw else None
    return change if change and now.timestamp() - change.t <= minutes * 60 else None


def ask(store: Store, msg: InboundMessage, change: Change, question: str, people: dict[str, str],
        follows: bool = False) -> str:
    """Wait for a "yes" to this question, and return it. If the family could not see all of it in
    one message, nothing waits and TOO_LONG is returned. `follows`: something else from this
    message is saved already."""
    if len(to_display(question, people)) > MAX_QUESTION:
        drop(store, msg)  # nor may a "yes" mean an older question
        return TOO_LONG
    if follows and (done := _done(store, msg)):
        change = change.model_copy(update={"follows": done.t})
    change = change.model_copy(update={"asker": msg.sender})
    store.set(ASKED_PREFIX + _chat(msg), change.model_dump_json())
    return question


def asked(store: Store, msg: InboundMessage, now: datetime) -> Change | None:
    return _get(store, ASKED_PREFIX + _chat(msg), now, ASKED_MINUTES)


def asked_someone_else(store: Store, msg: InboundMessage, now: datetime) -> str | None:
    """Who else in the group has a question about a change to answer, the last one."""
    mine = ASKED_PREFIX + _chat(msg)
    others = [c for key in store.keys(f"{ASKED_PREFIX}group:")
              if key != mine and (c := _get(store, key, now, ASKED_MINUTES))]
    return max(others, key=lambda c: c.t).asker or None if others else None


def drop(store: Store, msg: InboundMessage) -> None:
    store.delete(ASKED_PREFIX + _chat(msg))


def _done(store: Store, msg: InboundMessage) -> Change | None:
    raw = store.get(DONE_PREFIX + _chat(msg))
    return Change.model_validate_json(raw) if raw else None


def record(store: Store, msg: InboundMessage, pages: Sequence[Page], now: datetime,
           answer_all: bool | None = None) -> None:
    """Remember what was just written, for "undo". `answer_all`: what that was before."""
    change = Change(t=now.timestamp(), pages=list(pages), message="", done="",
                    answer_all=answer_all)
    store.set(DONE_PREFIX + _chat(msg), change.model_dump_json())


def last(store: Store, msg: InboundMessage, now: datetime) -> list[Page]:
    """The pages that "undo" would put back now."""
    change = _get(store, DONE_PREFIX + _chat(msg), now, UNDO_MINUTES)
    return change.pages if change else []


def joined(pages: Sequence[Page]) -> list[Page]:
    """Two changes to the same page are one, unless someone else edited it between them. Then only
    the first stays: the page is no longer as that left it, so "undo" won't touch it."""
    out: dict[str, Page] = {}
    for p in pages:
        if not (first := out.get(p.page)):
            out[p.page] = p
        elif first.after == p.before:
            out[p.page] = Page(page=p.page, before=first.before, after=p.after)
    return list(out.values())


async def add(page: str, line: str, message: str, msg: InboundMessage, gw: Gateway, store: Store,
              now: datetime) -> None:
    """Add a line at the end of a page. If someone else edits it at the same moment, their edit is
    safe: "undo" only works while the page is exactly as it is expected here."""
    before = await gw.wiki_page(page) or ""
    await gw.wiki_append(page, line, message)
    record(store, msg, [Page(page=page, before=before, after=with_line(before, line))], now)


def switch(on: bool, msg: InboundMessage, store: Store, now: datetime,
           earlier: Sequence[Page] = ()) -> None:
    """Answer everything in the group, or only by name."""
    was = audience.answers_all(store)
    audience.set_answers_all(store, on)
    record(store, msg, earlier, now, answer_all=was)


def forget(store: Store, msg: InboundMessage) -> None:
    """Something else was saved since, which "undo" can't take back. It must not undo an older
    change instead."""
    store.delete(DONE_PREFIX + _chat(msg))


async def carry_out(change: Change, msg: InboundMessage, gw: Gateway, store: Store,
                    now: datetime) -> str:
    drop(store, msg)
    done = _done(store, msg)
    earlier = done.pages if done and change.follows == done.t else []
    if change.answer_all is not None:
        switch(change.answer_all, msg, store, now, earlier)
        return change.done
    written: list[Page] = []
    for p in change.pages:
        try:
            if not p.before:  # there was no such page
                blank = await gw.wiki_page(p.page) or ""
                if blank.strip():
                    raise PageChanged(p.page)
                await gw.wiki_write(p.page, p.after, change.message, replaces=blank)
                written.append(p)
                record(store, msg, joined([*earlier, *written]), now)
                continue
            await _replace(gw, p.page, p.before, p.after, change.message)
        except Exception as exc:
            if not written:
                if isinstance(exc, PageChanged):
                    return CHANGED.format(page=p.name)
                raise
            return (f"Only half of it worked: {' and '.join(w.name for w in written)} is "
                    f"changed, but I could not change {p.name}. Nothing is lost, but some "
                    'entries may be there twice. "undo" takes it back.')
        written.append(p)
        record(store, msg, joined([*earlier, *written]), now)
    return change.done


async def _replace(gw: Gateway, page: str, old: str, new: str, message: str) -> None:
    if new:
        await gw.wiki_write(page, new, message, replaces=old)
    else:
        await gw.wiki_delete(page, message, replaces=old)


async def undo(msg: InboundMessage, gw: Gateway, store: Store, now: datetime) -> str:
    change = _get(store, DONE_PREFIX + _chat(msg), now, UNDO_MINUTES)
    if not change:
        return ("I have nothing to undo. I can take back only the last thing I saved or changed "
                f"for you in this chat, for {UNDO_MINUTES} minutes. Older versions are in the "
                "wiki page's history.")
    # Look at all of them first, so it is all or nothing if someone edited one.
    for p in change.pages:
        if (await gw.wiki_page(p.page) or "") != p.after:
            return (f"Someone has edited {p.name} since, so I left everything as it is. The "
                    "older version is in the page's history in the wiki.")
    left = list(change.pages)
    # The last one first: until the end, entries are there twice rather than missing.
    while left:
        p = left[-1]
        try:
            if p.after:
                await _replace(gw, p.page, p.after, p.before, f"Undo: {msg.sender}")
            elif p.before:
                await gw.wiki_write(p.page, p.before, f"Undo: {msg.sender}", replaces="")
        except PageChanged:
            return (f"Someone is editing {p.name} right now, so I stopped. Please check it in "
                    "the wiki.")
        left.pop()
        record(store, msg, left, now, change.answer_all)
    forget(store, msg)
    out = ["Undone."]
    if was := [p.name for p in change.pages if p.before]:
        out.append(f"{' and '.join(was)} is as it was before.")
    if new := [p.name for p in change.pages if not p.before]:
        out.append(f"{' and '.join(new)} is gone again, because it was new.")
    if change.answer_all is not None:
        audience.set_answers_all(store, change.answer_all)
        out.append("I answer everything in the group again." if change.answer_all else
                   "In the group, I answer only when you speak to me again.")
    return " ".join(out)


def prune(store: Store, now: datetime) -> None:
    """Page texts don't stay in the brain's own store longer than needed."""
    for prefix, minutes in ((ASKED_PREFIX, ASKED_MINUTES), (DONE_PREFIX, UNDO_MINUTES)):
        for key in store.keys(prefix):
            if json.loads(store.get(key) or "{}").get("t", 0) < (
                    now - timedelta(minutes=minutes)).timestamp():
                store.delete(key)
