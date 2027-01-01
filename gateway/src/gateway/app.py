"""The gateway's HTTP API. Only the routes below exist; everything else is a 404."""

import asyncio
import hmac
import json
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from time import monotonic
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from homebrain_contracts import (
    Birthdays,
    Capabilities,
    EventsResponse,
    FileEntry,
    FileList,
    FileText,
    FileTextWrite,
    Inbox,
    KnownItems,
    OutboundMessage,
    SharedDates,
    SharedText,
    ShoppingList,
    WikiAppend,
    WikiHit,
    WikiList,
    WikiPage,
    WikiPageDelete,
    WikiPageWrite,
    WikiSearchResult,
)

from .audit import AuditLog
from .config import AccessConfig, Secrets
from .connectors import icsfile
from .connectors import signal as signal_files
from .connectors.caldav import CalendarConnector
from .connectors.contacts import ContactsConnector
from .connectors.seafile import FilePathRefused, FilesError, SeafileConnector
from .connectors.shopping import ShoppingConnector, ShoppingError, ShoppingLoginError
from .connectors.signal import SendRefused, SignalConnector
from .connectors.weblink import LinkReader, LinkRefused
from .connectors.wiki import (
    PageChanged,
    PathRefused,
    WikiConnector,
    WikiError,
    WikiLoginError,
)
from .limits import DailyCount

log = logging.getLogger(__name__)

MAX_RANGE = timedelta(days=62)
MAX_LLM_BYTES = 10 * 1024 * 1024
LLM_FIELDS = {"model", "messages", "temperature", "max_tokens", "response_format", "top_p",
              "seed", "stop", "reasoning_effort"}
REASONING_EFFORTS = {"none", "minimal", "low", "medium", "high"}


def _rate_limit(resp: httpx.Response) -> dict[str, str]:
    """How many requests the model server allows and how long to wait. Only plain numbers pass."""
    return {name: value for name in ("X-RateLimit-Limit", "Retry-After")
            if re.fullmatch(r"[0-9]{1,6}", value := resp.headers.get(name, ""))}


async def _body(request: Request, limit: int) -> bytes | None:
    """None if it is longer than the limit, without reading on."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            return None
    return bytes(data)


def _until_midnight() -> int:
    now = datetime.now()
    return int((datetime.combine(now.date() + timedelta(days=1), time.min) - now
                ).total_seconds()) + 1


def create_app(config: AccessConfig, secrets: Secrets, data_dir: Path, token: str,
               transport: httpx.AsyncBaseTransport | None = None,
               listen_signal: bool = True) -> FastAPI:
    """`token`: what every caller has to show, on every route but /healthz."""
    audit = AuditLog(data_dir / "audit" / "audit.jsonl")
    calendars = CalendarConnector(config, secrets, transport)
    contacts = ContactsConnector(config, secrets, transport)
    wiki = WikiConnector(config, secrets, data_dir / "wiki") if config.wiki else None
    shared_wikis = {
        w.id: WikiConnector(config, secrets, data_dir / "shared-wikis" / w.id, w.as_wiki(),
                            read_only=True)
        for w in config.shared_wikis}
    chat_wikis = {
        c.id: WikiConnector(config, secrets, data_dir / "chat-wikis" / c.id, c.as_wiki(),
                            every_page=True)
        for c in config.wiki_chats}
    files = SeafileConnector(config, secrets, transport) if config.files else None
    shopping = (ShoppingConnector(config.shopping, secrets, transport)
                if config.shopping else None)
    signal = (SignalConnector(config.signal, data_dir / "signal", audit, transport,
                              LinkReader(config, transport), config.wiki_chats)
              if config.signal else None)

    llm_headers = ({"Authorization": f"Bearer {secrets.api_key(config.llm.credential)}"}
                   if config.llm and config.llm.credential else {})

    private_readers = sorted({name for b in config.contacts if b.visible_to != "family"
                              for name in b.visible_to})

    @asynccontextmanager
    async def lifespan(_: FastAPI):  # type: ignore[no-untyped-def]
        if signal and listen_signal:
            signal.start()
        yield
        if signal:
            await signal.stop()

    app = FastAPI(title="Home Brain gateway", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.signal = signal
    llm_calls = DailyCount(data_dir / "llm" / "calls.json")
    expected = f"Bearer {token}".encode()
    refused_at = float("-inf")

    @app.middleware("http")
    async def only_the_brain(request: Request,
                             call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        nonlocal refused_at
        shown = request.headers.get("Authorization", "").encode()
        if request.url.path == "/healthz" or hmac.compare_digest(shown, expected):
            return await call_next(request)
        if monotonic() - refused_at > 60:  # so that nobody can fill the log
            refused_at = monotonic()
            audit.record("access", False, reason="no valid token")
            log.warning("refused a caller without a valid token")
        return JSONResponse({"detail": "no valid token"}, status_code=401)

    def deny(action: str, status: int, reason: str, **detail: object) -> HTTPException:
        audit.record(action, False, reason=reason, **detail)
        return HTTPException(status_code=status, detail=reason)

    def upstream_failed(action: str, exc: Exception) -> HTTPException:
        # The brain gets only the kind of failure; the reason stays in the gateway's log.
        reason = "login failed" if isinstance(
            exc, (WikiLoginError, ShoppingLoginError)) else "upstream error"
        if action == "llm.chat" and isinstance(exc, httpx.HTTPStatusError):
            # Tells a wrong key (401) from a refused field (400) or no credit left (402).
            reason = f"the model server answered HTTP {exc.response.status_code}"
        audit.record(action, False, reason=reason, error=type(exc).__name__)
        log.warning("%s failed: %s", action, exc)
        if action == "llm.chat" and isinstance(exc, httpx.HTTPStatusError) \
                and exc.response.status_code == 429:
            # Too many requests: the brain can wait and ask again.
            return HTTPException(status_code=429, detail=f"{action}: {reason}",
                                 headers=_rate_limit(exc.response))
        return HTTPException(status_code=502, detail=f"{action}: {reason}")

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/capabilities")
    async def capabilities() -> Capabilities:
        return Capabilities(
            calendars=list(calendars.calendars),
            contacts=[b.id for b in config.contacts],
            birthday_recipients=[signal.id_of(p) for p in private_readers] if signal else [],
            wiki=wiki is not None,
            shared_wikis=list(shared_wikis),
            wiki_writable_prefixes=config.wiki.writable_prefixes if config.wiki else [],
            files=files is not None,
            files_writable_dirs=config.files.writable_dirs if config.files else [],
            messaging=signal is not None,
            shopping=shopping is not None,
            members=sorted(set(signal.config.senders.values())) if signal else [],
            llm_models=config.llm.models if config.llm else [],
        )

    # --- calendar -----------------------------------------------------------------------

    @app.get("/v1/calendar/events")
    async def events(start: datetime, end: datetime,
                     calendars_: str | None = Query(default=None, alias="calendars"),
                     ) -> EventsResponse:
        action = "calendar.read"
        if start.tzinfo is None or end.tzinfo is None:
            raise deny(action, 400, "start and end need a time zone")
        if end <= start or end - start > MAX_RANGE:
            raise deny(action, 400, "range must be positive and at most 62 days")
        ids = calendars_.split(",") if calendars_ else list(calendars.calendars)
        unknown = [i for i in ids if i not in calendars.calendars]
        if unknown:
            raise deny(action, 403, "unknown calendar", calendars=unknown)
        try:
            result = await calendars.events(ids, start, end)
        except Exception as exc:  # noqa: BLE001
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, calendars=ids, count=len(result))
        return EventsResponse(events=result)

    # --- contacts: names and birthdays only ----------------------------------------------

    @app.get("/v1/birthdays")
    async def birthdays(to: str | None = Query(default=None, max_length=80)) -> Birthdays:
        """What may be told to the family group, or with `to` (a sender_id) to that person. That a
        private answer stays private is up to the brain (SECURITY.md)."""
        action = "contacts.birthdays"
        if not config.contacts:
            raise deny(action, 404, "no contacts configured")
        person = None
        if to is not None:
            if signal is None:
                raise deny(action, 404, "no messaging configured")
            try:
                person = signal.person(to)
            except SendRefused as exc:
                raise deny(action, 403, str(exc)) from exc
        try:
            found = await contacts.birthdays(person)
        except Exception as exc:  # noqa: BLE001
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, private=to is not None, count=len(found.birthdays),
                     unreadable=found.unreadable)
        return Birthdays(birthdays=found.birthdays, unreadable=found.unreadable)

    # --- shopping list: read only, no write routes exist ---------------------------------

    def need_shopping(action: str) -> ShoppingConnector:
        if shopping is None:
            raise deny(action, 404, "no shopping app configured")
        return shopping

    @app.get("/v1/shopping/list")
    async def shopping_list() -> ShoppingList:
        action = "shopping.list"
        s = need_shopping(action)
        try:
            found = await s.shopping_list()
        except (ShoppingError, httpx.HTTPError) as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, count=len(found.open))
        return found

    @app.get("/v1/shopping/items")
    async def shopping_items(q: str | None = Query(default=None, min_length=2, max_length=100),
                             ) -> KnownItems:
        """What the family buys now and then, with stock, stores and prices; `q` searches."""
        action = "shopping.items"
        s = need_shopping(action)
        try:
            found = await s.items(q)
        except (ShoppingError, httpx.HTTPError) as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, count=len(found.items))
        return found

    # --- wiki ---------------------------------------------------------------------------

    def need_wiki(action: str) -> WikiConnector:
        if wiki is None:
            raise deny(action, 404, "no wiki configured")
        return wiki

    @app.get("/v1/wiki/list")
    async def wiki_list(prefix: str = "") -> WikiList:
        w = need_wiki("wiki.list")
        try:
            paths = await w.list_pages(prefix)
        except PathRefused as exc:
            raise deny("wiki.list", 403, str(exc)) from exc
        except WikiError as exc:
            raise upstream_failed("wiki.list", exc) from exc
        audit.record("wiki.list", True, count=len(paths))
        return WikiList(paths=paths)

    @app.get("/v1/wiki/search")
    async def wiki_search(q: str = Query(min_length=2, max_length=200),
                          exclude: str | None = Query(default=None, max_length=200),
                          ) -> WikiSearchResult:
        """`exclude` leaves out the pages under one prefix."""
        w = need_wiki("wiki.search")
        try:
            hits = await w.search(q, exclude=exclude)
        except WikiError as exc:
            raise upstream_failed("wiki.search", exc) from exc
        audit.record("wiki.search", True, count=len(hits))
        return WikiSearchResult(hits=[WikiHit(path=p, line=line) for p, line in hits])

    @app.get("/v1/wiki/pages/{path:path}")
    async def wiki_read(path: str) -> WikiPage:
        w = need_wiki("wiki.read")
        try:
            found = await w.read(path)
        except PathRefused as exc:
            raise deny("wiki.read", 403, str(exc)) from exc
        except WikiError as exc:
            raise upstream_failed("wiki.read", exc) from exc
        if found is None:
            raise HTTPException(404, "no such page")
        audit.record("wiki.read", True, path=found[0])
        return WikiPage(path=found[0], content=found[1])

    @app.put("/v1/wiki/pages/{path:path}")
    async def wiki_write(path: str, body: WikiPageWrite) -> WikiPage:
        w = need_wiki("wiki.write")
        try:
            rel = await w.write(path, body.content, body.message, body.replaces)
        except PathRefused as exc:
            raise deny("wiki.write", 403, str(exc), path=path) from exc
        except PageChanged as exc:
            raise deny("wiki.write", 409, "the page has changed", path=path) from exc
        except WikiError as exc:
            raise upstream_failed("wiki.write", exc) from exc
        audit.record("wiki.write", True, path=rel)
        return WikiPage(path=rel, content=body.content)

    @app.delete("/v1/wiki/pages/{path:path}")
    async def wiki_delete(path: str, body: WikiPageDelete) -> dict[str, str]:
        w = need_wiki("wiki.delete")
        try:
            rel = await w.delete(path, body.message, body.replaces)
        except PathRefused as exc:
            raise deny("wiki.delete", 403, str(exc), path=path) from exc
        except PageChanged as exc:
            raise deny("wiki.delete", 409, "the page has changed", path=path) from exc
        except WikiError as exc:
            raise upstream_failed("wiki.delete", exc) from exc
        audit.record("wiki.delete", True, path=rel)
        return {"path": rel}

    @app.post("/v1/wiki/append/{path:path}")
    async def wiki_append(path: str, body: WikiAppend) -> dict[str, str]:
        w = need_wiki("wiki.append")
        try:
            rel = await w.append(path, body.text, body.message)
        except PathRefused as exc:
            raise deny("wiki.append", 403, str(exc), path=path) from exc
        except WikiError as exc:
            raise upstream_failed("wiki.append", exc) from exc
        audit.record("wiki.append", True, path=rel)
        return {"path": rel}

    # --- wikis shared with the brain: read only, no write routes exist -----------------

    def need_shared(action: str, wiki_id: str) -> WikiConnector:
        if wiki_id not in shared_wikis:
            raise deny(action, 404, "no such shared wiki", wiki=wiki_id[:40])
        return shared_wikis[wiki_id]

    @app.get("/v1/shared-wikis/{wiki_id}/list")
    async def shared_list(wiki_id: str, prefix: str = "") -> WikiList:
        action = "shared_wiki.list"
        w = need_shared(action, wiki_id)
        try:
            paths = await w.list_pages(prefix)
        except PathRefused as exc:
            raise deny(action, 403, str(exc)) from exc
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, wiki=wiki_id, count=len(paths))
        return WikiList(paths=paths)

    @app.get("/v1/shared-wikis/{wiki_id}/search")
    async def shared_search(wiki_id: str,
                            q: str = Query(min_length=2, max_length=200)) -> WikiSearchResult:
        action = "shared_wiki.search"
        w = need_shared(action, wiki_id)
        try:
            hits = await w.search(q)
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, wiki=wiki_id, count=len(hits))
        return WikiSearchResult(hits=[WikiHit(path=p, line=line) for p, line in hits])

    @app.get("/v1/shared-wikis/{wiki_id}/tasks")
    async def shared_tasks(wiki_id: str) -> WikiSearchResult:
        action = "shared_wiki.tasks"
        w = need_shared(action, wiki_id)
        try:
            hits = await w.open_tasks()
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, wiki=wiki_id, count=len(hits))
        return WikiSearchResult(hits=[WikiHit(path=p, line=line) for p, line in hits])

    @app.get("/v1/shared-wikis/{wiki_id}/pages/{path:path}")
    async def shared_read(wiki_id: str, path: str) -> WikiPage:
        action = "shared_wiki.read"
        w = need_shared(action, wiki_id)
        try:
            found = await w.read(path)
        except PathRefused as exc:
            raise deny(action, 403, str(exc)) from exc
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        if found is None:
            raise HTTPException(404, "no such page")
        audit.record(action, True, wiki=wiki_id, path=found[0])
        return WikiPage(path=found[0], content=found[1])

    # --- the wikis of wiki chats: every page can change, but only as the brain last read it ----

    def need_chat_wiki(action: str, chat_id: str) -> WikiConnector:
        if chat_id not in chat_wikis:
            raise deny(action, 404, "no such wiki chat", wiki=chat_id[:40])
        return chat_wikis[chat_id]

    @app.get("/v1/wiki-chats/{chat_id}/list")
    async def chat_wiki_list(chat_id: str) -> WikiList:
        action = "chat_wiki.list"
        w = need_chat_wiki(action, chat_id)
        try:
            paths = await w.list_pages()
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, wiki=chat_id, count=len(paths))
        return WikiList(paths=paths)

    @app.get("/v1/wiki-chats/{chat_id}/find")
    async def chat_wiki_find(chat_id: str,
                             q: str = Query(min_length=1, max_length=500)) -> WikiSearchResult:
        """The pages that fit these words best come first."""
        action = "chat_wiki.find"
        w = need_chat_wiki(action, chat_id)
        try:
            hits = await w.find(q)
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, wiki=chat_id, count=len(hits))
        return WikiSearchResult(hits=[WikiHit(path=p, number=n, line=line) for p, n, line in hits])

    @app.get("/v1/wiki-chats/{chat_id}/pages/{path:path}")
    async def chat_wiki_read(chat_id: str, path: str) -> WikiPage:
        action = "chat_wiki.read"
        w = need_chat_wiki(action, chat_id)
        try:
            found = await w.read(path)
        except PathRefused as exc:
            raise deny(action, 403, str(exc)) from exc
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        if found is None:
            raise HTTPException(404, "no such page")
        audit.record(action, True, wiki=chat_id, path=found[0])
        return WikiPage(path=found[0], content=found[1])

    async def change_chat_wiki(action: str, chat_id: str, path: str,
                               change: Callable[[WikiConnector], Awaitable[str]]
                               ) -> dict[str, str]:
        w = need_chat_wiki(action, chat_id)
        try:
            rel = await change(w)
        except PathRefused as exc:
            raise deny(action, 403, str(exc), wiki=chat_id, path=path) from exc
        except PageChanged as exc:
            raise deny(action, 409, "the page has changed", wiki=chat_id, path=path) from exc
        except WikiError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, wiki=chat_id, path=rel)
        return {"path": rel}

    @app.put("/v1/wiki-chats/{chat_id}/pages/{path:path}")
    async def chat_wiki_write(chat_id: str, path: str, body: WikiPageWrite) -> dict[str, str]:
        action = "chat_wiki.write"
        if not (replaces := body.replaces):
            raise deny(action, 400, "replaces is needed", wiki=chat_id[:40])
        return await change_chat_wiki(
            action, chat_id, path, lambda w: w.write(path, body.content, body.message, replaces))

    @app.delete("/v1/wiki-chats/{chat_id}/pages/{path:path}")
    async def chat_wiki_delete(chat_id: str, path: str, body: WikiPageDelete) -> dict[str, str]:
        return await change_chat_wiki(
            "chat_wiki.delete", chat_id, path,
            lambda w: w.delete(path, body.message, body.replaces))

    # --- files --------------------------------------------------------------------------

    def need_files(action: str) -> SeafileConnector:
        if files is None:
            raise deny(action, 404, "no files configured")
        return files

    @app.get("/v1/files/list")
    async def files_list(dir: str = "/") -> FileList:  # noqa: A002
        f = need_files("files.list")
        try:
            entries = await f.list_dir(dir)
        except FilePathRefused as exc:
            raise deny("files.list", 403, str(exc)) from exc
        except (FilesError, httpx.HTTPError) as exc:
            raise upstream_failed("files.list", exc) from exc
        audit.record("files.list", True, count=len(entries))
        return FileList(entries=[FileEntry.model_validate(e) for e in entries])

    @app.get("/v1/files/text")
    async def files_read(path: str) -> FileText:
        f = need_files("files.read")
        try:
            p, text, truncated, extracted = await f.read_text(path)
        except FilePathRefused as exc:
            raise deny("files.read", 403, str(exc)) from exc
        except (FilesError, httpx.HTTPError) as exc:
            raise upstream_failed("files.read", exc) from exc
        audit.record("files.read", True, path=p)
        return FileText(path=p, text=text, truncated=truncated, extracted=extracted)

    @app.put("/v1/files/text")
    async def files_write(path: str, body: FileTextWrite) -> dict[str, str]:
        f = need_files("files.write")
        if len(body.text.encode()) > 1024 * 1024:
            raise deny("files.write", 413, "file too large")
        try:
            p = await f.write_text(path, body.text)
        except FilePathRefused as exc:
            raise deny("files.write", 403, str(exc), path=path) from exc
        except (FilesError, httpx.HTTPError) as exc:
            raise upstream_failed("files.write", exc) from exc
        audit.record("files.write", True, path=p)
        return {"path": p}

    # --- messages -----------------------------------------------------------------------

    @app.get("/v1/messages/inbox")
    async def inbox(after: int = 0) -> Inbox:
        if signal is None:
            raise deny("messages.inbox", 404, "no messaging configured")
        return Inbox(messages=signal.messages_after(after))

    @app.get("/v1/messages/{message_id}/files/{index}/dates")
    async def file_dates(message_id: int, index: int) -> SharedDates:
        """The dates in a calendar file (.ics) attached to a message in the inbox."""
        action = "messages.file_dates"
        if signal is None:
            raise deny(action, 404, "no messaging configured")
        try:
            data = await signal.calendar_file(message_id, index, icsfile.MAX_BYTES)
            found = await asyncio.to_thread(icsfile.parse, data, datetime.now(UTC).date())
        except signal_files.FileUnavailable as exc:
            raise deny(action, 404, str(exc), id=message_id) from exc
        except (signal_files.FileTooLarge, icsfile.NotACalendar) as exc:
            raise deny(action, 422, str(exc), id=message_id) from exc
        except httpx.HTTPError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, id=message_id, count=len(found.dates),
                     unreadable=found.unreadable)
        return found

    async def shared[T](action: str, message_id: int, read: Callable[[], Awaitable[T]]) -> T:
        """Run a read of something attached to or linked in a message in the inbox."""
        if signal is None:
            raise deny(action, 404, "no messaging configured")
        try:
            found = await read()
        except signal_files.FileUnavailable as exc:
            raise deny(action, 404, str(exc), id=message_id) from exc
        except (signal_files.FileTooLarge, signal_files.NoText, LinkRefused) as exc:
            raise deny(action, 422, str(exc), id=message_id) from exc
        except httpx.HTTPError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, id=message_id)
        return found

    @app.get("/v1/messages/{message_id}/files/{index}/text")
    async def file_text(message_id: int, index: int) -> SharedText:
        """The text of a PDF attached to a message."""
        return await shared("messages.file_text", message_id,
                            lambda: signal.file_text(message_id, index))

    @app.get("/v1/messages/{message_id}/links/{index}/text")
    async def link_text(message_id: int, index: int) -> SharedText:
        """The text of a public web page or PDF linked in a message."""
        return await shared("messages.link_text", message_id,
                            lambda: signal.link_text(message_id, index))

    @app.get("/v1/messages/{message_id}/files/{index}/content")
    async def file_content(message_id: int, index: int) -> Response:
        """A picture or PDF attached to a message, unopened."""
        data = await shared("messages.file_content", message_id,
                            lambda: signal.file_content(message_id, index))
        return Response(data, media_type="application/octet-stream")

    @app.get("/v1/messages/{message_id}/links/{index}/content")
    async def link_content(message_id: int, index: int) -> Response:
        """A public PDF linked in a message, unopened."""
        data = await shared("messages.link_content", message_id,
                            lambda: signal.link_content(message_id, index))
        return Response(data, media_type="application/octet-stream")

    @app.post("/v1/messages")
    async def send(body: OutboundMessage) -> dict[str, str]:
        if signal is None:
            raise deny("messages.send", 404, "no messaging configured")
        try:
            recipient = signal.recipient(body.to)
        except SendRefused as exc:
            raise deny("messages.send", 403, str(exc), private=True) from exc
        try:
            await signal.send(body.text, recipient, body.in_reply_to)
        except SendRefused as exc:
            raise deny("messages.send", 429, str(exc)) from exc
        except httpx.ReadTimeout as exc:
            # Signal took the message and often still sends it, so nobody may send it again or
            # say that it failed.
            audit.record("messages.send", False, reason="no answer in time",
                         private=body.to is not None)
            log.warning("messages.send: Signal did not answer in time; the message may have been "
                        "sent anyway")
            raise HTTPException(504, "messages.send: no answer in time") from exc
        except httpx.HTTPError as exc:
            raise upstream_failed("messages.send", exc) from exc
        audit.record("messages.send", True, chars=len(body.text), private=body.to is not None)
        return {"status": "sent"}

    async def react(message_id: int, remove: bool) -> dict[str, str]:
        if signal is None:
            raise deny("messages.seen", 404, "no messaging configured")
        try:
            await signal.mark_seen(message_id, remove)
        except SendRefused as exc:
            raise deny("messages.seen", 404, str(exc)) from exc
        except httpx.HTTPError as exc:
            raise upstream_failed("messages.seen", exc) from exc
        audit.record("messages.seen", True, id=message_id, remove=remove)
        return {"status": "ok"}

    @app.put("/v1/messages/{message_id}/seen")
    async def seen(message_id: int) -> dict[str, str]:
        return await react(message_id, remove=False)

    @app.delete("/v1/messages/{message_id}/seen")
    async def unseen(message_id: int) -> dict[str, str]:
        return await react(message_id, remove=True)

    # --- model --------------------------------------------------------------------------

    @app.post("/v1/llm/chat/completions")
    async def llm(request: Request, response: Response) -> dict[str, Any]:
        action = "llm.chat"
        if config.llm is None:
            raise deny(action, 404, "no model configured")
        raw = await _body(request, MAX_LLM_BYTES)
        if raw is None:
            raise deny(action, 413, "the question is too large")
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise deny(action, 422, "not a JSON object")
        model = body.get("model")
        if model not in config.llm.models:
            raise deny(action, 403, "model not allowed", model=str(model)[:80])
        payload = {k: v for k, v in body.items() if k in LLM_FIELDS}
        if payload.get("reasoning_effort", "none") not in REASONING_EFFORTS:
            raise deny(action, 400, "reasoning_effort not allowed")
        asked = payload.get("max_tokens", config.llm.max_tokens)
        if type(asked) is not int or asked < 1:
            raise deny(action, 400, "max_tokens not allowed")
        payload["max_tokens"] = min(asked, config.llm.max_tokens)
        payload["stream"] = False
        if llm_calls.today() >= config.llm.max_calls_per_day:
            refused = deny(action, 429, "daily limit of model calls reached")
            refused.headers = {"Retry-After": str(_until_midnight())}
            raise refused
        llm_calls.add()
        try:
            async with httpx.AsyncClient(timeout=config.llm.timeout_seconds,
                                         transport=transport) as http:
                resp = await http.post(config.llm.chat_url, json=payload,
                                       headers=llm_headers)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise upstream_failed(action, exc) from exc
        audit.record(action, True, model=model)
        response.headers.update(_rate_limit(resp))
        return resp.json()

    return app
