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
    before: str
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


def quote(text: str, limit: int = 300) -> str:
    """The family's text as the brain shows it back, long ones with only start and end."""
    if len(text) > limit:
        text = f"{text[:limit - 100].rstrip()} … {text[-100:].lstrip()}"
    return f"“{text}”"


def with_line(before: str, line: str) -> str:
    """The page once this line is added at its end, as the gateway adds it."""
    gap = "" if not before or before.endswith("\n") else "\n"
    return f"{before}{gap}{line.rstrip()}\n"


def _chat(msg: InboundMessage) -> str:
    """Only the person who asked can say yes or undo it, in the same chat."""
    return f"{'group' if msg.in_group else 'private'}:{msg.sender_id or msg.sender}"


def _get(store: Store, key: str, now: datetime, minutes: int) -> Change | None:
    raw = store.get(key)
    change = Change.model_validate_json(raw) if raw else None
    return change if change and now.timestamp() - change.t <= minutes * 60 else None


def ask(store: Store, msg: InboundMessage, change: Change) -> None:
    store.set(ASKED_PREFIX + _chat(msg), change.model_dump_json())


def asked(store: Store, msg: InboundMessage, now: datetime) -> Change | None:
    return _get(store, ASKED_PREFIX + _chat(msg), now, ASKED_MINUTES)


def drop(store: Store, msg: InboundMessage) -> None:
    store.delete(ASKED_PREFIX + _chat(msg))


def record(store: Store, msg: InboundMessage, pages: Sequence[Page], now: datetime) -> None:
    """Remember what was just written, for "undo"."""
    change = Change(t=now.timestamp(), pages=list(pages), message="", done="")
    store.set(DONE_PREFIX + _chat(msg), change.model_dump_json())


def last(store: Store, msg: InboundMessage, now: datetime) -> list[Page]:
    """The pages that "undo" would put back now."""
    change = _get(store, DONE_PREFIX + _chat(msg), now, UNDO_MINUTES)
    return change.pages if change else []


def joined(pages: Sequence[Page]) -> list[Page]:
    """Two changes to the same page are one."""
    out: dict[str, Page] = {}
    for p in pages:
        before = out[p.page].before if p.page in out else p.before
        out[p.page] = Page(page=p.page, before=before, after=p.after)
    return list(out.values())


async def add(page: str, line: str, message: str, msg: InboundMessage, gw: Gateway, store: Store,
              now: datetime) -> None:
    """Add a line at the end of a page. If someone else edits it at the same moment, their edit is
    safe: "undo" only works while the page is exactly as it is expected here."""
    before = await gw.wiki_page(page) or ""
    await gw.wiki_append(page, line, message)
    record(store, msg, [Page(page=page, before=before, after=with_line(before, line))], now)


def switch(on: bool, msg: InboundMessage, store: Store, now: datetime) -> None:
    """Answer everything in the group, or only by name."""
    was = audience.answers_all(store)
    audience.set_answers_all(store, on)
    store.set(DONE_PREFIX + _chat(msg), Change(
        t=now.timestamp(), pages=[], message="", done="", answer_all=was).model_dump_json())


def forget(store: Store, msg: InboundMessage) -> None:
    """Something else was saved since, which "undo" can't take back. It must not undo an older
    change instead."""
    store.delete(DONE_PREFIX + _chat(msg))


async def carry_out(change: Change, msg: InboundMessage, gw: Gateway, store: Store,
                    now: datetime) -> str:
    drop(store, msg)
    if change.answer_all is not None:
        switch(change.answer_all, msg, store, now)
        return change.done
    written: list[Page] = []
    for p in change.pages:
        try:
            if not p.before:  # there was no such page
                if (await gw.wiki_page(p.page) or "").strip():
                    raise PageChanged(p.page)
                await gw.wiki_write(p.page, p.after, change.message)
                written.append(p)
                record(store, msg, written, now)
                continue
            await gw.wiki_write(p.page, p.after, change.message, replaces=p.before)
        except Exception as exc:
            if not written:
                if isinstance(exc, PageChanged):
                    return CHANGED.format(page=p.name)
                raise
            return (f"Only half of it worked: {' and '.join(w.name for w in written)} is "
                    f"changed, but I could not change {p.name}. Nothing is lost, but some "
                    'entries may be there twice. "undo" takes it back.')
        written.append(p)
        record(store, msg, written, now)
    return change.done


async def undo(msg: InboundMessage, gw: Gateway, store: Store, now: datetime) -> str:
    change = _get(store, DONE_PREFIX + _chat(msg), now, UNDO_MINUTES)
    if not change:
        return ("I have nothing to undo. I can take back only the last thing I saved or changed "
                f"for you in this chat, for {UNDO_MINUTES} minutes. Older versions are in the "
                "wiki page's history.")
    if change.answer_all is not None:
        audience.set_answers_all(store, change.answer_all)
        forget(store, msg)
        return ("Undone. I answer everything in the group again." if change.answer_all else
                "Undone. In the group, I answer only when you speak to me again.")
    # Look at all of them first, so it is all or nothing if someone edited one.
    for p in change.pages:
        if await gw.wiki_page(p.page) != p.after:
            return (f"Someone has edited {p.name} since, so I left everything as it is. The "
                    "older version is in the page's history in the wiki.")
    left = list(change.pages)
    # The last one first: until the end, entries are there twice rather than missing.
    while left:
        p = left[-1]
        try:
            await gw.wiki_write(p.page, p.before, f"Undo: {msg.sender}", replaces=p.after)
        except PageChanged:
            return (f"Someone is editing {p.name} right now, so I stopped. Please check it in "
                    "the wiki.")
        left.pop()
        if left:
            record(store, msg, left, now)
        else:
            forget(store, msg)
    return f"Undone. {' and '.join(p.name for p in change.pages)} is as it was before."


def prune(store: Store, now: datetime) -> None:
    """Page texts don't stay in the brain's own store longer than needed."""
    for prefix, minutes in ((ASKED_PREFIX, ASKED_MINUTES), (DONE_PREFIX, UNDO_MINUTES)):
        for key in store.keys(prefix):
            if json.loads(store.get(key) or "{}").get("t", 0) < (
                    now - timedelta(minutes=minutes)).timestamp():
                store.delete(key)
