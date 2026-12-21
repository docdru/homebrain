"""A small client for the model, through the gateway's OpenAI-compatible route."""

import json
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from .gateway_client import Gateway

T = TypeVar("T", bound=BaseModel)


class LlmError(Exception):
    pass


class Llm:
    def __init__(self, gateway: Gateway, model: str) -> None:
        self.gateway = gateway
        self.model = model

    async def text(self, system: str, user: str, max_tokens: int = 800) -> str:
        data = await self.gateway.chat({
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.3,
            "max_tokens": max_tokens,
        })
        try:
            content = data["choices"][0]["message"]["content"]  # type: ignore[index]
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmError("unexpected model response") from exc
        text = strip_thinking(str(content or "")).strip()
        if not text:
            raise LlmError("empty model response")
        return text

    async def structured(self, system: str, user: str, schema: type[T],
                         max_tokens: int = 600) -> T:
        """Ask for JSON matching `schema`; one retry on invalid output."""
        last: Exception | None = None
        for _ in range(2):
            data = await self.gateway.chat({
                "model": self.model,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
                "temperature": 0,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": schema.__name__, "schema": schema.model_json_schema()}},
            })
            try:
                content = strip_thinking(data["choices"][0]["message"]["content"])  # type: ignore[index]
                return schema.model_validate(json.loads(_json_part(content)))
            except (KeyError, IndexError, TypeError, ValueError, ValidationError) as exc:
                last = exc
        raise LlmError(f"invalid structured output: {last}")


def strip_thinking(text: str) -> str:
    """Drop a <think>…</think> block some local models emit."""
    if "</think>" in text:
        return text.split("</think>", 1)[1]
    return text


def _json_part(text: str) -> str:
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if start != -1 and end > start else text
