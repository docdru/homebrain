import httpx
import pytest
from brain.gateway_client import Gateway
from brain.llm import Llm, LlmError
from brain.runner import failure_reply
from brain.understand import Which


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


@pytest.mark.parametrize("wait,refusals,calls", [("0", 1, 2), ("0", 9, 3), ("60", 9, 1)])
async def test_waits_shortly_when_refused_for_too_many_calls(monkeypatch, wait, refusals, calls):
    slept, seen = [], []

    async def sleep(seconds):
        slept.append(seconds)

    def handler(request):
        seen.append(request)
        if len(seen) <= refusals:
            return httpx.Response(429, headers={"Retry-After": wait},
                                  json={"detail": "llm.chat: the model server answered HTTP 429"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr("brain.llm.asyncio.sleep", sleep)
    gw = Gateway("http://gateway", transport=httpx.MockTransport(handler))
    if refusals == 1:
        assert await Llm(gw, "m").text("sys", "hi") == "ok"
    else:
        with pytest.raises(httpx.HTTPStatusError) as caught:
            await Llm(gw, "m").text("sys", "hi")
        assert "try again in a minute" in failure_reply(caught.value)
    assert len(seen) == calls and slept == [2, 5][:calls - 1]
    await gw.close()


async def test_the_retry_after_invalid_json_is_worded_differently(gw, fake):
    fake.llm_replies = ['{"numbers": [7, 7, ', '{"numbers": [7]}']
    assert (await Llm(gw, "m").structured("sys", "hi", Which)).numbers == [7]
    first, second = (c["messages"][1]["content"] for c in fake.llm_calls)
    assert first == "hi" and second.startswith("hi") and "not valid" in second
    assert '"numbers"' in second
    assert ["response_format" in c for c in fake.llm_calls] == [True, False]
    fake.llm_replies = ['{"numbers": [7, 7, '] * 2
    with pytest.raises(LlmError) as caught:
        await Llm(gw, "m").structured("sys", "hi", Which)
    assert caught.value.raw == '{"numbers": [7, 7, ' and "7, 7" not in str(caught.value)


async def test_a_used_up_day_is_named():
    gw = Gateway("http://gateway", transport=httpx.MockTransport(
        lambda _: httpx.Response(429, headers={"Retry-After": "40000"})))
    with pytest.raises(httpx.HTTPStatusError) as caught:
        await Llm(gw, "m").text("sys", "hi")
    assert "for today" in failure_reply(caught.value)
    await gw.close()
