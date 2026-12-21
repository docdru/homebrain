import httpx
import pytest
from brain.gateway_client import Gateway
from brain.llm import Llm, LlmError


async def test_thinking_is_off_by_default(llm, fake):
    assert await llm.text("sys", "hi") == "ok"
    assert fake.llm_calls[-1]["reasoning_effort"] == "none"


async def test_reasoning_can_be_left_to_the_model(gw, fake):
    await Llm(gw, "m", reasoning="").text("sys", "hi")
    assert "reasoning_effort" not in fake.llm_calls[-1]


async def test_budget_spent_on_thinking_is_named():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {
            "content": "", "reasoning": "Let me think…"}}]})
    gw = Gateway("http://gateway", transport=httpx.MockTransport(handler))
    with pytest.raises(LlmError, match="thinking"):
        await Llm(gw, "m").text("sys", "hi")
    await gw.close()
