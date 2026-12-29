"""Find lines in the brain's own wiki and the wikis shared with it that match a question."""

import logging
import re

from .gateway_client import Gateway

log = logging.getLogger(__name__)

STOPWORDS = {
    "what", "when", "where", "which", "about", "there", "their", "with", "this", "that",
    "have", "does", "from", "will", "would", "should", "could", "tomorrow", "today",
    "wann", "wieder", "welche", "welcher", "welches", "warum", "kannst", "haben", "unsere",
    "unser", "einen", "einem", "einer", "diese", "dieser", "morgen", "heute", "nicht", "noch",
    "bitte", "gibt", "steht", "machen", "kommt", "kommen", "ist", "sind",
}
MAX_TERMS = 4
MAX_HITS = 12


def terms(question: str) -> list[str]:
    words = {w.lower() for w in re.findall(r"[\wÄÖÜäöüß-]{4,}", question)}
    return sorted(words - STOPWORDS, key=lambda w: (-len(w), w))[:MAX_TERMS]


async def context(gw: Gateway, question: str, exclude: str | None = None) -> list[str]:
    """Matching lines as '[wiki] path: line', own wiki first, at most MAX_HITS. `exclude` is a
    prefix in the own wiki to leave out."""
    try:
        shared = (await gw.capabilities()).shared_wikis
    except Exception as exc:  # noqa: BLE001 - answer without the wikis rather than not at all
        log.warning("capabilities: %s", exc)
        shared = []
    seen: set[tuple[str, str, str]] = set()
    out: list[str] = []
    for term in terms(question):
        for wiki in [None, *shared]:
            try:
                hits = await gw.wiki_search(term, shared=wiki, exclude=exclude)
            except Exception as exc:  # noqa: BLE001
                log.warning("wiki search (%s): %s", "shared" if wiki else "own", exc)
                continue
            for hit in hits:
                key = (wiki or "own", hit.path, hit.line)
                if key in seen:
                    continue
                seen.add(key)
                out.append(f"[{wiki or 'own'}] {hit.path}: {hit.line}")
                if len(out) >= MAX_HITS:
                    return out
    return out
