import httpx
import pytest
from brain.gateway_client import Gateway
from brain.llm import Llm, LlmError


async def test_thinking_gets_extra_tokens_by_default(gw, fake):
    assert await Llm(gw, "m").text("sys", "hi", max_tokens=800) == "ok"
    call = fake.llm_calls[-1]
    assert "reasoning_effort" not in call and call["max_tokens"] == 800 + 4096


async def test_thinking_can_be_turned_off(gw, fake):
    await Llm(gw, "m", reasoning="none").text("sys", "hi", max_tokens=800)
    call = fake.llm_calls[-1]
    assert call["reasoning_effort"] == "none" and call["max_tokens"] == 800


async def test_budget_spent_on_thinking_is_named():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {
            "content": "", "reasoning": "Let me think…"}}]})
    gw = Gateway("http://gateway", transport=httpx.MockTransport(handler))
    with pytest.raises(LlmError, match="BRAIN_THINK_TOKENS"):
        await Llm(gw, "m").text("sys", "hi")
    await gw.close()
