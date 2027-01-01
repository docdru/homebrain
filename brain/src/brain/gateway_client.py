"""The brain's only connection to the world."""

import copy
import hashlib
import logging
import os
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Self
from urllib.parse import quote

import httpx
from homebrain_contracts import (
    TOKEN_FILE,
    Birthdays,
    Capabilities,
    Event,
    EventsResponse,
    FileList,
    FileText,
    InboundMessage,
    Inbox,
    KnownItems,
    SharedDates,
    SharedText,
    ShoppingList,
    WikiHit,
    WikiList,
    WikiPage,
    WikiSearchResult,
)

log = logging.getLogger(__name__)


class FileUnreadable(Exception):
    """A shared file the gateway could not read. The message is for the family."""


class PageChanged(Exception):
    """Someone edited the wiki page since the brain read it, so nothing was written."""


def llm_refused(exc: Exception) -> httpx.Response | None:
    """The answer, if the model server refused a call because there were too many."""
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429 \
            and exc.request.url.path.startswith("/v1/llm/"):
        return exc.response
    return None


def retry_after(resp: httpx.Response) -> int | None:
    """The seconds to wait, if the server says so."""
    value = resp.headers.get("Retry-After", "")
    return int(value) if value.isdecimal() else None


class _Token(httpx.Auth):
    """Shows the gateway that it is the brain. Read each time, because it can be made anew."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.missing = False

    def auth_flow(self, request: httpx.Request) -> Iterator[httpx.Request]:
        try:
            request.headers["Authorization"] = f"Bearer {self.path.read_text().strip()}"
            self.missing = False
        except OSError as exc:
            if not self.missing:  # once is enough; the gateway refuses the request
                log.warning("no token for the gateway: %s", exc.strerror)
            self.missing = True
        yield request


class _Watched(httpx.AsyncClient):
    """Knows whether a request is open and when the last one ended. Every request has a time limit,
    so an open one is no sign of being stuck, even if a slow model takes minutes."""

    open = 0
    last_end = float("-inf")

    async def send(self, *args, **kwargs) -> httpx.Response:  # type: ignore[no-untyped-def]
        self.open += 1
        try:
            return await super().send(*args, **kwargs)
        finally:
            self.open -= 1
            self.last_end = time.monotonic()


# For what must not be given up halfway: the gateway may be done a moment later.
WRITE_SECONDS = 150


class Gateway:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        token = _Token(Path(os.environ.get("HOMEBRAIN_TOKEN", TOKEN_FILE)))
        self.http = _Watched(base_url=base_url.rstrip("/"), timeout=60, transport=transport,
                             auth=token)
        # Of its own, so that the health check doesn't count as work.
        self._probe = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=5,
                                        transport=transport)
        # How many requests the model server says it allows, once it has answered.
        self.llm_limit: int | None = None
        # Where the wiki_… calls go: the brain's own wiki.
        self.wiki_root = "/v1/wiki"

    def for_wiki_chat(self, wiki_chat: str) -> Self:
        """The same connection, with the wiki of that chat in place of the brain's own."""
        other = copy.copy(self)
        other.wiki_root = f"/v1/wiki-chats/{wiki_chat}"
        return other

    def _page(self, path: str) -> str:
        # Any page name has to arrive whole, also one with "?" or "#" in it.
        return f"{self.wiki_root}/pages/{quote(path)}"

    async def close(self) -> None:
        await self.http.aclose()
        await self._probe.aclose()

    def idle_seconds(self) -> float:
        """How long no request has been open."""
        return 0 if self.http.open else time.monotonic() - self.http.last_end

    async def reachable(self) -> bool:
        try:
            return (await self._probe.get("/healthz")).is_success
        except httpx.HTTPError:
            return False

    async def _get(self, route: str, **params: object) -> httpx.Response:
        resp = await self.http.get(route, params={k: v for k, v in params.items()
                                                  if v is not None})
        resp.raise_for_status()
        return resp

    async def events(self, start: datetime, end: datetime,
                     calendars: list[str] | None = None) -> list[Event]:
        resp = await self._get("/v1/calendar/events", start=start.isoformat(),
                               end=end.isoformat(),
                               calendars=",".join(calendars) if calendars else None)
        return EventsResponse.model_validate(resp.json()).events

    async def birthdays(self, to: str | None = None) -> Birthdays | None:
        """What the family group may see or, with a sender_id, what that person may. Tell the
        second only to them. None when no contacts are configured."""
        resp = await self.http.get("/v1/birthdays", params={"to": to} if to else {})
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return Birthdays.model_validate(resp.json())

    async def shopping_list(self) -> ShoppingList | None:
        """None when no shopping app is configured."""
        resp = await self.http.get("/v1/shopping/list")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return ShoppingList.model_validate(resp.json())

    async def shopping_items(self, query: str | None = None) -> KnownItems:
        return KnownItems.model_validate((await self._get("/v1/shopping/items", q=query)).json())

    async def wiki_page(self, path: str) -> str | None:
        resp = await self.http.get(self._page(path))
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return WikiPage.model_validate(resp.json()).content

    async def capabilities(self) -> Capabilities:
        return Capabilities.model_validate((await self._get("/v1/capabilities")).json())

    async def wiki_search(self, query: str, shared: str | None = None,
                          exclude: str | None = None) -> list[WikiHit]:
        """`exclude` leaves out pages under a prefix of the brain's own wiki."""
        route = f"/v1/shared-wikis/{shared}/search" if shared else f"{self.wiki_root}/search"
        return WikiSearchResult.model_validate((
            await self._get(route, q=query, exclude=None if shared else exclude)).json()).hits

    async def wiki_find(self, words: str) -> list[WikiHit]:
        """The pages that fit best, with lines. Only for the wiki of a wiki chat."""
        return WikiSearchResult.model_validate(
            (await self._get(f"{self.wiki_root}/find", q=words)).json()).hits

    async def shared_list(self, wiki: str) -> list[str]:
        return WikiList.model_validate(
            (await self._get(f"/v1/shared-wikis/{wiki}/list")).json()).paths

    async def shared_page(self, wiki: str, path: str) -> str | None:
        resp = await self.http.get(f"/v1/shared-wikis/{wiki}/pages/{path}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return WikiPage.model_validate(resp.json()).content

    async def shared_tasks(self, wiki: str) -> list[WikiHit]:
        """Open '- [ ]' lines from a wiki shared read-only with the brain."""
        resp = await self._get(f"/v1/shared-wikis/{wiki}/tasks")
        return WikiSearchResult.model_validate(resp.json()).hits

    async def wiki_list(self, prefix: str = "") -> list[str]:
        return WikiList.model_validate(
            (await self._get(f"{self.wiki_root}/list", prefix=prefix or None)).json()).paths

    async def wiki_write(self, path: str, content: str, message: str,
                         replaces: str | None = None) -> None:
        """`replaces`: the page's text this is a change to, or "" if there must be no page yet;
        PageChanged if it is different now."""
        body = {"content": content, "message": message}
        if replaces is not None:
            body["replaces"] = hashlib.sha256(replaces.encode()).hexdigest()
        resp = await self.http.put(self._page(path), json=body, timeout=WRITE_SECONDS)
        if resp.status_code == 409:
            raise PageChanged(path)
        resp.raise_for_status()

    async def wiki_delete(self, path: str, message: str, replaces: str) -> None:
        """`replaces`: the page's text as it was read; PageChanged if it is different now."""
        resp = await self.http.request("DELETE", self._page(path), json={
            "message": message, "replaces": hashlib.sha256(replaces.encode()).hexdigest()},
            timeout=WRITE_SECONDS)
        if resp.status_code == 409:
            raise PageChanged(path)
        resp.raise_for_status()

    async def wiki_append(self, path: str, text: str, message: str) -> None:
        resp = await self.http.post(f"{self.wiki_root}/append/{quote(path)}",
                                    json={"text": text, "message": message},
                                    timeout=WRITE_SECONDS)
        resp.raise_for_status()

    async def files(self, directory: str) -> FileList:
        return FileList.model_validate((await self._get("/v1/files/list", dir=directory)).json())

    async def file_text(self, path: str) -> FileText:
        return FileText.model_validate((await self._get("/v1/files/text", path=path)).json())

    async def inbox(self, after: int) -> list[InboundMessage]:
        return Inbox.model_validate((await self._get("/v1/messages/inbox", after=after)).json()
                                    ).messages

    async def file_dates(self, message_id: int, index: int) -> SharedDates:
        """The dates in a calendar file attached to a message."""
        return SharedDates.model_validate(
            (await self._shared(f"/v1/messages/{message_id}/files/{index}/dates")).json())

    async def shared_text(self, message_id: int, index: int, link: bool = False) -> SharedText:
        """The text of a PDF attached to a message, or of a web page linked in it."""
        kind = "links" if link else "files"
        return SharedText.model_validate(
            (await self._shared(f"/v1/messages/{message_id}/{kind}/{index}/text")).json())

    async def shared_content(self, message_id: int, index: int, link: bool = False) -> bytes:
        """A picture or PDF attached to a message, or a PDF linked in it."""
        kind = "links" if link else "files"
        return (await self._shared(f"/v1/messages/{message_id}/{kind}/{index}/content")).content

    async def _shared(self, route: str) -> httpx.Response:
        # Reading a slow website or a long PDF takes the gateway up to about a minute.
        resp = await self.http.get(route, timeout=90)
        if resp.status_code == 422:
            raise FileUnreadable(resp.json().get("detail", "it is not a file I know"))
        if resp.status_code in {404, 502}:
            raise FileUnreadable("I could not fetch it, please share it again")
        resp.raise_for_status()
        return resp

    async def send(self, text: str, to: str | None = None,
                   in_reply_to: int | None = None) -> None:
        """To the family group, or to a wiki chat (wiki_chat_address), or privately to one family
        member (their sender_id). If Signal
        doesn't answer in time, the message counts as sent: it often still is."""
        body: dict[str, object] = {"text": text}
        if to:
            body["to"] = to
        if in_reply_to is not None:
            body["in_reply_to"] = in_reply_to
        try:
            resp = await self.http.post("/v1/messages", json=body, timeout=WRITE_SECONDS)
        except httpx.ReadTimeout:
            log.warning("the gateway did not answer in time; the message counts as sent")
            return
        if resp.status_code == 504:
            log.warning("Signal did not answer in time; the message counts as sent")
            return
        resp.raise_for_status()

    async def seen(self, message_id: int, remove: bool = False) -> None:
        """Put 👀 on a message, or take it back. Only a courtesy, so it never fails."""
        try:
            resp = await self.http.request("DELETE" if remove else "PUT",
                                           f"/v1/messages/{message_id}/seen")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.warning("reaction to message %s: %s", message_id, exc)

    async def chat(self, payload: dict[str, object]) -> dict[str, object]:
        resp = await self.http.post("/v1/llm/chat/completions", json=payload, timeout=960)
        if (limit := resp.headers.get("X-RateLimit-Limit", "")).isdecimal():
            self.llm_limit = int(limit)
        resp.raise_for_status()
        return resp.json()
