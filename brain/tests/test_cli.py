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


async def test_check_model_tries_pictures(gw, fake, settings, capsys):
    note = '{"title": "Elternabend", "date": "2027-01-14"}'
    seeing = replace(settings, image_model="eyes")
    fake.llm_replies = ["A spirit.", note, "Zahnarzt | 23. Juni | 2028"]
    assert await check_model(seeing, gw) == 0
    assert fake.llm_calls[2]["model"] == "eyes"
    assert len(fake.llm_calls[2]["messages"][1]["content"]) == 2
    assert "2028" not in str(fake.llm_calls[2]["messages"][0])
    fake.llm_replies = ["A spirit.", note, "Zahnarzt 1. Mai 2024"]  # made up, because it can't see
    assert await check_model(seeing, gw) == 1
    assert "Can this model see pictures?" in capsys.readouterr().out
    fake.llm_replies = ["A spirit.", note]
    assert await check_model(settings, gw) == 0
    assert "skip  pictures" in capsys.readouterr().out


async def test_check_model_shows_why_the_gateway_refused(settings, capsys):
    gw = Gateway("http://gateway", transport=httpx.MockTransport(
        lambda _: httpx.Response(502, json={"detail": "llm.chat: … HTTP 401"})))
    assert await check_model(settings, gw) == 1
    assert "HTTP 401" in capsys.readouterr().out
    await gw.close()


async def test_requests_show_the_token(tmp_path, monkeypatch):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("Authorization"))
        return httpx.Response(200, json={"messages": []})

    token = tmp_path / "token"
    monkeypatch.setenv("HOMEBRAIN_TOKEN", str(token))
    gw = Gateway("http://gateway", transport=httpx.MockTransport(answer))
    await gw.inbox(0)
    token.write_text("one\n")
    await gw.inbox(0)
    token.write_text("two")
    await gw.inbox(0)
    await gw.close()
    assert seen == [None, "Bearer one", "Bearer two"]
