"""Logging for both containers. Logs get copied into chats and shown on update pages, so addresses,
numbers, page names and what somebody wrote are taken out of every line, tracebacks included."""

import logging
import re
from collections.abc import Iterable
from urllib.parse import urlsplit

GONE = "…"
_hidden: set[str] = set()
# What has a slash but is no page, document or repository: our own files, routes and media types.
_OWN = (r"(?:secrets/|gateway/(?:v1/|healthz)|origin/|refs/|HTTP/\d|text/(?:html|plain|calendar)\b"
        r"|image/(?:jpeg|png)\b|application/(?:json|pdf)\b)")
_OWN_ROOT = r"/(?:app|usr|lib|etc|tmp|run|data|config|home|v1|v2|api|api2)(?:/|\b)"
# A repr is in either kind of quotes, so that says where a path in it ends.
_QUOTED = re.compile(r"""(?<!\w)(?P<q>['"])(?P<text>(?:\\.|(?!(?P=q))[^\\\n])*)(?P=q)""")
_FILE = r"\.(?i:md|pdf|ics|vcf|txt|jpe?g|png|heic|docx?|xlsx?|odt)\b"
# The start of a path, or the end of a file name.
_PATH = re.compile(rf"(?<![\w/.%<{GONE}-])(?:(?!{_OWN})[\w.%-]+/"
                   rf"|(?!{_OWN_ROOT})/[\w.%-])|\S{_FILE}")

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


def _without_path(text: str) -> str:
    """Names can have spaces, so what is around a path without quotes goes too: back to a colon or
    the like, and on to the last file ending or, without one, to the end."""
    if not (found := _PATH.search(text)):
        return text
    start = max(text.rfind(c, 0, found.start()) for c in ":;(,") + 1
    start += len(text[start:]) - len(text[start:].lstrip())
    ends = [m.end() for m in re.finditer(_FILE, text)]
    return f"{text[:start]}<path{GONE}>{_without_path(text[ends[-1]:]) if ends else ''}"


def _without_paths(text: str) -> str:
    text = _QUOTED.sub(lambda m: f"{m['q']}<path{GONE}>{m['q']}" if _PATH.search(m["text"])
                       else m[0], text)
    return re.sub(r"[^\"|\n]+", lambda m: _without_path(m[0]), text)


def redact(text: str) -> str:
    for pattern, new in _RULES:
        text = pattern.sub(new, text)
    text = _without_paths(text)
    for value in sorted(_hidden, key=len, reverse=True):
        text = re.sub(re.escape(value), GONE, text, flags=re.IGNORECASE)
    return text


class _Formatter(logging.Formatter):
    """Redacts the parts that vary, so the time, level and module always stay."""

    def formatMessage(self, record: logging.LogRecord) -> str:  # noqa: N802
        record.message = redact(record.message)
        return super().formatMessage(record)

    def formatException(self, ei) -> str:  # type: ignore[no-untyped-def]  # noqa: N802
        return redact(super().formatException(ei))


def setup() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(_Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    # At INFO, httpx writes a line with the full address for every request.
    for name in ("httpx", "httpcore", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)
