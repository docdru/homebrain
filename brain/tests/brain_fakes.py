"""An in-memory gateway for brain tests."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

from brain import datelists, papers


def understanding(user: str) -> str:
    """Stands in for the model where a test doesn't say what it understands: a document that is
    there gets read if the message sounds like it, and anything else is a question."""
    message = user.split("<message>\n", 1)[1].rsplit("\n</message>", 1)[0]
    do = "answer"
    if datelists._maybe(message):
        do = "make_dates_set"
    elif "with this message" in user or (
            "Shared in this chat" in user and "wiki" not in message
            and (papers._LOOK.search(message) or papers.as_optional(message) is not None)
            and any(p.search(papers._BRIEF.sub("", message)) for p in (
                papers._PHOTO, papers._PDF, papers._LINK, papers._THIS))):
        do = "read_document"
    return json.dumps({"for_me": True, "actions": [{"do": do, "words": ""}], "about": []})


@dataclass
class FakeGateway:
    pages: dict[str, str] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)
    file_texts: dict[str, str] = field(default_factory=dict)
    inbox: list[dict] = field(default_factory=list)
    members: list[str] = field(default_factory=lambda: ["Alex", "Sam"])
    # Message ids that have a 👀 now, and all that ever got one.
    seen: list[int] = field(default_factory=list)
    ever_seen: list[int] = field(default_factory=list)
    answered: list[int | None] = field(default_factory=list)
    # Pages the wiki fails to write.
    broken_pages: set[str] = field(default_factory=set)
    sent: list[str] = field(default_factory=list)
    sent_private: list[tuple[str, str]] = field(default_factory=list)
    llm_replies: list[str | Callable[[str], str]] = field(default_factory=list)
    llm_calls: list[dict] = field(default_factory=list)
    llm_fails: bool = False
    # What the understanding step says, one after the other; then `understanding` does. None:
    # that step uses llm_replies like the others.
    understood: list[str] | None = field(default_factory=list)
    understand_calls: list[dict] = field(default_factory=list)
    # None: no contacts configured. Private ones belong to the person with sender_id "s-alex".
    birthdays: list[dict] | None = None
    birthdays_fail: bool = False
    # The open list and the known items; None: no shopping app configured.
    shopping: dict | None = None
    items: list[dict] = field(default_factory=list)
    shopping_fails: bool = False
    item_searches: list[str | None] = field(default_factory=list)
    # (message id, file index) -> what the gateway read, or why it could not.
    shared_dates: dict[tuple[int, int], dict | str] = field(default_factory=dict)
    # (message id, "files" or "links", index) -> the text, or a dict with a "detail" of why not.
    # A None text is a scan.
    shared_texts: dict[tuple[int, str, int], str | dict | None] = field(default_factory=dict)
    shared_content: dict[tuple[int, str, int], bytes] = field(default_factory=dict)
    shared_pages: dict[str, dict[str, str]] = field(default_factory=dict)
    # The wikis of wiki chats, by chat.
    chat_pages: dict[str, dict[str, str]] = field(default_factory=dict)

    def chat_wiki(self, request: httpx.Request, body: dict) -> httpx.Response:
        _, _, _, chat, what, *rest = request.url.path.split("/", 5)
        pages, page = self.chat_pages[chat], "".join(rest)
        if what == "list":
            return httpx.Response(200, json={"paths": sorted(pages)})
        if what == "find":
            words = request.url.params["q"].lower().split()
            return httpx.Response(200, json={"hits": [
                {"path": p, "line": line, "number": n} for p, text in pages.items()
                for n, line in enumerate(text.splitlines(), 1)
                if any(w in line.lower() for w in words)]})
        if request.method != "GET":
            if body["replaces"] != hashlib.sha256(pages.get(page, "").encode()).hexdigest():
                return httpx.Response(409)
            if page in self.broken_pages:
                return httpx.Response(502, json={"detail": "chat_wiki.write: upstream error"})
            if request.method == "DELETE":
                del pages[page]
            else:
                pages[page] = body["content"]
            return httpx.Response(200, json={"path": page})
        if page not in pages:
            return httpx.Response(404)
        return httpx.Response(200, json={"path": page, "content": pages[page]})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        body = json.loads(request.content) if request.content else {}
        if path.startswith("/v1/wiki-chats/"):
            return self.chat_wiki(request, body)
        if path == "/v1/calendar/events":
            return httpx.Response(200, json={"events": self.events})
        if path == "/v1/birthdays":
            if self.birthdays is None:
                return httpx.Response(404)
            if self.birthdays_fail:
                return httpx.Response(502)
            mine = request.url.params.get("to") == "s-alex"
            return httpx.Response(200, json={"birthdays": [
                b for b in self.birthdays if mine or not b.get("private")]})
        if path.startswith("/v1/shopping/"):
            if self.shopping is None:
                return httpx.Response(404)
            if self.shopping_fails:
                return httpx.Response(502)
            if path == "/v1/shopping/list":
                return httpx.Response(200, json=self.shopping)
            q = request.url.params.get("q")
            self.item_searches.append(q)
            hits = [i for i in self.items if (q or "") in i["name"].lower()]
            return httpx.Response(200, json={"total": len(hits), "items": hits[:100]})
        if path == "/v1/capabilities":
            return httpx.Response(200, json={
                "calendars": ["family"],
                "contacts": [] if self.birthdays is None else ["family", "alex"],
                "birthday_recipients": [] if self.birthdays is None else ["s-alex"],
                "wiki": True, "shared_wikis": list(self.shared_pages),
                "wiki_writable_prefixes": ["Briefs/", "Notes/", "Todos/"],
                "files": False, "files_writable_dirs": [],
                "messaging": True, "members": self.members, "llm_models": ["test-model"]})
        if path.startswith("/v1/shared-wikis/") and path.endswith("/tasks"):
            pages = self.shared_pages[path.split("/")[3]]
            return httpx.Response(200, json={"hits": [
                {"path": p, "line": line.strip()} for p, text in pages.items()
                for line in text.splitlines()
                if line.lstrip().startswith(("- [ ]", "<!--", "[^c-"))]})
        if path.startswith("/v1/shared-wikis/") and path.endswith("/list"):
            return httpx.Response(200, json={"paths": sorted(
                self.shared_pages[path.split("/")[3]])})
        if path.startswith("/v1/shared-wikis/") and "/pages/" in path:
            wiki, page = path.split("/")[3], path.split("/pages/", 1)[1]
            page = page if page.endswith(".md") else page + ".md"
            if page not in self.shared_pages[wiki]:
                return httpx.Response(404)
            return httpx.Response(200, json={"path": page,
                                             "content": self.shared_pages[wiki][page]})
        if path == "/v1/wiki/list":
            return httpx.Response(200, json={"paths": sorted(
                p for p in self.pages if p.startswith(request.url.params.get("prefix", "")))})
        if path == "/v1/wiki/search" or path.startswith("/v1/shared-wikis/"):
            pages = (self.pages if path == "/v1/wiki/search"
                     else self.shared_pages[path.split("/")[3]])
            q = request.url.params["q"].lower()
            return httpx.Response(200, json={"hits": [
                {"path": p, "line": line} for p, text in pages.items()
                for line in text.splitlines() if q in line.lower()
                and not p.startswith(request.url.params.get("exclude") or "\0")]})
        if path.startswith("/v1/wiki/pages/"):
            page = path.removeprefix("/v1/wiki/pages/")
            if method == "PUT":
                if (was := body.get("replaces")) and was != hashlib.sha256(
                        self.pages.get(page, "").encode()).hexdigest():
                    return httpx.Response(409)
                if page in self.broken_pages:
                    return httpx.Response(502, json={"detail": "wiki.write failed"})
                self.pages[page] = body["content"]
                return httpx.Response(200, json={"path": page, "content": body["content"]})
            if method == "DELETE":
                if body["replaces"] != hashlib.sha256(
                        self.pages.get(page, "").encode()).hexdigest():
                    return httpx.Response(409)
                if page in self.broken_pages:
                    return httpx.Response(502, json={"detail": "wiki.delete failed"})
                del self.pages[page]
                return httpx.Response(200, json={"path": page})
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
        if path.startswith("/v1/messages/") and path.endswith("/dates"):
            _, _, _, message, _, index, _ = path.split("/")
            found = self.shared_dates.get((int(message), int(index)))
            if isinstance(found, dict):
                return httpx.Response(200, json=found)
            return httpx.Response(422, json={"detail": found})
        if path.startswith("/v1/messages/") and path.endswith("/text"):
            _, _, _, message, kind, index, _ = path.split("/")
            key = (int(message), kind, int(index))
            if key not in self.shared_texts:
                return httpx.Response(404)
            text = self.shared_texts[key]
            if text is None:
                return httpx.Response(200, json={"text": "", "scan": True})
            if isinstance(text, dict):
                return httpx.Response(422, json=text)
            return httpx.Response(200, json={"text": text})
        if path.startswith("/v1/messages/") and path.endswith("/content"):
            _, _, _, message, kind, index, _ = path.split("/")
            data = self.shared_content.get((int(message), kind, int(index)))
            return httpx.Response(404) if data is None else httpx.Response(200, content=data)
        if path.startswith("/v1/messages/") and path.endswith("/seen"):
            message = int(path.split("/")[3])
            if method == "PUT":
                self.seen.append(message)
                self.ever_seen.append(message)
            else:
                self.seen.remove(message)
            return httpx.Response(200, json={"status": "ok"})
        if path == "/v1/messages/inbox":
            after = int(request.url.params["after"])
            return httpx.Response(200, json={"messages": [m for m in self.inbox
                                                          if m["id"] > after]})
        if path == "/v1/messages":
            self.answered.append(body.get("in_reply_to"))
            if body.get("to"):
                self.sent_private.append((body["to"], body["text"]))
            else:
                self.sent.append(body["text"])
            return httpx.Response(200, json={"status": "sent"})
        if path == "/v1/llm/chat/completions":
            if self.understood is not None and not self.llm_fails and str(
                    body["messages"][0]["content"]).startswith("You are the first step of"):
                self.understand_calls.append(body)
                reply = self.understood.pop(0) if self.understood else (
                    understanding(body["messages"][1]["content"]))
                return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
            self.llm_calls.append(body)
            if self.llm_fails:
                return httpx.Response(502)
            reply = self.llm_replies.pop(0) if self.llm_replies else "ok"
            if callable(reply):  # one that depends on what the model was shown
                reply = reply(body["messages"][1]["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
        return httpx.Response(404)
