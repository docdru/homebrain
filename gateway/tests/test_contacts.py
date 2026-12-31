import json

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import AccessConfig, ConfigError, Secrets, check_secrets
from gateway.connectors.contacts import parse_birthday
from gateway.connectors.signal import SignalConnector
from gw_fakes import Upstreams, vcard
from gw_helpers import GROUP_ID, HEADERS, TOKEN

ALEX_UUID = "00000000-0000-4000-8000-000000000001"
ALEX, ALEX_NUMBER, SAM = (SignalConnector.sender_id(k) for k in (
    ALEX_UUID, "+10000000001", "+10000000002"))


def make_config(**changes) -> AccessConfig:
    raw = {
        "contacts": [
            {"id": "alex", "url": "https://dav.example.org/carddav/principal/alex/own/",
             "credential": "rustical-alex", "visible_to": ["Alex"]},
            {"id": "family", "url": "https://dav.example.org/carddav/principal/family/shared/",
             "credential": "rustical", "visible_to": "family"}],
        "signal": {"number": "+10000000000", "group_id": GROUP_ID,
                   "senders": {"+10000000001": "Alex", ALEX_UUID: "Alex",
                               "+10000000002": "Sam"}},
    }
    return AccessConfig.model_validate({**raw, **changes})


@pytest.fixture
def upstreams() -> Upstreams:
    return Upstreams()


@pytest.fixture
def api(tmp_path, secrets_dir, upstreams):
    app = create_app(make_config(), Secrets(secrets_dir), tmp_path / "data", TOKEN,
                     transport=httpx.MockTransport(upstreams.handler), listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        yield client


@pytest.mark.parametrize("value,expected", [
    ("1980-02-03", (2, 3, 1980)), ("19800203", (2, 3, 1980)),
    ("1980-02-03T00:00:00Z", (2, 3, 1980)), ("19800203T000000", (2, 3, 1980)),
    ("--02-03", (2, 3, None)), ("--0203", (2, 3, None)), ("1604-02-29", (2, 29, None)),
])
def test_birthday_formats(value, expected):
    b = parse_birthday(vcard("FN:Mia", f"BDAY:{value}"), private=False)
    assert b is not None and (b.month, b.day, b.year) == expected


@pytest.mark.parametrize("value", ["", "1980", "1980-02", "---03", "1980-13-01", "1980-02-30",
                                   "spring"])
def test_unusable_birthdays(value):
    assert parse_birthday(vcard("FN:Mia", f"BDAY:{value}"), private=False) is None


@pytest.mark.parametrize("lines,name", [
    (["FN:Example\\, Mia\\nfoo"], "Example, Mia foo"),
    (["FN:A very long", "  name"], "A very long name"),
    (['FN;X-NOTE="a:b;c":Mia'], "Mia"),
    (["FN:", "N:Example;Mia;;;"], "Mia Example"),
])
def test_names(lines, name):
    b = parse_birthday(vcard(*lines, "BDAY:--0203"), private=False)
    assert b is not None and b.name == name


def test_the_group_sees_only_family_contacts_and_only_birthdays(api, upstreams, tmp_path):
    resp = api.get("/v1/birthdays")
    assert resp.json() == {"unreadable": 1, "birthdays": [
        {"name": "Oma Example", "month": 2, "day": 29, "year": None, "private": False},
        {"name": "Mia Example", "month": 12, "day": 28, "year": 2018, "private": False}]}
    assert [r.method for r in upstreams.requests] == ["REPORT"]
    assert "/family/" in upstreams.requests[0].url.path
    log = (tmp_path / "data" / "audit" / "audit.jsonl").read_text()
    assert "Example" not in log and json.loads(log)["count"] == 2


@pytest.mark.parametrize("to", [ALEX, ALEX_NUMBER])
def test_a_person_also_sees_their_own_contacts(api, upstreams, to):
    found = {b["name"]: b for b in api.get("/v1/birthdays", params={"to": to}).json()["birthdays"]}
    assert found["Colleague Example"]["private"] is True
    # In both books: not private, with the year from the private one.
    assert found["Oma Example"]["private"] is False and found["Oma Example"]["year"] == 1950
    assert len({r.headers["Authorization"] for r in upstreams.requests}) == 2


def test_others_do_not_see_them(api):
    names = [b["name"] for b in api.get("/v1/birthdays", params={"to": SAM}).json()["birthdays"]]
    assert names == ["Oma Example", "Mia Example"]
    assert api.get("/v1/birthdays", params={"to": "s-nobody"}).status_code == 403


def test_capabilities_name_the_private_reader_once_by_uuid(api):
    caps = api.get("/v1/capabilities").json()
    assert caps["contacts"] == ["alex", "family"] and caps["birthday_recipients"] == [ALEX]


def test_no_contacts_configured(tmp_path, secrets_dir):
    app = create_app(make_config(contacts=[]), Secrets(secrets_dir), tmp_path / "data", TOKEN,
                     listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        assert client.get("/v1/birthdays").status_code == 404


def test_a_server_error_is_reported_without_details(tmp_path, secrets_dir):
    app = create_app(make_config(), Secrets(secrets_dir), tmp_path / "data", TOKEN,
                     transport=httpx.MockTransport(lambda r: httpx.Response(401)),
                     listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        resp = client.get("/v1/birthdays")
    assert resp.status_code == 502
    assert resp.json()["detail"] == "contacts.birthdays: upstream error"


@pytest.mark.parametrize("visible_to,direct,problem", [
    (["Nobody"], True, "not in signal.senders"),
    ([], True, "empty"),
    (["Alex"], False, "direct_messages"),
])
def test_bad_visibility_stops_the_gateway(secrets_dir, visible_to, direct, problem):
    config = make_config()
    config.contacts[0].visible_to = visible_to
    config.signal.direct_messages = direct
    with pytest.raises(ConfigError, match=problem):
        check_secrets(config, Secrets(secrets_dir))


def test_visibility_must_be_stated():
    with pytest.raises(ValueError, match="visible_to"):
        make_config(contacts=[{"id": "x", "url": "https://dav.example.org/x/",
                               "credential": "rustical"}])
