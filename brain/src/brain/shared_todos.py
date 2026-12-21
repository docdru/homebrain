"""Open items from wikis shared read-only with the brain (for example the family wiki).

The gateway hands over every open '- [ ]' line; which ones count is decided here:
SHARED_TODO_PAGES picks the pages whose items "todos" and the brief list, and SHARED_DUE
whether items with a due date anywhere get into the brief and reminders. The brain cannot
change these pages, so items are ticked off in the wiki itself.
"""

import logging

from . import todos as todo_mod
from .gateway_client import Gateway
from .settings import Settings

log = logging.getLogger(__name__)


def label(wiki: str, path: str) -> str:
    """How a shared page is named in messages and in Todo.page: 'family:Lists/Trip.md'."""
    return f"{wiki}:{path}"


def is_shared(page: str) -> bool:
    return ":" in page


def _listed(wiki: str, path: str, settings: Settings) -> bool:
    for prefix in settings.shared_todo_pages:
        if prefix == "*":
            return True
        w, sep, rest = prefix.partition(":")
        if sep:
            if w == wiki and (rest in {"", "*"} or path.startswith(rest)):
                return True
        elif path.startswith(prefix):
            return True
    return False


async def collect(gw: Gateway, settings: Settings) -> tuple[list[todo_mod.Todo],
                                                           list[todo_mod.Todo]]:
    """Returns (items to list, items with a due date to remind of)."""
    if not settings.shared_todo_pages and settings.shared_due == "off":
        return [], []
    listed: list[todo_mod.Todo] = []
    due: list[todo_mod.Todo] = []
    for wiki in (await gw.capabilities()).shared_wikis:
        try:
            hits = await gw.shared_tasks(wiki)
        except Exception as exc:  # noqa: BLE001 - the brain's own items still work
            log.warning("shared wiki %s tasks: %s", wiki, exc)
            continue
        for hit in hits:
            for item in todo_mod.parse(label(wiki, hit.path), hit.line):
                if item.done:
                    continue
                on_list = _listed(wiki, hit.path, settings)
                if on_list:
                    listed.append(item)
                if item.due and (settings.shared_due == "all"
                                 or (settings.shared_due == "listed" and on_list)):
                    due.append(item)
    return listed, due
