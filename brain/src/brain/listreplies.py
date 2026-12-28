"""An answer in free wording to a list the brain showed: dates and todos from a document
(papers.py), or a set of dates (dates.py). The short answers ("save 1 3") need no model.

The model says which numbers are meant and how to keep them (`understand.list_reply`); code turns
that into the same choice a short answer makes.
"""

from dataclasses import replace
from datetime import datetime

from homebrain_contracts import InboundMessage

from . import changes, dates, papers
from .gateway_client import Gateway
from .llm import Llm
from .settings import Settings
from .store import Store
from .understand import ListReply, list_reply, said

UNCLEAR = ("I'm not sure which ones you mean. Please answer with \"save all\", \"save 1 3\", "
           '"save all with reminders" or "discard".')
UNCLEAR_SET = ('Please answer with "save dates", "save dates as <name>", "save with reminders" '
               'or "discard dates".')
NAME = 'What should the set be called? Please write "save dates as <name>".'


async def answer(words: str, text: str, msg: InboundMessage, gw: Gateway, llm: Llm,
                 settings: Settings, store: Store, now: datetime) -> str:
    """`text`: the whole message, which a new name must be in."""
    waiting, offers = papers.pending(store, msg, now), dates.offers(store, msg, now)
    # With both, numbers and names are about the newer one.
    for_papers = bool(waiting) and (
        not offers or max(p.t for p in waiting) >= max(o.t for o in offers))
    if for_papers:
        items = [i for p in waiting for i in p.items]
        numbers = [i.n for i in items]
        titles = [i.shown.split(". ", 1)[1] for i in items]
    else:
        found = [d for o in offers for d in dates.offered(o)]
        numbers = list(range(1, len(found) + 1))
        titles = [f"{d.sign or '📅'} {d.line[2:].replace(f'{d.sign} ', '', 1)}" for d in found]
    r = await list_reply(words, titles, llm, numbers)
    name = ""
    if r.name:
        if not said(r.name, text):
            return NAME
        name = dates.clean(r.name).strip(" .,:;!?\"'“”„")[:60]
    if r.decision == "unclear":
        return UNCLEAR if for_papers else UNCLEAR_SET
    everything = not r.numbers and r.kind == "as_listed" and not name
    if r.decision == "discard":
        if r.numbers and set(r.numbers) != set(numbers):
            return papers.leave_out(r.numbers, msg, store, now) if for_papers else UNCLEAR_SET
        done = [papers.discard(msg, store) if for_papers else dates.discard(msg, store, now)]
        if everything and waiting and offers:
            dates.discard(msg, store, now)
            papers.discard(msg, store)
        return done[0]
    if for_papers:
        done = [await papers.save(_choice(r, items), msg, gw, settings, store, now, name)]
        if (r.days_before is not None or r.at) and any(
                i.todo and i.day for i in items if not r.numbers or i.n in r.numbers):
            done.append("Todos with a last day I always post a week before and the evening before.")
        if everything and offers:
            done.append(await _save_set(r, name, msg, gw, settings, store, now))
    else:
        done = [await _save_set(r, name, msg, gw, settings, store, now)]
        if everything and waiting:
            done.append(await papers.save(_choice(r, []), msg, gw, settings, store, now))
    return "\n".join(done)


def _choice(r: ListReply, items: list[papers.Item]) -> papers.Choice:
    only = frozenset(r.numbers)
    # An open deadline that is important to them is one they want.
    want = r.kind == "want" or (r.kind == "important" and any(
        i.deadline for i in items if i.n in only))
    move: dict[int | None, bool] = {}
    if r.kind in {"important", "optional"} and not want:
        move = dict.fromkeys(only or [None], r.kind == "optional")
    return papers.Choice(save=True, only=only, move=move, want=want, as_dates=r.kind == "as_dates",
                         remind=r.remind or r.days_before is not None or r.at is not None,
                         days_before=r.days_before, at=r.at, explicit=True)


async def _save_set(r: ListReply, name: str, msg: InboundMessage, gw: Gateway, settings: Settings,
                    store: Store, now: datetime) -> str:
    """A set of dates, or some of it."""
    n = 0
    todos: list[str] = []
    kept: list[dates.Offer] = []
    total = 0
    remind = r.remind or r.days_before is not None or r.at is not None
    for o in dates.offers(store, msg, now):
        lines: list[str] = []
        for d in dates.offered(o):
            n += 1
            total += 1
            if r.numbers and n not in r.numbers:
                continue
            if r.kind == "optional":
                d = replace(d, sign=dates.IDEA)
            elif d.sign == dates.OPEN and (r.kind == "want" or (
                    r.kind == "important" and r.numbers)):
                d = replace(d, sign=dates.TAKEN)
                todos.append(dates.todo_line(d.title, d.day, d.at, name or o.name))
            elif r.kind in {"important", "want"} and d.sign != dates.TAKEN:
                d = replace(d, sign="")
            if remind and d.sign != dates.TAKEN:
                d = replace(d, reminders=dates.remind_at(d.day, now, settings, r.days_before, r.at)
                            or d.reminders)
            lines.append(d.line)
        if lines:
            kept.append(o.model_copy(update={"lines": lines}))
    some = sum(len(o.lines) for o in kept) < total
    if name and (len(kept) > 1 or dates.reserved(name)):  # says why not, and keeps the offers
        return await dates.save(name, msg, gw, settings, store, now)
    before = dates.offers(store, msg, now)
    dates.set_offers(store, msg, kept)
    try:
        # Only some of them say nothing about the others, which may be saved already.
        out = await dates.save(name, msg, gw, settings, store, now, add_only=some)
    except Exception:
        left = {o.source for o in dates.offers(store, msg, now)}
        dates.set_offers(store, msg, [o for o in before if o.source in left])
        raise
    if todos:
        pages = changes.last(store, msg, now)
        await changes.add(settings.todo_pages[0], "\n".join(todos), f"Todos from {msg.sender}",
                          msg, gw, store, now)
        changes.record(store, msg, changes.joined([*pages, *changes.last(store, msg, now)]), now)
        out = f"{dates.count(len(todos), 'deadline is', 'deadlines are')} on the todo list.\n{out}"
    return out
