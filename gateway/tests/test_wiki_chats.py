"""A Signal group about one wiki: who is heard there, where answers go, and what can change."""

import base64
import hashlib

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import AccessConfig, ConfigError, Secrets, check_secrets, private_values
from gateway.connectors.weblink import own_hosts
from gw_fakes import Upstreams
from gw_helpers import GROUP_ID, GROUP_INTERNAL, HEADERS, TOKEN, git

from gateway import groups

CHAT_INTERNAL = base64.b64encode(bytes(range(1, 33))).decode()
CHAT_ID = "group." + base64.b64encode(CHAT_INTERNAL.encode()).decode()
ALEX, SAM = "+10000000001", "+10000000002"
PAGES = "/v1/wiki-chats/notes/pages"


def rules(repo: str, **chat) -> dict:
    return {
        "signal": {"number": "+10000000000", "group_id": GROUP_ID,
                   "senders": {ALEX: "Alex", SAM: "Sam"}, "max_per_day": 2},
        "wiki_chats": [{"id": "notes", "group_id": CHAT_INTERNAL, "people": ["Alex"],
                        "repo": repo, "author_name": "Brain", **chat}]}


@pytest.fixture
def upstreams() -> Upstreams:
    return Upstreams()


@pytest.fixture
def api(tmp_path, secrets_dir, upstreams, family_remote):
    app = create_app(AccessConfig.model_validate(rules(str(family_remote))), Secrets(secrets_dir),
                     tmp_path / "data", TOKEN,
                     transport=httpx.MockTransport(upstreams.handler), listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        yield client


def envelope(sender: str, group: str | None) -> dict:
    data: dict = {"message": "hi"}
    if group:
        data["groupInfo"] = {"groupId": group}
    return {"envelope": {"sourceNumber": sender, "timestamp": 1, "dataMessage": data}}


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_only_its_people_are_heard_there(api):
    signal = api.app.state.signal
    got = signal.accept(envelope(ALEX, CHAT_INTERNAL))
    assert got and got.wiki_chat == "notes" and not got.in_group
    assert signal.accept(envelope(SAM, CHAT_INTERNAL)) is None
    assert signal.accept(envelope("+19999999999", CHAT_INTERNAL)) is None
    for group in (GROUP_INTERNAL, None):
        other = signal.accept(envelope(SAM, group))
        assert other and other.wiki_chat == "" and other.in_group is (group is not None)


def test_answers_and_reactions_go_to_that_group(api, upstreams):
    got = api.app.state.signal.accept(envelope(ALEX, CHAT_INTERNAL))
    for _ in range(2):
        assert api.post("/v1/messages", json={
            "text": "x", "to": "wiki-chat:notes", "in_reply_to": got.id}).is_success
    assert [m["recipients"] for m in upstreams.sent] == [[CHAT_ID]] * 2
    assert api.app.state.signal.sent.today() == 1  # the first was the answer to a message
    assert api.put(f"/v1/messages/{got.id}/seen").is_success
    assert upstreams.reactions[0][1]["recipient"] == CHAT_ID
    assert api.post("/v1/messages", json={"text": "x", "to": "wiki-chat:no"}).status_code == 403


def test_every_page_can_change_but_only_as_it_was_read(api, family_remote, tmp_path):
    page = f"{PAGES}/Haushalt/M%C3%BCllabfuhr.md"
    text = api.get(page).json()["content"]
    new = {"content": "# Neu\n", "message": "Alex: shorter"}
    assert api.put(page, json=new).status_code == 400
    assert api.put(page, json={**new, "replaces": sha("old")}).status_code == 409
    assert api.put(page, json={**new, "replaces": sha(text)}).is_success
    assert api.put(f"{PAGES}/Ideen%3F.md", json={**new, "replaces": sha("")}).is_success
    assert api.get("/v1/wiki-chats/notes/list").json()["paths"] == [
        "Haushalt/Müllabfuhr.md", "Ideen?.md"]
    assert api.request("DELETE", page, json={"replaces": sha("# Neu\n")}).is_success
    assert git("log", "-3", "--format=%an: %s", "main", cwd=family_remote).splitlines() == [
        "Brain: Delete Haushalt/Müllabfuhr.md", "Brain: Alex: shorter", "Brain: Alex: shorter"]


@pytest.mark.parametrize("path", [".git/config.md", "..%2Fx.md", ".hidden/a.md", "a.txt"])
def test_unsafe_pages_are_refused(api, path):
    assert api.put(f"{PAGES}/{path}", json={"content": "x", "replaces": sha("")}
                   ).status_code in {403, 404}


def test_other_wikis_are_out_of_reach(api):
    assert api.get("/v1/wiki-chats/other/list").status_code == 404
    assert api.get("/v1/wiki/list").status_code == 404
    assert api.get("/v1/capabilities").json()["shared_wikis"] == []


def test_find_puts_the_best_page_first(api):
    for name, text in (("A", "the boiler\n" * 9), ("B", "intro\nthe boiler service is in May\n"),
                       ("Service", "nothing\n"), ("C", "the\n"),
                       ("D", "x" * 900 + " service " + "y" * 900 + "\n")):
        assert api.put(f"{PAGES}/{name}.md", json={"content": text, "replaces": sha("")}
                       ).is_success
    hits = api.get("/v1/wiki-chats/notes/find", params={"q": "the boiler service?"}).json()["hits"]
    assert hits[0] == {"path": "B.md", "number": 2, "line": "the boiler service is in May"}
    assert {"path": "Service.md", "number": 0, "line": ""} in hits
    assert sum(h["path"] == "A.md" for h in hits) == 4
    long = next(h["line"] for h in hits if h["path"] == "D.md")
    assert "service" in long and len(long) < 310
    assert api.get("/v1/wiki-chats/notes/find", params={"q": "?"}).json()["hits"] == []


URL = "https://git.example.org/alex/my-wiki.git"


@pytest.mark.parametrize("change,why", [
    ({"group_id": GROUP_ID}, "not the family group"),
    ({"people": ["Kim"]}, "not in signal.senders"),
    ({"repo": "https://git.example.org/alex/family-wiki"}, "only once"),
])
def test_rules_that_would_mix_the_chats_are_refused(secrets_dir, change, why):
    raw = rules(URL, credential="rustical", **{k: v for k, v in change.items() if k != "repo"})
    raw["wiki_chats"][0].update(change)
    raw["shared_wikis"] = [{"id": "family", "credential": "rustical",
                            "repo": "https://git.example.org/alex/family-wiki.git"}]
    with pytest.raises(ConfigError, match=why):
        check_secrets(AccessConfig.model_validate(raw), Secrets(secrets_dir))


def test_good_rules_pass_and_stay_out_of_the_log(secrets_dir):
    config = AccessConfig.model_validate(rules(URL, credential="rustical"))
    check_secrets(config, Secrets(secrets_dir))
    assert {CHAT_ID, URL} <= set(private_values(config))
    assert "git.example.org" in own_hosts(config)


def test_the_groups_are_listed_with_names():
    config = AccessConfig.model_validate(rules(URL))
    shown = groups.describe([
        {"name": "Family", "id": GROUP_ID, "member": True, "members": [ALEX, SAM, "+10000000000"]},
        {"name": "My wiki", "id": CHAT_ID, "member": False, "members": [ALEX]}], config.signal)
    assert "Family (the family group)" in shown and "members: Alex, Sam\n" in shown
    assert f'My wiki (invited, not in it yet)\n  group_id: "{CHAT_ID}"' in shown
