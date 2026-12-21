"""Pages a question names: a path like "garden/ideas" or a GitQuire link to a page.

Matching is against the real page list of the brain's wiki and the shared wikis, so a question
can only ever lead to a page the gateway already lets the brain read.
"""

import logging
import re
from urllib.parse import unquote, urlsplit

from .gateway_client import Gateway

log = logging.getLogger(__name__)

MAX_PAGES = 2
MAX_CHARS = 4000
URL = re.compile(r"https?://\S+")
PATHLIKE = re.compile(r"[\wÄÖÜäöüß.-]+(?:/[\wÄÖÜäöüß.-]+)+")


def _norm(path: str) -> str:
    p = unquote(path).strip().strip("/?.,!:;\"'()").lower().removesuffix(".md")
    return re.sub(r"[\s_]+", "-", p)


def candidates(question: str) -> list[str]:
    """Page paths mentioned in a question, most specific first."""
    out: list[str] = []
    rest = question
    for url in URL.findall(question):
        rest = rest.replace(url, " ")
        parts = urlsplit(url.rstrip("?.,!)"))
        # GitQuire links put the page after '#/': …/w/forgejo/owner/Repo/#/garden/todos
        out.append(parts.fragment.lstrip("/") if parts.fragment else parts.path)
    out.extend(PATHLIKE.findall(rest))
    return [c for c in (_norm(c) for c in out) if c]


def _matches(page: str, cand: str) -> bool:
    key = _norm(page)
    return key == cand or cand.endswith("/" + key) or (
        "/" in cand and key.endswith("/" + cand))


async def find(gw: Gateway, question: str) -> list[tuple[str, str]]:
    """(label, content) of the pages the question names, at most MAX_PAGES."""
    cands = candidates(question)
    if not cands:
        return []
    try:
        shared = (await gw.capabilities()).shared_wikis
    except Exception as exc:  # noqa: BLE001
        log.warning("capabilities: %s", exc)
        shared = []
    found: list[tuple[str, str]] = []
    for wiki in [*shared, None]:
        try:
            pages = await (gw.shared_list(wiki) if wiki else gw.wiki_list())
        except Exception as exc:  # noqa: BLE001
            log.warning("page list %s: %s", wiki or "own", exc)
            continue
        for cand in cands:
            for page in pages:
                if not _matches(page, cand):
                    continue
                text = await (gw.shared_page(wiki, page) if wiki else gw.wiki_page(page))
                if text is not None:
                    found.append((f"{wiki or 'own'}:{page.removesuffix('.md')}",
                                  text[:MAX_CHARS]))
                if len(found) >= MAX_PAGES:
                    return found
                break
    return found
