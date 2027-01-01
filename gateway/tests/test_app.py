import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import AccessConfig, Secrets
from gw_fakes import Upstreams
from gw_helpers import GROUP_ID, GROUP_INTERNAL, HEADERS, TOKEN, git


@pytest.fixture
def upstreams() -> Upstreams:
    return Upstreams()


def make_config(wiki_remote: Path | None = None, authelia: bool = True,
                family_remote: Path | None = None) -> AccessConfig:
    raw = {
        "calendars": [{"id": "family", "url": "https://dav.example.org/cal/family/",
                       "credential": "rustical", "hide_fields": ["description"]}],

        "files": {"url": "https://files.example.org", "credential": "seafile",
                  "library": "lib1", "writable_dirs": ["/Brain/"],
                  "behind_authelia": authelia},
        "signal": {"number": "+10000000000", "group_id": GROUP_ID,
                   "senders": {"+10000000001": "Alex",
                               "8F0C3B1A-1111-4222-8333-944455556666": "Sam"},
                   "max_per_day": 2},
        "llm": {"models": ["test-model"]},
    }
    if authelia:
        raw["authelia"] = {"credential": "authelia"}
    if wiki_remote:
        raw["wiki"] = {"repo": str(wiki_remote)}
    if family_remote:
        raw["shared_wikis"] = [{"id": "family", "repo": str(family_remote)}]
    return AccessConfig.model_validate(raw)


@pytest.fixture
def api(tmp_path, secrets_dir, upstreams, wiki_remote, family_remote):
    app = create_app(make_config(wiki_remote, family_remote=family_remote), Secrets(secrets_dir),
                     tmp_path / "data", TOKEN,
                     transport=httpx.MockTransport(upstreams.handler), listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        client.app_state = app.state  # type: ignore[attr-defined]
        yield client


WEEK = {"start": "2026-12-21T00:00:00+01:00", "end": "2026-12-28T00:00:00+01:00"}


def test_routes_are_the_documented_ones(api):
    writes = sorted((m, r.path) for r in api.app.routes for m in getattr(r, "methods", ())
                    if m not in {"GET", "HEAD"})
    assert writes == [
        ("DELETE", "/v1/messages/{message_id}/seen"),
        ("DELETE", "/v1/wiki-chats/{chat_id}/pages/{path:path}"),
        ("DELETE", "/v1/wiki/pages/{path:path}"),
        ("POST", "/v1/llm/chat/completions"),
        ("POST", "/v1/messages"),
        ("POST", "/v1/wiki/append/{path:path}"),
        ("PUT", "/v1/files/text"),
        ("PUT", "/v1/messages/{message_id}/seen"),
        ("PUT", "/v1/wiki-chats/{chat_id}/pages/{path:path}"),
        ("PUT", "/v1/wiki/pages/{path:path}"),
    ]


def test_calendar_expands_recurrence_and_hides_fields(api, upstreams):
    resp = api.get("/v1/calendar/events", params=WEEK)
    assert resp.status_code == 200
    events = resp.json()["events"]
    titles = [e["title"] for e in events]
    assert titles == ["Schwimmkurs Mia", "Visit grandparents"]
    swim = events[0]
    assert swim["start"].startswith("2026-12-21T17:00:00")
    assert swim["description"] is None and swim["location"] == "Hallenbad"
    assert events[1]["all_day"] is True
    assert all(r.method == "REPORT" for r in upstreams.requests)
    assert upstreams.requests[0].headers["Authorization"].startswith("Basic ")


def test_calendar_rules(api):
    assert api.get("/v1/calendar/events", params={**WEEK, "calendars": "work"}).status_code == 403
    long = {"start": "2026-01-01T00:00:00+00:00", "end": "2026-06-01T00:00:00+00:00"}
    assert api.get("/v1/calendar/events", params=long).status_code == 400
    naive = {"start": "2026-01-01T00:00:00", "end": "2026-01-02T00:00:00"}
    assert api.get("/v1/calendar/events", params=naive).status_code == 400


def test_no_other_routes(api):
    for method, path in [("DELETE", "/v1/calendar/events"), ("PUT", "/v1/calendar/events"),
                         ("POST", "/v1/own-calendar/events"),
                         ("POST", "/v1/web/fetch"), ("GET", "/docs"), ("GET", "/openapi.json")]:
        assert api.request(method, path).status_code in {404, 405}


def test_files_list_read_write_with_authelia_header(api, upstreams):
    listing = api.get("/v1/files/list", params={"dir": "/Inbox/"}).json()["entries"]
    assert [e["path"] for e in listing] == ["/Inbox/Brief Schule.txt", "/Inbox/Old"]
    text = api.get("/v1/files/text", params={"path": "/Inbox/Brief Schule.txt"}).json()
    assert "Elternabend" in text["text"] and text["extracted"]
    ok = api.put("/v1/files/text", params={"path": "/Brain/summary.md"},
                 json={"text": "# Summary"})
    assert ok.status_code == 200 and upstreams.uploads
    for r in upstreams.requests:
        assert r.headers["Proxy-Authorization"].startswith("Basic ")


@pytest.mark.parametrize("path", ["/Inbox/x.md", "/Brain/run.sh", "/Brain/../x.md",
                                  "/.seafile/x.md"])
def test_files_write_outside_own_folder_refused(api, path):
    assert api.put("/v1/files/text", params={"path": path}, json={"text": "x"}).status_code == 403


def test_files_link_to_other_host_refused(api, upstreams):
    upstreams.file_link_host = "evil.example.net"
    resp = api.get("/v1/files/text", params={"path": "/Inbox/Brief Schule.txt"})
    assert resp.status_code == 502
    assert not any(r.url.host == "evil.example.net" for r in upstreams.requests)


def test_wiki_read_write_append(api, wiki_remote, tmp_path):
    page = api.get("/v1/wiki/pages/Todos/Family.md").json()
    assert "Buy stamps" in page["content"]
    assert api.put("/v1/wiki/pages/Briefs/2026-12-21.md",
                   json={"content": "# Brief"}).status_code == 200
    assert api.post("/v1/wiki/append/Todos/Family", json={"text": "- [ ] Milk"}).status_code == 200
    paths = api.get("/v1/wiki/list").json()["paths"]
    assert "Briefs/2026-12-21.md" in paths
    hits = api.get("/v1/wiki/search", params={"q": "milk"}).json()["hits"]
    assert hits == [{"path": "Todos/Family.md", "line": "- [ ] Milk", "number": None}]
    # The pushes reached the remote.
    check = tmp_path / "check"
    git("clone", str(wiki_remote), str(check), cwd=tmp_path)
    assert (check / "Briefs" / "2026-12-21.md").read_text() == "# Brief\n"
    assert "- [ ] Milk" in (check / "Todos" / "Family.md").read_text()
    assert "Home Brain" in git("log", "-1", "--format=%an", cwd=check)


@pytest.mark.parametrize("path", ["Family/Private.md", "../outside.md", ".git/config",
                                  "Notes/.hidden.md", "Notes/script.sh"])
def test_wiki_write_outside_prefixes_refused(api, path):
    assert api.put(f"/v1/wiki/pages/{path}", json={"content": "x"}).status_code in {403, 404}


def test_wiki_change_only_to_the_page_that_was_read(api, wiki_remote, tmp_path):
    url = "/v1/wiki/pages/Todos/Family.md"

    def put(content: str, read: str):
        return api.put(url, json={"content": content,
                                  "replaces": hashlib.sha256(read.encode()).hexdigest()})

    first = api.get(url).json()["content"]
    assert put("- [ ] One\n", first).status_code == 200
    assert put("- [ ] Two\n", first).status_code == 409
    # An edit in the wiki that the gateway has not pulled yet counts too.
    other = tmp_path / "other"
    git("clone", str(wiki_remote), str(other), cwd=tmp_path)
    (other / "Todos/Family.md").write_text("- [ ] By hand\n")
    git("commit", "-qam", "by hand", cwd=other)
    git("push", "-q", cwd=other)
    assert put("- [ ] Two\n", "- [ ] One\n").status_code == 409
    assert put("- [ ] Two\n", "- [ ] By hand\n").status_code == 200
    assert api.put("/v1/wiki/pages/Notes/New.md", json={
        "content": "x", "replaces": "0" * 64}).status_code == 409


def test_wiki_delete_only_the_page_that_was_read(api, wiki_remote, tmp_path):
    def delete(page: str, read: str):
        return api.request("DELETE", f"/v1/wiki/pages/{page}", json={
            "replaces": hashlib.sha256(read.encode()).hexdigest()})

    url = "/v1/wiki/pages/Notes/Old.md"
    api.put(url, json={"content": "# Old\n"})
    assert delete("Notes/Old.md", "# Older\n").status_code == 409
    assert delete("Family/Private.md", "x").status_code == 403
    assert api.request("DELETE", url, json={}).status_code == 422
    assert delete("Notes/Old", "# Old\n").json() == {"path": "Notes/Old.md"}
    assert api.get(url).status_code == 404
    assert delete("Notes/Old.md", "# Old\n").status_code == 409  # it is gone
    check = tmp_path / "check"
    git("clone", str(wiki_remote), str(check), cwd=tmp_path)
    assert not (check / "Notes/Old.md").exists()
    assert delete("Notes/Old.md", "").status_code == 409
    # Only if nobody made it in the meantime.
    new = {"content": "# Old\n", "replaces": hashlib.sha256(b"").hexdigest()}
    assert api.put(url, json=new).status_code == 200
    assert api.put(url, json=new | {"content": "# Mine\n"}).status_code == 409
    assert api.get(url).json()["content"] == "# Old\n"


def test_wiki_merges_concurrent_edits(api, wiki_remote, tmp_path):
    api.get("/v1/wiki/pages/Todos/Family.md")
    other = tmp_path / "other"
    git("clone", str(wiki_remote), str(other), cwd=tmp_path)
    (other / "Other.md").write_text("edited in GitQuire\n")
    git("add", ".", cwd=other)
    git("commit", "-m", "family edit", cwd=other)
    git("push", "origin", "HEAD:main", cwd=other)
    assert api.post("/v1/wiki/append/Notes/Inbox", json={"text": "- note"}).status_code == 200
    git("pull", cwd=other)
    assert (other / "Notes" / "Inbox.md").read_text() == "- note\n"


def test_messages_go_only_to_the_group_with_a_daily_cap(api, upstreams):
    assert api.post("/v1/messages", json={"text": "one"}).status_code == 200
    assert upstreams.sent[0]["recipients"] == [GROUP_ID]
    assert api.post("/v1/messages", json={"text": "two", "recipients": ["+1999"]}
                    ).status_code == 200
    assert upstreams.sent[1]["recipients"] == [GROUP_ID]
    assert api.post("/v1/messages", json={"text": "three"}).status_code == 429


def test_private_replies_only_to_allowlisted_people(api, upstreams):
    signal = api.app_state.signal
    msg = signal.accept(envelope("+10000000001", "hi", group=None))
    assert msg.sender_id.startswith("s-") and "1000" not in msg.sender_id
    assert api.post("/v1/messages", json={"text": "hi", "to": msg.sender_id}).status_code == 200
    assert upstreams.sent[0]["recipients"] == ["+10000000001"]
    for bad in ("+19999999999", "+10000000001", "Alex", "s-0000000000000000"):
        assert api.post("/v1/messages", json={"text": "hi", "to": bad}).status_code == 403
    assert len(upstreams.sent) == 1


def test_private_reply_goes_to_the_writer_even_with_shared_names(api, upstreams):
    signal = api.app_state.signal
    senders = {"+10000000001": "Alex", "+10000000009": "Alex"}
    signal.config = signal.config.model_copy(update={"senders": senders})
    second = signal.accept(envelope("+10000000009", "hi", group=None))
    assert api.post("/v1/messages", json={"text": "hi", "to": second.sender_id}
                    ).status_code == 200
    assert upstreams.sent[-1]["recipients"] == ["+10000000009"]


def test_direct_messages_can_be_turned_off(api):
    signal = api.app_state.signal
    signal.config = signal.config.model_copy(update={"direct_messages": False})
    assert signal.accept(envelope("+10000000001", "hi", group=None)) is None
    to = signal.sender_id("+10000000001")
    assert api.post("/v1/messages", json={"text": "hi", "to": to}).status_code == 403


def envelope(sender: str, text: str, group: str | None = GROUP_INTERNAL) -> dict:
    data: dict = {"message": text}
    if group:
        data["groupInfo"] = {"groupId": group}
    return {"envelope": {"sourceNumber": sender, "timestamp": 1, "dataMessage": data}}


def test_inbox_keeps_only_family_messages(api):
    signal = api.app_state.signal
    assert signal.accept(envelope("+19999999999", "hi")) is None
    assert signal.accept(envelope("+19999999999", "hi", group=None)) is None
    assert signal.accept(envelope("+10000000001", "hi", group="other")) is None
    direct = signal.accept(envelope("+10000000001", "hi", group=None))
    assert direct and direct.in_group is False and direct.sender == "Alex"
    long = signal.accept(envelope("+10000000001", "x" * 30_000, group=None))
    assert long.truncated and len(long.text) == 20_000 and not direct.truncated
    msg = signal.accept(envelope("+10000000001", "todo: milk"))
    assert msg and msg.sender == "Alex"
    inbox = api.get("/v1/messages/inbox", params={"after": msg.id - 1}).json()["messages"]
    assert [m["text"] for m in inbox] == ["todo: milk"]
    assert api.get("/v1/messages/inbox", params={"after": msg.id}).json()["messages"] == []


SAM = "8f0c3b1a-1111-4222-8333-944455556666"
BRAIN = {"number": "+10000000000", "uuid": "00000000-0000-4000-8000-0000000000aa"}


def addressed(text: str, mentions: list | None = None, quote: dict | None = None) -> dict:
    env = envelope("+10000000001", text)
    env["envelope"]["dataMessage"] |= {"mentions": mentions or []} | (
        {"quote": {"id": 1, "text": "x"} | quote} if quote else {})
    return env


def test_mentions_and_replies_tell_who_a_message_is_for(api):
    accept = api.app_state.signal.accept
    msg = accept(addressed("\ufffc what's on?", [BRAIN | {"start": 0, "length": 1}]))
    assert (msg.text, msg.to_brain, msg.to_members) == ("what's on?", "mention", [])
    # Positions count UTF-16 units: the emoji takes two.
    msg = accept(addressed("🎉 todo \ufffc and \ufffc", [
        {"number": None, "uuid": SAM, "start": 8, "length": 1},
        {"number": None, "uuid": BRAIN["uuid"][:-1] + "b", "start": 14, "length": 1}]))
    assert (msg.text, msg.to_brain) == ("🎉 todo @Sam and @someone", None)
    assert msg.to_members == ["Sam", "someone"]
    msg = accept(addressed("yes", quote={"authorNumber": BRAIN["number"],
                                         "authorUuid": BRAIN["uuid"]}))
    assert (msg.to_brain, msg.to_members) == ("reply", [])
    msg = accept(addressed("yes", quote={"authorNumber": None, "authorUuid": SAM}))
    assert (msg.to_brain, msg.to_members) == (None, ["Sam"])
    msg = accept(addressed("and this", quote={"authorNumber": "+10000000001"}))  # their own
    assert (msg.to_brain, msg.to_members) == (None, [])
    msg = accept(addressed("odd", [{"start": 99, "length": 1}, "x", {"start": "a"}]))
    assert msg.text == "odd"


def test_answers_do_not_use_up_the_daily_limit(api, upstreams):
    signal = api.app_state.signal

    def send(**extra):
        return api.post("/v1/messages", json={"text": "hi"} | extra).status_code
    group = signal.accept(envelope("+10000000001", "a question"))
    private = signal.accept(envelope("+10000000001", "a question", group=None))
    assert send(in_reply_to=group.id) == 200
    assert send(in_reply_to=private.id, to=private.sender_id) == 200
    # Counted: a second answer, and one that goes to another chat than the message came from.
    third = signal.accept(envelope("+10000000001", "secret", group=None))
    assert send(in_reply_to=group.id) == 200
    assert send(in_reply_to=third.id) == 200
    assert send() == 429 and send(in_reply_to=1) == 429  # the limit in this test is 2
    assert send(in_reply_to=third.id, to=third.sender_id) == 200


def test_only_accepted_messages_get_the_one_reaction(api, upstreams):
    msg = api.app_state.signal.accept(envelope("+10000000001", "a question"))
    url = f"/v1/messages/{msg.id}/seen"
    assert api.put("/v1/messages/1/seen").status_code == 404
    assert api.delete(url).status_code == 200 and upstreams.reactions == []  # nothing to remove
    for _ in range(2):
        assert api.put(url).status_code == 200
    for _ in range(2):
        assert api.delete(url).status_code == 200
    assert [m for m, _ in upstreams.reactions] == ["POST", "DELETE"]
    assert upstreams.reactions[0][1] == {
        "reaction": "👀", "recipient": GROUP_ID, "target_author": "+10000000001", "timestamp": 1}
    assert upstreams.sent == []


def with_file(sender: str, key: str = "a1.ics", kind: str = "application/octet-stream",
              name: str | None = "waste.ics", text: str | None = None) -> dict:
    env = envelope(sender, "")
    env["envelope"]["dataMessage"] |= {"message": text, "attachments": [
        {"id": key, "contentType": kind, "filename": name}]}
    return env


def soon_ics() -> bytes:
    day = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y%m%d")
    return (f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\nBEGIN:VEVENT\nUID:a\n"
            f"DTSTART;VALUE=DATE:{day}\nSUMMARY:Paper\nEND:VEVENT\nEND:VCALENDAR\n").encode()


def test_dates_of_a_shared_calendar_file(api, upstreams, tmp_path):
    upstreams.attachments["a1.ics"] = soon_ics()
    msg = api.app_state.signal.accept(with_file("+10000000001"))
    assert msg.text == ""
    [entry] = api.get("/v1/messages/inbox", params={"after": msg.id - 1}).json()["messages"]
    assert entry["files"] == [  # no attachment id
        {"name": "waste.ics", "calendar": True, "pdf": False, "image": False}]
    resp = api.get(f"/v1/messages/{msg.id}/files/0/dates")
    assert resp.status_code == 200
    assert [d["title"] for d in resp.json()["dates"]] == ["Paper"]
    assert "Paper" not in (tmp_path / "data" / "audit" / "audit.jsonl").read_text()


def test_only_calendar_files_of_family_messages_can_be_read(api, upstreams):
    signal = api.app_state.signal
    upstreams.attachments |= {"p.jpg": b"photo", "a1.ics": b"not a calendar",
                              "big.ics": b"x" * (600 * 1024)}
    assert signal.accept(with_file("+19999999999")) is None
    photo = signal.accept(with_file("+10000000001", "p.jpg", "image/jpeg", None))
    assert photo.files[0].calendar is False
    before = len(upstreams.requests)
    assert api.get(f"/v1/messages/{photo.id}/files/0/dates").status_code == 404
    assert api.get("/v1/messages/1/files/0/dates").status_code == 404
    assert len(upstreams.requests) == before  # refused without fetching anything
    wrong = signal.accept(with_file("+10000000001"))
    assert api.get(f"/v1/messages/{wrong.id}/files/0/dates").status_code == 422
    assert api.get(f"/v1/messages/{wrong.id}/files/1/dates").status_code == 404
    big = signal.accept(with_file("+10000000001", "big.ics"))
    assert api.get(f"/v1/messages/{big.id}/files/0/dates").json()["detail"] == (
        "the file is too large")
    gone = signal.accept(with_file("+10000000001", "gone.ics"))
    assert api.get(f"/v1/messages/{gone.id}/files/0/dates").status_code == 502


@pytest.mark.parametrize("key", ["../accounts.json", "a/b.ics", ".hidden.ics", "", None])
def test_attachment_ids_are_plain_file_names(api, key):
    env = with_file("+10000000001", text="hi")
    env["envelope"]["dataMessage"]["attachments"][0]["id"] = key
    assert api.app_state.signal.accept(env).files == []


def test_wiki_search_can_leave_out_a_folder(api):
    hits = api.get("/v1/wiki/search", params={"q": "stamps"}).json()["hits"]
    assert [h["path"] for h in hits] == ["Todos/Family.md"]
    assert api.get("/v1/wiki/search", params={"q": "stamps", "exclude": "Todos/"}
                   ).json()["hits"] == []


def test_llm_model_allowlist_and_no_streaming(api):
    body = {"model": "test-model", "messages": [], "stream": True, "tools": [{"x": 1}]}
    resp = api.post("/v1/llm/chat/completions", json=body)
    assert resp.status_code == 200 and resp.json()["stream"] is False
    bad = api.post("/v1/llm/chat/completions", json={"model": "other", "messages": []})
    assert bad.status_code == 403


def test_llm_reasoning_effort_is_passed_or_refused(api):
    ok = api.post("/v1/llm/chat/completions",
                  json={"model": "test-model", "messages": [], "reasoning_effort": "none"})
    assert ok.status_code == 200 and ok.json()["reasoning_effort"] == "none"
    bad = api.post("/v1/llm/chat/completions",
                   json={"model": "test-model", "messages": [], "reasoning_effort": "x" * 50})
    assert bad.status_code == 400


def llm_api(tmp_path, llm: dict, handler):
    (tmp_path / "llm").write_text("s3cr3t\n")
    return TestClient(create_app(
        AccessConfig.model_validate({"llm": {"models": ["m"], **llm}}), Secrets(tmp_path),
        tmp_path / "data", TOKEN, transport=httpx.MockTransport(handler), listen_signal=False),
        headers=HEADERS)


def test_llm_key_goes_to_the_provider_only_when_configured(tmp_path):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    ask = {"model": "m", "messages": []}
    hosted = llm_api(tmp_path, {"url": "https://llm.example.org/x/v1", "credential": "llm"},
                     handler)
    assert hosted.post("/v1/llm/chat/completions", json=ask).status_code == 200
    assert llm_api(tmp_path, {}, handler).post("/v1/llm/chat/completions",
                                               json=ask).status_code == 200
    assert str(seen[0].url) == "https://llm.example.org/x/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer s3cr3t"
    assert str(seen[1].url) == "http://host.docker.internal:11434/v1/chat/completions"
    assert "authorization" not in seen[1].headers


def test_llm_failure_names_the_status_but_not_the_answer(tmp_path):
    api = llm_api(tmp_path, {"url": "https://llm.example.org/v1", "credential": "llm"},
                  lambda _: httpx.Response(401, text="bad key s3cr3t"))
    resp = api.post("/v1/llm/chat/completions", json={"model": "m", "messages": []})
    assert resp.status_code == 502 and "HTTP 401" in resp.text and "s3cr3t" not in resp.text


def test_llm_limit_is_passed_on(tmp_path):
    answers = [
        httpx.Response(200, json={}, headers={"X-RateLimit-Limit": "60", "X-Other": "x"}),
        httpx.Response(429, headers={"Retry-After": "30", "X-RateLimit-Limit": "sixty"})]
    api = llm_api(tmp_path, {"url": "https://llm.example.org/v1", "credential": "llm"},
                  lambda _: answers.pop(0))
    ask = {"model": "m", "messages": []}
    ok = api.post("/v1/llm/chat/completions", json=ask)
    assert ok.headers["X-RateLimit-Limit"] == "60" and "X-Other" not in ok.headers
    refused = api.post("/v1/llm/chat/completions", json=ask)
    assert refused.status_code == 429 and "HTTP 429" in refused.text
    assert refused.headers["Retry-After"] == "30" and "X-RateLimit-Limit" not in refused.headers


def test_audit_log_has_no_content(api, tmp_path):
    api.post("/v1/wiki/append/Notes/Inbox", json={"text": "very private note"})
    log = (tmp_path / "data" / "audit" / "audit.jsonl").read_text()
    assert "wiki.append" in log and "very private" not in log


def test_shared_wiki_is_readable(api):
    assert api.get("/v1/capabilities").json()["shared_wikis"] == ["family"]
    paths = api.get("/v1/shared-wikis/family/list").json()["paths"]
    assert paths == ["Haushalt/Müllabfuhr.md"]
    page = api.get("/v1/shared-wikis/family/pages/Haushalt/Müllabfuhr").json()
    assert "Gelbe Tonne" in page["content"]
    hits = api.get("/v1/shared-wikis/family/search", params={"q": "tonne"}).json()["hits"]
    assert hits[0]["path"] == "Haushalt/Müllabfuhr.md"
    assert api.get("/v1/shared-wikis/other/list").status_code == 404
    tasks = api.get("/v1/shared-wikis/family/tasks").json()["hits"]
    assert [t["line"] for t in tasks] == ["<!-- relevant from mid-January -->",
                                          "- [ ] Tonne putzen due: 2026-12-23"]
    assert api.get("/v1/shared-wikis/family/pages/../../wiki/Todos/Family").status_code in {
        403, 404}


@pytest.mark.parametrize("method,path", [
    ("PUT", "/v1/shared-wikis/family/pages/Haushalt/Neu"),
    ("POST", "/v1/shared-wikis/family/pages/Haushalt/Neu"),
    ("POST", "/v1/shared-wikis/family/append/Haushalt/Neu"),
    ("DELETE", "/v1/shared-wikis/family/pages/Haushalt/Müllabfuhr"),
])
def test_shared_wiki_has_no_write_routes(api, method, path):
    assert api.request(method, path, json={"content": "x", "text": "x"}).status_code in {
        404, 405}


async def test_shared_wiki_connector_refuses_writes(tmp_path, secrets_dir, family_remote):
    from gateway.connectors.wiki import PathRefused, WikiConnector
    cfg = make_config(family_remote=family_remote)
    w = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "fw",
                      cfg.shared_wikis[0].as_wiki(), read_only=True)
    with pytest.raises(PathRefused):
        await w.write("Notes/x", "x", None)
    with pytest.raises(PathRefused):
        w._commit_and_push("Haushalt/Müllabfuhr.md", "x")


def envelope_uuid(uuid: str, text: str) -> dict:
    return {"envelope": {"source": uuid, "sourceUuid": uuid, "sourceNumber": None,
                         "timestamp": 1,
                         "dataMessage": {"message": text,
                                         "groupInfo": {"groupId": GROUP_INTERNAL}}}}


def test_a_message_that_signal_takes_too_long_for_may_be_sent(api, upstreams, monkeypatch):
    def slow(request):
        raise httpx.ReadTimeout("", request=request)
    monkeypatch.setattr(api.app.state.signal, "transport", httpx.MockTransport(slow))
    assert api.post("/v1/messages", json={"text": "hi"}).status_code == 504


def test_senders_can_be_uuids_when_numbers_are_hidden(api):
    signal = api.app_state.signal
    msg = signal.accept(envelope_uuid("8f0c3b1a-1111-4222-8333-944455556666", "todo: milk"))
    assert msg and msg.sender == "Sam"
    assert signal.accept(envelope_uuid("00000000-1111-4222-8333-944455556666", "hi")) is None


@pytest.mark.parametrize("sender", ["0049 123", "Sam", "+0123456789", "not-a-uuid"])
def test_sender_keys_must_be_numbers_or_uuids(sender):
    with pytest.raises(ValueError):
        AccessConfig.model_validate({"signal": {"number": "+10000000000", "group_id": GROUP_ID,
                                                "senders": {sender: "x"}}})


def test_a_refused_wiki_login_tells_the_brain_only_that(api, monkeypatch):
    from gateway.connectors.wiki import WikiConnector, WikiLoginError

    async def refused(self, path):
        raise WikiLoginError("git pull failed: secret detail")
    monkeypatch.setattr(WikiConnector, "read", refused)
    resp = api.get("/v1/wiki/pages/Todos/Family.md")
    assert resp.status_code == 502
    assert resp.json()["detail"] == "wiki.read: login failed"


@pytest.mark.parametrize("headers", [{"Authorization": ""}, {"Authorization": "Bearer wrong"}])
@pytest.mark.parametrize("path", ["/v1/capabilities", "/v1/messages/inbox", "/nope"])
def test_every_route_needs_the_token(api, path, headers):
    assert api.get(path, headers=headers).status_code == 401
    assert api.post("/v1/messages", json={"text": "x"}, headers=headers).status_code == 401
    assert api.get("/healthz", headers=headers).status_code == 200


def test_refused_callers_do_not_fill_the_audit_log(api, tmp_path):
    for _ in range(5):
        api.get("/v1/capabilities", headers={"Authorization": ""})
    assert (tmp_path / "data" / "audit" / "audit.jsonl").read_text().count('"access"') == 1


def stored(upstreams: Upstreams) -> set[str]:
    return set(upstreams.attachments)


async def test_files_of_dropped_messages_are_deleted(api, upstreams):
    signal = api.app_state.signal
    upstreams.attachments |= {"a1.ics": b"x", "thumb": b"x", "keep.ics": b"x"}
    await signal.handle(with_file("+10000000001", "keep.ics"))
    dropped = with_file("+19999999999")
    dropped["envelope"]["dataMessage"]["quote"] = {"attachments": [
        {"thumbnail": {"contentType": "image/jpeg", "id": "thumb"}},
        {"contentType": "text/calendar", "id": "keep.ics"}]}
    await signal.handle(dropped)
    assert stored(upstreams) == {"keep.ics"}


async def test_stored_files_go_after_a_day(api, upstreams, monkeypatch):
    signal = api.app_state.signal
    upstreams.attachments |= {"a1.ics": soon_ics(), "older": b"x"}
    msg = signal.accept(with_file("+10000000001"))
    await signal.clean_files()
    assert stored(upstreams) == {"a1.ics", "older"}  # "older" may belong to a message on its way
    upstreams.attachments["new"] = b"x"
    await signal.clean_files()
    assert stored(upstreams) == {"a1.ics", "new"}
    assert api.get(f"/v1/messages/{msg.id}/files/0/dates").status_code == 200
    signal._origins[msg.id].received -= 25 * 3600
    await signal.clean_files()
    assert api.get(f"/v1/messages/{msg.id}/files/0/dates").status_code == 404
    await signal.clean_files()
    assert stored(upstreams) == set()


async def test_no_answer_from_signal_does_not_stop_receiving(api, upstreams, monkeypatch):
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    signal = api.app_state.signal
    monkeypatch.setattr(signal, "transport", httpx.MockTransport(down))
    await signal.handle(with_file("+19999999999"))
    await signal.handle(envelope("+10000000001", "still here"))
    assert signal.inbox[-1].text == "still here"


def test_llm_limits(tmp_path):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": []})

    url = "/v1/llm/chat/completions"
    with llm_api(tmp_path, {"max_calls_per_day": 3, "max_tokens": 500}, answer) as client:
        assert client.post(url, json={"model": "m", "max_tokens": 9000}).status_code == 200
        assert client.post(url, json={"model": "m", "max_tokens": 20}).status_code == 200
        assert client.post(url, json={"model": "m"}).status_code == 200
        assert [b["max_tokens"] for b in seen] == [500, 20, 500]
        for bad in ("9", -1, True, None):
            assert client.post(url, json={"model": "m", "max_tokens": bad}).status_code == 400
        assert client.post(url, content=b"x" * (10 * 1024 * 1024 + 1)).status_code == 413
        assert client.post(url, content=b"[]").status_code == 422
        over = client.post(url, json={"model": "m"})
        assert over.status_code == 429 and int(over.headers["Retry-After"]) > 0
    assert len(seen) == 3
    with llm_api(tmp_path, {"max_calls_per_day": 3}, answer) as client:  # a restart changes nothing
        assert client.post(url, json={"model": "m"}).status_code == 429
    assert "daily limit" in (tmp_path / "data" / "audit" / "audit.jsonl").read_text()
