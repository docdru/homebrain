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
# Every segment needs two letters, so "24/7" or "1/2" is not a page.
_SEG = r"(?=[\w.-]*[A-Za-zÄÖÜäöüß][\w.-]*[A-Za-zÄÖÜäöüß])[\wÄÖÜäöüß.-]+"
PATHLIKE = re.compile(rf"(?<![\w/]){_SEG}(?:/{_SEG})+(?![\w/])")
# Common word pairs that look like paths.
NOT_PAGES = {"and/or", "und/oder", "input/output", "on/off", "yes/no", "ja/nein"}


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
        # Only GitQuire page links, which put the page after '#/':
        # …/w/forgejo/owner/Repo/#/garden/todos
        if parts.fragment.startswith("/"):
            out.append(parts.fragment.lstrip("/"))
    out.extend(PATHLIKE.findall(rest))
    return [c for c in (_norm(c) for c in out) if c and c not in NOT_PAGES]


def _matches(page: str, cand: str) -> bool:
    key = _norm(page)
    return key == cand or cand.endswith("/" + key) or (
        "/" in cand and key.endswith("/" + cand))


async def find(gw: Gateway, question: str, shared: list[str]) -> list[tuple[str, str]]:
    """(label, content) of the pages the question names, at most MAX_PAGES; `shared` are
    the readable shared wikis."""
    cands = candidates(question)
    if not cands:
        return []
    found: list[tuple[str, str]] = []
    for wiki in [*shared, None]:
        try:
            pages = await (gw.shared_list(wiki) if wiki else gw.wiki_list())
        except Exception as exc:  # noqa: BLE001
            log.warning("page list (%s): %s", "shared" if wiki else "own", exc)
            continue
        for cand in cands:
            # An exact match first, then the shortest path that ends with the candidate.
            matching = sorted((p for p in pages if _matches(p, cand)),
                              key=lambda p: (_norm(p) != cand, len(p)))
            for page in matching:
                text = await (gw.shared_page(wiki, page) if wiki else gw.wiki_page(page))
                if text is None:
                    continue  # gone since the listing
                found.append((f"{wiki or 'own'}:{page.removesuffix('.md')}", text[:MAX_CHARS]))
                if len(found) >= MAX_PAGES:
                    return found
                break
    return found
