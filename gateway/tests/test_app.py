from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import AccessConfig, Secrets
from gw_fakes import Upstreams
from gw_helpers import GROUP_ID, GROUP_INTERNAL, git


@pytest.fixture
def upstreams() -> Upstreams:
    return Upstreams()


def make_config(wiki_remote: Path | None = None, authelia: bool = True,
                family_remote: Path | None = None) -> AccessConfig:
    raw = {
        "calendars": [{"id": "family", "url": "https://dav.example.org/cal/family/",
                       "credential": "rustical", "hide_fields": ["description"]}],
        "own_calendar": {"url": "https://dav.example.org/cal/brain/", "credential": "rustical",
                         "max_new_per_day": 3},
        "files": {"url": "https://files.example.org", "credential": "seafile",
                  "library": "lib1", "writable_dirs": ["/Brain/"],
                  "behind_authelia": authelia},
        "signal": {"number": "+10000000000", "group_id": GROUP_ID,
                   "senders": {"+10000000001": "Alex", "+10000000002": "Sam"},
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
                     tmp_path / "data",
                     transport=httpx.MockTransport(upstreams.handler), listen_signal=False)
    with TestClient(app) as client:
        client.app_state = app.state  # type: ignore[attr-defined]
        yield client


WEEK = {"start": "2026-12-21T00:00:00+01:00", "end": "2026-12-28T00:00:00+01:00"}


def test_routes_are_the_documented_ones(api):
    writes = sorted((m, r.path) for r in api.app.routes for m in getattr(r, "methods", ())
                    if m not in {"GET", "HEAD"})
    assert writes == [
        ("DELETE", "/v1/own-calendar/events/{uid}"),
        ("POST", "/v1/llm/chat/completions"),
        ("POST", "/v1/messages"),
        ("POST", "/v1/own-calendar/events"),
        ("POST", "/v1/wiki/append/{path:path}"),
        ("PUT", "/v1/files/text"),
        ("PUT", "/v1/wiki/pages/{path:path}"),
    ]


def test_calendar_expands_recurrence_and_hides_fields(api, upstreams):
    resp = api.get("/v1/calendar/events", params={**WEEK, "calendars": "family"})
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
    assert hits == [{"path": "Todos/Family.md", "line": "- [ ] Milk"}]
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


def envelope(sender: str, text: str, group: str | None = GROUP_INTERNAL) -> dict:
    data: dict = {"message": text}
    if group:
        data["groupInfo"] = {"groupId": group}
    return {"envelope": {"sourceNumber": sender, "timestamp": 1, "dataMessage": data}}


def test_inbox_keeps_only_family_messages_in_the_group(api):
    signal = api.app_state.signal
    assert signal.accept(envelope("+19999999999", "hi")) is None
    assert signal.accept(envelope("+10000000001", "hi", group="other")) is None
    assert signal.accept(envelope("+10000000001", "hi", group=None)) is None
    msg = signal.accept(envelope("+10000000001", "todo: milk"))
    assert msg and msg.sender == "Alex"
    inbox = api.get("/v1/messages/inbox", params={"after": msg.id - 1}).json()["messages"]
    assert [m["text"] for m in inbox] == ["todo: milk"]
    assert api.get("/v1/messages/inbox", params={"after": msg.id}).json()["messages"] == []


def test_llm_model_allowlist_and_no_streaming(api):
    body = {"model": "test-model", "messages": [], "stream": True, "tools": [{"x": 1}]}
    resp = api.post("/v1/llm/chat/completions", json=body)
    assert resp.status_code == 200 and resp.json()["stream"] is False
    bad = api.post("/v1/llm/chat/completions", json={"model": "other", "messages": []})
    assert bad.status_code == 403


def test_audit_log_has_no_content(api, tmp_path):
    api.post("/v1/wiki/append/Notes/Inbox", json={"text": "very private note"})
    log = (tmp_path / "data" / "audit" / "audit.jsonl").read_text()
    assert "wiki.append" in log and "very private" not in log


def test_own_calendar_create_read_delete(api, upstreams):
    created = api.post("/v1/own-calendar/events", json={
        "title": "Order gift for Oma", "start": "2026-12-23T09:00:00+01:00",
        "alarm_minutes_before": 0})
    assert created.status_code == 200
    uid = created.json()["uid"]
    assert list(upstreams.own_events) == [f"{uid}.ics"]
    ics = upstreams.own_events[f"{uid}.ics"].decode()
    assert "DTSTART:20261223T080000Z" in ics and "BEGIN:VALARM" in ics
    put = next(r for r in upstreams.requests if r.method == "PUT")
    assert put.headers["If-None-Match"] == "*"

    events = api.get("/v1/calendar/events", params={**WEEK, "calendars": "brain"}).json()
    assert [e["title"] for e in events["events"]] == ["Order gift for Oma"]
    assert api.get("/v1/capabilities").json()["own_calendar"] == "brain"

    assert api.delete(f"/v1/own-calendar/events/{uid}").status_code == 200
    assert upstreams.own_events == {}
    assert api.delete(f"/v1/own-calendar/events/{uid}").status_code == 404


def test_own_calendar_all_day_event(api, upstreams):
    resp = api.post("/v1/own-calendar/events", json={
        "title": "Bin day", "start": "2026-12-24", "alarm_minutes_before": -540})
    assert resp.status_code == 200
    ics = next(iter(upstreams.own_events.values())).decode()
    assert "DTSTART;VALUE=DATE:20261224" in ics and "DTEND;VALUE=DATE:20261225" in ics
    assert "TRIGGER:PT9H" in ics


@pytest.mark.parametrize("uid", ["swim-1", "../family/swim-1", "homebrain-x",
                                 "homebrain-" + "0" * 31])
def test_own_calendar_cannot_delete_other_events(api, upstreams, uid):
    assert api.delete(f"/v1/own-calendar/events/{uid}").status_code in {403, 404}
    assert not any(r.method == "DELETE" for r in upstreams.requests)


@pytest.mark.parametrize("body", [
    {"title": "x", "start": "2026-12-23T09:00:00"},
    {"title": "x", "start": "2026-12-23T09:00:00+01:00", "end": "2026-12-23T08:00:00+01:00"},
    {"title": "x", "start": "2026-12-23", "end": "2026-12-23T10:00:00+01:00"},
    {"title": "", "start": "2026-12-23"},
])
def test_own_calendar_rejects_bad_events(api, upstreams, body):
    assert api.post("/v1/own-calendar/events", json=body).status_code in {400, 422}
    assert upstreams.own_events == {}


def test_own_calendar_daily_cap(api):
    for _ in range(3):
        assert api.post("/v1/own-calendar/events",
                        json={"title": "x", "start": "2026-12-24"}).status_code == 200
    assert api.post("/v1/own-calendar/events",
                    json={"title": "x", "start": "2026-12-24"}).status_code == 429


def test_family_calendars_never_get_writes(api, upstreams):
    api.post("/v1/own-calendar/events", json={"title": "x", "start": "2026-12-24"})
    api.get("/v1/calendar/events", params=WEEK)
    for r in upstreams.requests:
        if r.url.path.startswith("/cal/family/"):
            assert r.method == "REPORT"


def test_shared_wiki_is_readable(api):
    assert api.get("/v1/capabilities").json()["shared_wikis"] == ["family"]
    paths = api.get("/v1/shared-wikis/family/list").json()["paths"]
    assert paths == ["Haushalt/Müllabfuhr.md"]
    page = api.get("/v1/shared-wikis/family/pages/Haushalt/Müllabfuhr").json()
    assert "Gelbe Tonne" in page["content"]
    hits = api.get("/v1/shared-wikis/family/search", params={"q": "tonne"}).json()["hits"]
    assert hits[0]["path"] == "Haushalt/Müllabfuhr.md"
    assert api.get("/v1/shared-wikis/other/list").status_code == 404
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
