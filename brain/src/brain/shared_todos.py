"""Open items from wikis shared read-only with the brain (for example the family wiki).

Items with a due date go into the brief and are posted when due (SHARED_DUE=all). Items without
one never come up on their own: "todos" lists them, and a question to the brain gets the ones
that fit it. The brain cannot change these pages, so items are ticked off in the wiki itself.
"""

import logging

from . import todos as todo_mod
from .gateway_client import Gateway
from .settings import Settings

log = logging.getLogger(__name__)

MAX_FOR_QUESTION = 60


def label(wiki: str, path: str) -> str:
    """How a shared page is named in messages and in Todo.page: 'family:Lists/Trip.md'."""
    return f"{wiki}:{path}"


def is_shared(page: str) -> bool:
    return ":" in page


def where(item: todo_mod.Todo) -> str:
    return f" ({item.page.removesuffix('.md')})" if is_shared(item.page) else ""


async def open_items(gw: Gateway) -> list[todo_mod.Todo]:
    """Every open item in every shared wiki."""
    items: list[todo_mod.Todo] = []
    for wiki in (await gw.capabilities()).shared_wikis:
        try:
            hits = await gw.shared_tasks(wiki)
        except Exception as exc:  # noqa: BLE001 - the brain's own items still work
            log.warning("shared wiki %s tasks: %s", wiki, exc)
            continue
        for hit in hits:
            items.extend(i for i in todo_mod.parse(label(wiki, hit.path), hit.line)
                         if not i.done)
    return items


async def due_items(gw: Gateway, settings: Settings) -> list[todo_mod.Todo]:
    if settings.shared_due == "off":
        return []
    return [i for i in await open_items(gw) if i.due]


def for_question(items: list[todo_mod.Todo], terms: list[str]) -> list[todo_mod.Todo]:
    """Items whose page or text matches the question come first; the model picks what fits."""
    def score(item: todo_mod.Todo) -> int:
        page, text = item.page.lower(), item.text.lower()
        return -sum(2 * (t in page) + (t in text) for t in terms)
    return sorted(items, key=score)[:MAX_FOR_QUESTION]
