"""Logging for both containers. Logs get copied into chats and shown on update pages, so addresses,
numbers, page names and what somebody wrote are taken out of every line, tracebacks included."""

import logging
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

GONE = "…"
_hidden: set[str] = set()
_OWN = r"(?:secrets|config|docs|gateway|origin|refs|text|image|application|HTTP)/"

_RULES = [(re.compile(pattern, re.DOTALL), new) for pattern, new in (
    # pydantic quotes the value it refuses, which can be a message or what the model wrote.
    (r"input_value=.*?(?=, input_type=)", f"input_value={GONE}"),
    # Between the containers, the first part of the route says what failed. The rest can be a page.
    (r"\bhttp://gateway(?::\d+)?(/v1/[\w-]+|/healthz)?[^\s'\"|]*", r"gateway\1"),
    (r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"|]+", f"<address{GONE}>"),
    (r"[\w.+-]+@[\w-][\w.-]*(?::[\w./~-]+)?", f"<address{GONE}>"),
    (r"\bgroup\.[A-Za-z0-9+/=]{16,}", f"<group{GONE}>"),
    (r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b", f"<id{GONE}>"),
    (r"(?:\+|%2[Bb])\d{7,15}\b", f"<number{GONE}>"),
    (r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b)(?:\d{1,3}\.){3}\d{1,3}\b", f"<address{GONE}>"),
    # Paths of pages, documents and repositories. The first word tells which ones are the project's
    # own and explain a failure; a path from the root is a file in the container.
    (rf"(?<=')(?!/|{_OWN})[^'\"\n]*/[^'\"\n]*(?=')", f"<path{GONE}>"),
    (rf"(?<![\w/.%<{GONE}-])(?!{_OWN})[\w.%-]+(?:/[\w.%-]+)+/?", f"<path{GONE}>"),
    # Page names can have spaces, so everything back to a quote, colon or line break goes.
    (r"[^\s'\"|:][^'\"|:\n]*\.md\b", f"<page{GONE}>"),
)]


def hide(values: Iterable[str]) -> None:
    """Take these out of every line from now on. Of an address, that is the host."""
    for value in values:
        value = value.strip()
        if "://" in value:
            value = urlsplit(value).hostname or ""
        elif scp := re.fullmatch(r"[\w.+-]+@([\w.-]+):.+", value):
            value = scp[1]
        # Not "signal" or "ollama", the other containers: they say what is wrong.
        if len(value) >= 6 and re.search(r"[^a-z]", value) and value != "host.docker.internal":
            _hidden.add(value)


def redact(text: str) -> str:
    for pattern, new in _RULES:
        text = pattern.sub(new, text)
    for value in sorted(_hidden, key=len, reverse=True):
        text = re.sub(re.escape(value), GONE, text, flags=re.IGNORECASE)
    return text


class _Formatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # At INFO, httpx writes a line with the full address for every request.
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)
