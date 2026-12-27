"""The family's shopping app (ShopApp), through its MCP server. Read only.

The app's token could also change the list, so what keeps this read-only is here: the client can
call the two reading tools and nothing else. Which tool runs is decided by the gateway's routes,
never by the model.
"""

import json
from typing import Any, Literal

import httpx
from homebrain_contracts import KnownItems, ShoppingList
from pydantic import ValidationError

from ..config import Secrets, ShoppingConfig
from ..http import client

ReadingTool = Literal["get_shopping_list", "search_items"]
READING_TOOLS = frozenset({"get_shopping_list", "search_items"})

# https://modelcontextprotocol.io/specification/2026-07-28: every request stands alone.
PROTOCOL = "2026-07-28"
_META = {
    "io.modelcontextprotocol/protocolVersion": PROTOCOL,
    "io.modelcontextprotocol/clientInfo": {"name": "homebrain", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}
_HINTS = {
    401: "wrong token",
    403: "nginx or the app does not let this address in",
    404: "wrong address, or MCP is switched off in the app",
}


class ShoppingError(Exception):
    """The message is for the gateway's log and never holds anything from the list."""


class ShoppingLoginError(ShoppingError):
    pass


class ShoppingConnector:
    def __init__(self, config: ShoppingConfig, secrets: Secrets,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = config.url
        self.token = secrets.api_key(config.credential)
        self.transport = transport

    async def shopping_list(self) -> ShoppingList:
        return self._read(ShoppingList, await self._call("get_shopping_list", {}))

    async def items(self, query: str | None = None) -> KnownItems:
        """The items the family knows, with the stock at home. Without a query, all of them."""
        return self._read(KnownItems,
                          await self._call("search_items", {"query": query} if query else {}))

    @staticmethod
    def _read[T: (ShoppingList, KnownItems)](model: type[T], data: object) -> T:
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            # Not the error itself: it quotes what the family wrote.
            raise ShoppingError(f"unexpected answer: {exc.error_count()} fields do not fit "
                                f"{model.__name__}") from None

    async def _call(self, tool: ReadingTool, arguments: dict[str, str]) -> object:
        if tool not in READING_TOOLS:
            raise ShoppingError("only the reading tools may be called")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL,
            "Mcp-Method": "tools/call",
            "Mcp-Name": tool,
        }
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool, "arguments": arguments, "_meta": _META}}
        async with client(timeout=15, transport=self.transport) as http:
            resp = await http.post(self.url, json=body, headers=headers)
        if resp.status_code != 200:
            hint = _HINTS.get(resp.status_code)
            kind = ShoppingLoginError if resp.status_code == 401 else ShoppingError
            raise kind(f"HTTP {resp.status_code}" + (f" ({hint})" if hint else ""))
        try:
            answer: Any = resp.json()
        except json.JSONDecodeError:
            raise ShoppingError("the answer is not JSON; is the address the app's "
                                "/api/mcp?") from None
        result = answer.get("result") if isinstance(answer, dict) else None
        if not isinstance(result, dict) or result.get("isError"):
            raise ShoppingError(f"the app could not run {tool}")
        return result.get("structuredContent")
