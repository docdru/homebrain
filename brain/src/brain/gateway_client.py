"""The brain's only connection to the world."""

from datetime import datetime

import httpx
from homebrain_contracts import (
    Capabilities,
    Event,
    EventsResponse,
    FileList,
    FileText,
    InboundMessage,
    Inbox,
    OwnEventCreate,
    OwnEventCreated,
    WikiHit,
    WikiList,
    WikiPage,
    WikiSearchResult,
)


class Gateway:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=60,
                                      transport=transport)

    async def close(self) -> None:
        await self.http.aclose()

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

    async def own_event_create(self, event: OwnEventCreate) -> str:
        resp = await self.http.post("/v1/own-calendar/events",
                                    content=event.model_dump_json(exclude_none=True),
                                    headers={"Content-Type": "application/json"})
        resp.raise_for_status()
        return OwnEventCreated.model_validate(resp.json()).uid

    async def own_event_delete(self, uid: str) -> bool:
        resp = await self.http.delete(f"/v1/own-calendar/events/{uid}")
        if resp.status_code == 404:
            return False
        resp.raise_for_status()
        return True

    async def wiki_page(self, path: str) -> str | None:
        resp = await self.http.get(f"/v1/wiki/pages/{path}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return WikiPage.model_validate(resp.json()).content

    async def capabilities(self) -> Capabilities:
        return Capabilities.model_validate((await self._get("/v1/capabilities")).json())

    async def wiki_search(self, query: str, shared: str | None = None) -> list[WikiHit]:
        route = f"/v1/shared-wikis/{shared}/search" if shared else "/v1/wiki/search"
        return WikiSearchResult.model_validate((await self._get(route, q=query)).json()).hits

    async def wiki_list(self, prefix: str = "") -> list[str]:
        return WikiList.model_validate((await self._get("/v1/wiki/list", prefix=prefix)).json()
                                       ).paths

    async def wiki_write(self, path: str, content: str, message: str) -> None:
        resp = await self.http.put(f"/v1/wiki/pages/{path}",
                                   json={"content": content, "message": message})
        resp.raise_for_status()

    async def wiki_append(self, path: str, text: str, message: str) -> None:
        resp = await self.http.post(f"/v1/wiki/append/{path}",
                                    json={"text": text, "message": message})
        resp.raise_for_status()

    async def files(self, directory: str) -> FileList:
        return FileList.model_validate((await self._get("/v1/files/list", dir=directory)).json())

    async def file_text(self, path: str) -> FileText:
        return FileText.model_validate((await self._get("/v1/files/text", path=path)).json())

    async def inbox(self, after: int) -> list[InboundMessage]:
        return Inbox.model_validate((await self._get("/v1/messages/inbox", after=after)).json()
                                    ).messages

    async def send(self, text: str) -> None:
        resp = await self.http.post("/v1/messages", json={"text": text})
        resp.raise_for_status()

    async def chat(self, payload: dict[str, object]) -> dict[str, object]:
        resp = await self.http.post("/v1/llm/chat/completions", json=payload, timeout=600)
        resp.raise_for_status()
        return resp.json()
