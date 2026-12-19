"""An in-memory gateway for brain tests."""

import json
from dataclasses import dataclass, field

import httpx


@dataclass
class FakeGateway:
    pages: dict[str, str] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)
    file_texts: dict[str, str] = field(default_factory=dict)
    inbox: list[dict] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    llm_replies: list[str] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    llm_fails: bool = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path == "/v1/calendar/events":
            return httpx.Response(200, json={"events": self.events})
        if path.startswith("/v1/wiki/pages/"):
            page = path.removeprefix("/v1/wiki/pages/")
            if method == "PUT":
                self.pages[page] = body["content"]
                return httpx.Response(200, json={"path": page, "content": body["content"]})
            if page not in self.pages:
                return httpx.Response(404)
            return httpx.Response(200, json={"path": page, "content": self.pages[page]})
        if path.startswith("/v1/wiki/append/"):
            page = path.removeprefix("/v1/wiki/append/")
            self.pages[page] = self.pages.get(page, "") + body["text"] + "\n"
            return httpx.Response(200, json={"path": page})
        if path == "/v1/files/list":
            return httpx.Response(200, json={"entries": self.files})
        if path == "/v1/files/text":
            p = request.url.params["path"]
            return httpx.Response(200, json={"path": p, "text": self.file_texts[p]})
        if path == "/v1/messages/inbox":
            after = int(request.url.params["after"])
            return httpx.Response(200, json={"messages": [m for m in self.inbox
                                                          if m["id"] > after]})
        if path == "/v1/messages":
            self.sent.append(body["text"])
            return httpx.Response(200, json={"status": "sent"})
        if path == "/v1/llm/chat/completions":
            self.llm_calls.append(body)
            if self.llm_fails:
                return httpx.Response(502)
            reply = self.llm_replies.pop(0) if self.llm_replies else "ok"
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
        return httpx.Response(404)
