"""The understanding step, with a scripted model. How well a real one understands is for
"brain check-understanding"."""

import asyncio
import json
from dataclasses import replace
from typing import get_args

import httpx
import pytest
from brain.cli import check_understanding
from brain.gateway_client import Gateway
from brain.llm import Llm, LlmError
from brain.understand import (
    HARMLESS,
    SYSTEM,
    Do,
    Situation,
    entry_change,
    from_message,
    list_reply,
    may,
    said,
    understand,
    which,
)
from brain.understanding_check import NOW, _harmful, _wanted, built_in, parse

from brain import understand as module
from brain import understanding_check as check

GROUP = Situation(name="Brain", sender="Alex", members=("Alex", "Sam"), addressed=True)
CASES = built_in()


@pytest.fixture(autouse=True)
def only_the_scripted_replies(fake):
    fake.understood = None


def reply(**fields) -> str:
    return json.dumps(fields)


async def test_the_model_gets_the_message_and_facts_from_code(fake, llm):
    fake.llm_replies = [reply(for_me=True, about=[], actions=[
        {"do": "todo", "words": "milk money"}])]
    where = Situation(name="Brain", sender="Alex", members=("Alex", "Sam"), addressed=True,
                      list_entries=5, shared=(("pdf", 3),), earlier=("hi",))
    got = await understand("put milk money on the list", where, llm)
    assert [(a.do, a.words) for a in got.actions] == [("todo", "milk money")]
    [call] = fake.llm_calls
    user = call["messages"][1]["content"]
    assert "a list of 5 todos" in user and "pdf, 3 minutes ago" in user
    assert user.endswith("<message>\nput milk money on the list\n</message>")
    assert call["temperature"] == 0 and call["response_format"]["type"] == "json_schema"


async def test_code_knows_who_is_spoken_to(fake, llm):
    not_mine = reply(for_me=False, actions=[{"do": "todo", "words": "milk"}], about=[])
    fake.llm_replies = [not_mine, not_mine]
    assert (await understand("milk", GROUP, llm)).actions
    unclear = Situation(name="Brain", sender="Alex")
    assert not (await understand("milk", unclear, llm)).actions


async def test_a_long_message_is_cut_in_the_middle(fake, llm):
    fake.llm_replies = [reply(for_me=True, actions=[], about=[])]
    await understand("start " + "x" * 5000 + " end", GROUP, llm)
    system, user = (m["content"] for m in fake.llm_calls[0]["messages"])
    assert len(user) < 2300 and "start" in user and "end" in user and "first ten" in system


async def test_no_answer_is_an_error_not_a_guess(fake, llm, monkeypatch):
    fake.llm_replies = [reply(for_me=True, actions=[{"do": "sell_house", "words": ""}])] * 2
    with pytest.raises(LlmError):
        await understand("hm", GROUP, llm)
    monkeypatch.setattr(module, "SECONDS", 0.01)

    async def slow(*_, **__):
        await asyncio.sleep(1)

    monkeypatch.setattr(llm, "structured", slow)
    with pytest.raises(LlmError, match="no answer"):
        await understand("hm", GROUP, llm)


@pytest.mark.parametrize("words,ok", [("Milk  money", True), ("milk\nmoney", True),
                                      ("money for milk", False), ("", False)])
def test_said(words, ok):
    assert said(words, "Put milk money on it") is ok


async def test_what_is_not_there_can_not_be_meant(fake, llm):
    both = reply(for_me=True, actions=[{"do": "read_document", "words": "a"},
                                       {"do": "reply_to_list", "words": "b"}])
    fake.llm_replies = [both, both]
    assert [a.do for a in (await understand("hm", GROUP, llm)).actions] == ["answer"]
    there = replace(GROUP, shared=(("pdf", 0),), dates_offered=3)
    assert len((await understand("hm", there, llm)).actions) == 2


def test_nothing_is_saved_unasked_if_it_is_not_clear_who_is_meant():
    unclear = Situation(name="Brain", sender="Alex")
    for do in get_args(Do):
        assert (may(do, unclear) == "do") is (do in HARMLESS), do
    assert may("todo", unclear) == "ask" and may("remove_set", unclear) == "ignore"
    assert may("todo", GROUP) == "do" and may("remove_set", GROUP) == "ask" == may("fact", GROUP)


async def test_one_number_does_not_need_a_list(fake, llm):
    fake.llm_replies = ['{"op": "change", "numbers": 1, "time": "09:00"}']
    assert (await entry_change("dentist at 9", ["dentist"], llm, NOW)).numbers == [1]


def test_a_reminder_may_be_in_another_order():
    message = "Remind me at 6 to take the bread out"
    assert from_message("take the bread out at 6", message)
    assert not from_message("take the cake out at 6", message) and not from_message("", message)
    assert not from_message("at 6 6", message)


async def test_an_endless_list_of_numbers_is_unclear(fake, llm):
    fake.llm_replies = [reply(op="remove", numbers=list(range(1, 51)))]
    assert (await entry_change("away", ["A", "B"], llm, NOW)).op == "unclear"


async def test_second_calls_only_return_what_is_there(fake, llm):
    fake.llm_replies = [reply(decision="save", numbers=[3]), reply(op="remove", numbers=[]),
                        reply(op="change", numbers=[1], kind="important"), reply(numbers=[1, 9])]
    assert (await list_reply("the third", ["A", "B <x>"], llm)).decision == "unclear"
    assert "2. B x\n" in fake.llm_calls[0]["messages"][1]["content"]
    assert (await entry_change("away", ["A"], llm, NOW)).op == "unclear"
    assert (await entry_change("A matters", ["A"], llm, NOW)).op == "move"
    assert await which("both", ["A", "B"], llm) == []


def test_the_prompt_explains_every_action():
    assert all(do in SYSTEM for do in get_args(Do)) and HARMLESS < set(get_args(Do))


def test_the_messages_are_sound():
    known = {*get_args(Do), "-"}
    tested = set()
    for c in (c for c in CASES if c.kind == "understand"):
        for do, words, about in (w for e in c.expected for w in _wanted(e)):
            assert do in known, c
            assert not words or said(words, c.text), c
            assert not about or about in {"shopping", "birthdays", "new_features"}, c
            tested.add(do)
    assert tested == known
    assert {c.kind for c in CASES} == {"understand", "replies", "changes", "reminders", "which",
                                       "rework"}
    quiet = [c for c in CASES if c.kind == "understand"
             and not _harmful(do for e in c.expected for do, _, _ in _wanted(e))]
    assert len(quiet) >= 100 and len(CASES) >= 250
    assert len({(c.text, c.where, c.kind) for c in CASES}) == len(CASES)


OWN = """@ group
todo[milk] | add milk
answer | is there milk?
@ group unclear
- | bring milk
= replies
: 1. A
: 2. B
save 2 important | B matters
"""


FAST = 1_000_000


def limited(refusals: int, answer: str, **headers: str) -> tuple[Gateway, list[int]]:
    """A gateway whose model server refuses the first calls."""
    calls: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        calls.append(429 if len(calls) < refusals else 200)
        if calls[-1] == 429:
            return httpx.Response(429, headers=headers, json={"detail": "llm.chat: HTTP 429"})
        return httpx.Response(200, headers={"X-RateLimit-Limit": "60"}, json={
            "choices": [{"message": {"content": answer}}]})

    return Gateway("http://gateway", transport=httpx.MockTransport(handler)), calls


CHATTER = "@ group unclear\n- | bring milk"
QUIET = reply(for_me=False, actions=[])


async def test_refused_calls_are_asked_again_and_not_counted(settings, capsys, monkeypatch):
    monkeypatch.setattr(check, "PAUSES", (0, 0))
    gw, calls = limited(2, QUIET)
    assert await check_understanding(settings, gw, CHATTER, only_own=True, times=1,
                                     per_minute=FAST) == 0
    out = capsys.readouterr().out
    assert calls == [429, 429, 200]
    assert "2 calls were refused" in out and "one retry: 100.0 % (1 of 1)" in out
    await gw.close()


async def test_a_test_without_answers_proves_nothing(settings, capsys, monkeypatch):
    monkeypatch.setattr(check, "PAUSES", (0, 0))
    gw, calls = limited(99, QUIET)
    assert await check_understanding(settings, gw, CHATTER, only_own=True, times=1,
                                     per_minute=FAST) == 1
    out = capsys.readouterr().out
    assert len(calls) == 3 and "Stopped after 0 of 1 calls" in out
    assert "ok  " not in out and out.endswith("\nnot passed\n")
    await gw.close()
    gw, calls = limited(99, QUIET, **{"Retry-After": "3600"})  # no use waiting that long here
    assert await check_understanding(settings, gw, CHATTER, only_own=True, times=1,
                                     per_minute=FAST) == 1
    assert len(calls) == 1 and "a pause of 60 minutes" in capsys.readouterr().out
    await gw.close()


async def test_the_pace_leaves_half_of_the_limit_and_slows_down(settings):
    gw, _ = limited(0, QUIET)
    pace = check.Pace(Llm(gw, "m", waits=()))
    assert pace.per_minute == check.PER_MINUTE
    gw.llm_limit = 20
    assert pace.per_minute == 10 and pace.minutes(100) == 10
    pace.slower = 2
    assert pace.per_minute == 5
    await gw.close()


async def test_ctrl_c_shows_the_result_so_far(settings):
    gw, _ = limited(0, QUIET)
    asked = asyncio.Event()  # it says how long it takes after the first answer
    running = asyncio.create_task(check.run(parse(CHATTER), Llm(gw, "m", waits=()), 3, 1,
                                            lambda _: asked.set()))
    await asked.wait()
    running.cancel()
    ran = await running
    assert len(ran.results) == 1 and ran.total == 3
    text, passed = check.report(ran)
    assert "Stopped after 1 of 3 calls: you stopped it" in text and not passed
    await gw.close()


async def test_check_understanding(fake, gw, settings, capsys):
    right = [reply(for_me=True, actions=[{"do": "todo", "words": "milk"}]),
             reply(for_me=True, actions=[{"do": "answer", "words": "is there milk?"}]),
             reply(for_me=False, actions=[]),
             reply(decision="save", numbers=[2], kind="important")]
    fake.llm_replies = list(right)
    assert await check_understanding(settings, gw, OWN, only_own=True, times=1,
                                     per_minute=FAST) == 0
    out = capsys.readouterr().out
    assert out.count("ok  ") == 6 and "-     Asks" in out and "-     Takes family chatter" in out
    assert "went wrong" not in out and out.endswith("\npassed\n")
    fake.llm_replies = [right[0], right[0], *right[2:]]  # a question becomes a todo
    assert await check_understanding(settings, gw, OWN, only_own=True, times=1,
                                     per_minute=FAST) == 1
    out = capsys.readouterr().out
    assert "1x HARM is there milk? -> todo[milk], expected answer" in out
    assert "FAIL  Saves, changes" in out and "not passed" in out


async def test_messages_kept_back_are_only_counted(settings, capsys):
    gw = Gateway("http://gateway", transport=httpx.MockTransport(lambda _: httpx.Response(502)))
    assert await check_understanding(settings, gw, times=1, per_minute=FAST) == 1
    out = capsys.readouterr().out
    hidden = [c for c in CASES if c.kept_back]
    assert len(hidden) == len(CASES) // 3 and "answers to messages that are kept back" in out
    shown = {c.text for c in CASES if not c.kept_back}
    assert not [c for c in hidden if c.text not in shown and f"x {c.text} ->" in out]
    await gw.close()


def test_own_messages_are_read_strictly():
    for bad in ("no bar here", "@ somewhere\n- | hi", "@ group; cat 3\n- | hi"):
        with pytest.raises(ValueError):
            parse(bad)


def test_what_stays_as_it_was_is_no_change_of_an_entry():
    from brain.understand import Rework
    from brain.understanding_check import _rework_text
    entries = ["Wed 10 Mar 2027: Camp [A]", "⏳ Wed 10 Mar 2027: Club [B]",
               "Sat 20 Mar 2027: Fair [B]"]
    plan = Rework.model_validate({"entries": [
        {"old": [1, 2], "text": "Camp; Club", "date": "2027-03-10"}, {"old": [3], "text": "Fair"}]})
    assert _rework_text(plan, entries) == "join 1 2"
    plan = Rework.model_validate({"entries": [
        {"old": [1], "text": "Trip"}, {"old": [3], "date": "2027-03-21"}]})
    assert _rework_text(plan, entries) == "text 1 [Trip], text 3 date=2027-03-21"
