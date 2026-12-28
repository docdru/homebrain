"""A small client for the model, through the gateway's OpenAI-compatible route."""

import asyncio
import base64
import json
from collections.abc import Sequence
from typing import TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from .gateway_client import Gateway, llm_refused, retry_after

T = TypeVar("T", bound=BaseModel)


# Waits, in seconds, when the model server refuses a call because there were too many. Somebody is
# waiting for the answer, so a longer wait is an error, and the family is asked to try again.
WAITS = (2, 5)
MAX_WAIT = 10


class LlmError(Exception):
    """`raw` is what the model wrote. It can hold family data, so it never goes to a log."""

    def __init__(self, message: str, raw: str = "") -> None:
        super().__init__(message)
        self.raw = raw


AGAIN = ("\n\nYour last answer to this was not valid or never ended. Reply with only the JSON "
         "object, as short as possible, and end it. It must fit this JSON schema:\n")


class Llm:
    def __init__(self, gateway: Gateway, model: str, reasoning: str = "",
                 think_tokens: int = 4096, waits: Sequence[int] = WAITS) -> None:
        self.gateway = gateway
        self.model = model
        self.reasoning = reasoning
        self.waits = waits
        # Ollama counts thinking against max_tokens, so a thinking model gets extra room.
        self.think_tokens = 0 if reasoning == "none" else think_tokens

    def with_model(self, model: str) -> "Llm":
        other = Llm(self.gateway, model, self.reasoning, waits=self.waits)
        other.think_tokens = self.think_tokens
        return other

    def _request(self, max_tokens: int, **fields: object) -> dict[str, object]:
        body: dict[str, object] = {"model": self.model, **fields,
                                   "max_tokens": max_tokens + self.think_tokens}
        if self.reasoning:
            body["reasoning_effort"] = self.reasoning
        return body

    async def _chat(self, body: dict[str, object]) -> dict[str, object]:
        for wait in self.waits:
            try:
                return await self.gateway.chat(body)
            except httpx.HTTPStatusError as exc:
                if (refused := llm_refused(exc)) is None:
                    raise
                seconds = max(wait, retry_after(refused) or 0)
                if seconds > MAX_WAIT:
                    raise
                await asyncio.sleep(seconds)
        return await self.gateway.chat(body)

    async def text(self, system: str, user: str, max_tokens: int = 800,
                   images: Sequence[bytes] = (), temperature: float = 0.3) -> str:
        """`images` are JPEGs, for a model that can see."""
        asked: str | list[dict[str, object]] = user
        if images:
            asked = [{"type": "text", "text": user}, *(
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(i).decode()}}
                for i in images)]
        data = await self._chat(self._request(
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": asked}],
            temperature=temperature,
            max_tokens=max_tokens,
        ))
        try:
            message = data["choices"][0]["message"]  # type: ignore[index]
            content = message["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmError("unexpected model response") from exc
        text = strip_thinking(str(content or "")).strip()
        if not text:
            if message.get("reasoning"):
                raise LlmError("empty model response: the model used its whole token budget "
                               "for thinking (raise BRAIN_THINK_TOKENS, or set "
                               "BRAIN_REASONING=none)")
            raise LlmError("empty model response")
        return text

    async def structured(self, system: str, user: str, schema: type[T],
                         max_tokens: int = 600) -> T:
        """Ask for JSON matching `schema`; one retry on invalid output.

        A provider that holds the model to the schema can drive it into endless blanks, where the
        model wants to write something that the schema forbids. At temperature 0 it would do that
        again, so the retry only shows the schema, and the check here decides."""
        form = schema.model_json_schema()
        held: dict[str, object] = {"response_format": {"type": "json_schema", "json_schema": {
            "name": schema.__name__, "schema": form}}}
        last: Exception | None = None
        content = ""
        for again, fields in (("", held), (AGAIN + json.dumps(form), {})):
            data = await self._chat(self._request(
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user + again}],
                temperature=0,
                max_tokens=max_tokens,
                **fields,
            ))
            try:
                content = strip_thinking(data["choices"][0]["message"]["content"])  # type: ignore[index]
                return schema.model_validate(json.loads(_json_part(content)))
            except (KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
                last = exc
        raise LlmError(f"invalid structured output: {last}", raw=content)


def strip_thinking(text: str) -> str:
    """Drop a <think>…</think> block some local models emit."""
    if "</think>" in text:
        return text.split("</think>", 1)[1]
    return text


def _json_part(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text
