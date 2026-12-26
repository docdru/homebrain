from dataclasses import replace

import httpx
from brain.cli import check_model
from brain.gateway_client import Gateway


async def test_check_model_asks_like_the_brain_does(gw, fake, settings, capsys):
    fake.llm_replies = ["A house spirit.", '{"title": "Elternabend", "date": "2027-01-14"}']
    assert await check_model(settings, gw) == 0
    text, structured = fake.llm_calls
    assert text["reasoning_effort"] == structured["reasoning_effort"] == "none"
    assert structured["response_format"]["type"] == "json_schema"
    assert capsys.readouterr().out.count("ok  ") == 2


async def test_check_model_fails_on_a_wrong_answer(gw, fake, settings, capsys):
    fake.llm_replies = ["A house spirit.", '{"title": "Elternabend", "date": "2027-01-15"}']
    assert await check_model(replace(settings, reasoning=""), gw) == 1
    assert "wrong date" in capsys.readouterr().out


async def test_check_model_shows_why_the_gateway_refused(settings, capsys):
    gw = Gateway("http://gateway", transport=httpx.MockTransport(
        lambda _: httpx.Response(502, json={"detail": "llm.chat: … HTTP 401"})))
    assert await check_model(settings, gw) == 1
    assert "HTTP 401" in capsys.readouterr().out
    await gw.close()
