import json

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import AccessConfig, ConfigError, Secrets, check_secrets
from gateway.connectors.shopping import ShoppingConnector, ShoppingError
from gw_helpers import HEADERS
from gw_helpers import TOKEN as BRAIN_TOKEN

TOKEN = "shop-token-for-tests-only"  # noqa: S105 - invented
URL = "https://shop.example.org/api/mcp"
MILK = {"id": "e1", "name": "Milk", "one_off": False, "quantity": 2, "unit": "l",
        "note": "the fresh one", "category": "Dairy", "buy_at": ["Corner Shop"],
        "not_at": [{"store": "Big Market", "reason": "too expensive"}]}
ANSWERS = {
    "get_shopping_list": {"open": [MILK], "in_cart": [], "stores": ["Corner Shop"],
                          "units": ["l"]},
    "search_items": {"total": 1, "items": [{
        "name": "Milk", "aliases": "Milch", "category": "Dairy", "stock": "low", "on_list": True,
        "usual_quantity": 1, "usual_unit": "l", "buy_at": ["Corner Shop"], "not_at": [],
        "products": [{"name": "Farm Milk", "pack": "1 l", "verdict": "preferred", "reason": "",
                      "prices": [{"store": "Corner Shop", "price": 1.49,
                                  "seen": "2026-12-01"}]}]}]},
}


class App:
    """Answers like ShopApp's MCP server."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer: httpx.Response | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.answer is not None:
            return self.answer
        data = ANSWERS[json.loads(request.content)["params"]["name"]]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {
            "content": [], "structuredContent": data, "isError": False}})


def make_config(url: str = URL) -> AccessConfig:
    return AccessConfig.model_validate({"shopping": {"url": url, "credential": "shopapp"}})


@pytest.fixture
def shop_app() -> App:
    return App()


@pytest.fixture
def secrets(secrets_dir) -> Secrets:
    (secrets_dir / "shopapp").write_text(TOKEN + "\n")
    return Secrets(secrets_dir)


@pytest.fixture
def api(tmp_path, secrets, shop_app):
    app = create_app(make_config(), secrets, tmp_path / "data", BRAIN_TOKEN,
                     transport=httpx.MockTransport(shop_app), listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        yield client


def test_the_list_without_what_the_brain_does_not_need(api, shop_app, tmp_path):
    found = api.get("/v1/shopping/list").json()
    assert found["in_cart"] == [] and "stores" not in found
    assert found["open"] == [{
        "name": "Milk", "item": None, "quantity": 2, "unit": "l", "note": "the fresh one",
        "category": "Dairy", "buy_at": ["Corner Shop"],
        "not_at": [{"store": "Big Market", "reason": "too expensive"}]}]
    request = shop_app.requests[0]
    assert str(request.url) == URL and request.headers["Authorization"] == f"Bearer {TOKEN}"
    # The app refuses a request whose headers and body differ.
    params = json.loads(request.content)["params"]
    assert request.headers["Mcp-Name"] == params["name"] == "get_shopping_list"
    assert (request.headers["MCP-Protocol-Version"]
            == params["_meta"]["io.modelcontextprotocol/protocolVersion"])
    log = (tmp_path / "data" / "audit" / "audit.jsonl").read_text()
    assert "Milk" not in log and json.loads(log)["count"] == 1


@pytest.mark.parametrize("params,arguments", [({}, {}), ({"q": "milk"}, {"query": "milk"})])
def test_items(api, shop_app, params, arguments):
    found = api.get("/v1/shopping/items", params=params).json()
    assert found["total"] == 1 and found["items"][0]["stock"] == "low"
    assert found["items"][0]["products"][0]["prices"][0]["price"] == 1.49
    assert json.loads(shop_app.requests[0].content)["params"]["arguments"] == arguments


def test_nothing_can_be_changed(api, shop_app):
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        for route in ("/v1/shopping/list", "/v1/shopping/items"):
            assert api.request(method, route, json={}).status_code == 405
    assert shop_app.requests == []


async def test_the_client_refuses_a_writing_tool(secrets, shop_app):
    connector = ShoppingConnector(make_config().shopping, secrets, httpx.MockTransport(shop_app))
    with pytest.raises(ShoppingError, match="reading tools"):
        await connector._call("add_to_list", {})  # type: ignore[arg-type]
    assert shop_app.requests == []


@pytest.mark.parametrize("answer,detail,logged", [
    (httpx.Response(401), "login failed", "HTTP 401 (wrong token)"),
    (httpx.Response(403), "upstream error", "does not let this address in"),
    (httpx.Response(404), "upstream error", "switched off"),
    (httpx.Response(302, headers={"Location": "https://elsewhere.example.org"}),
     "upstream error", "HTTP 302"),
    (httpx.Response(200, text="<html>"), "upstream error", "not JSON"),
    (httpx.Response(200, json={"result": {"isError": True, "content": [
        {"type": "text", "text": "private"}]}}), "upstream error", "could not run"),
    (httpx.Response(200, json={"result": {"structuredContent": {"open": [{"note": "private"}]}}}),
     "upstream error", "1 fields do not fit"),
])
def test_failures_say_why_in_the_log_only(api, shop_app, caplog, answer, detail, logged):
    shop_app.answer = answer
    resp = api.get("/v1/shopping/list")
    assert resp.status_code == 502 and resp.json()["detail"] == f"shopping.list: {detail}"
    assert logged in caplog.text
    assert "private" not in caplog.text and TOKEN not in caplog.text
    assert len(shop_app.requests) == 1


def test_not_configured(tmp_path, secrets):
    app = create_app(AccessConfig(), secrets, tmp_path / "data", BRAIN_TOKEN, listen_signal=False)
    with TestClient(app, headers=HEADERS) as client:
        assert client.get("/v1/shopping/list").status_code == 404
        assert client.get("/v1/capabilities").json()["shopping"] is False


def test_the_token_never_crosses_a_network_in_the_clear(secrets):
    with pytest.raises(ConfigError, match="https"):
        check_secrets(make_config("http://shop.example.org/api/mcp"), secrets)


def test_a_missing_token_stops_the_gateway(secrets_dir):
    with pytest.raises(ConfigError, match="shopapp"):
        check_secrets(make_config(), Secrets(secrets_dir))
