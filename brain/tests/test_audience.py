import json
from datetime import datetime, timedelta

import pytest
from brain.runner import Runner
from homebrain_contracts import InboundMessage

from brain import audience, chat

NAMES = ["Alex Example", "Sam"]


@pytest.mark.parametrize("text,rest", [
    ("Hausgeist, what's on?", "what's on?"),
    ("Hasugeist, what's on?", "what's on?"),
    ("hausgeit what's on?", "what's on?"),
    ("Hausgeisst: todos", "todos"),
    ("Hi Hausgeist, what's on?", "what's on?"),
    ("What's on, Hausgeist?", "What's on?"),
    ("ausgeist, what's on?", "what's on?"),
    ("Mausgeist, what's on?", "what's on?"),
    ("Hausgeits, what's on?", "what's on?"),
    ("Hausgeistt what's on?", "what's on?"),
    ("Huasgeits, what's on?", None),
    ("Hausgast kommt morgen", None),
    ("Our Hausgeist is slow", None),
    ("what's on?", None),
])
def test_the_brains_name_with_a_typo(text, rest):
    assert audience.after_name(text, "Hausgeist") == rest


@pytest.mark.parametrize("text", ["Brian, are you there?", "Train, then bus"])
def test_no_typos_in_short_names(text):
    assert audience.after_name(text, "Brain") is None


@pytest.mark.parametrize("text,who", [
    ("Sam, can you get bread?", "Sam"),
    ("Hi Sam! Dinner is ready", "Sam"),
    ("Danke Sam", "Sam"),
    ("Sam kannst du Brot holen", "Sam"),
    ("Sam please call Oma", "Sam"),
    ("Can you get bread, Alex?", "Alex Example"),
    ("dinner is ready @sam", "Sam"),
    ("frag mal @sam-login", "Sam"),
    ("When does Sam have swimming?", None),
    ("Sam has swimming at five, right?", None),
    ("Is that Sam's bag?", None),
    ("Sam's bag is where?", None),
    ("Sam told you the time already?", None),
    ("Alex could you call Oma", "Alex Example"),
    ("When do we meet Alex and Sam?", None),
    ("mail sam@example.org", None),
    ("Samstag, was machen wir?", None),
])
def test_messages_written_to_a_family_member(text, who):
    assert audience.named_member(text, NAMES, {"Sam": "sam-login"}) == who


@pytest.mark.parametrize("text,small", [
    ("ok", True), ("Vielen Dank!", True), ("👍", True), ("thanks 😀", True),
    ("ok?", False), ("no milk left", False), ("17:00", False),
])
def test_small_talk(text, small):
    assert audience.is_small_talk(text) is small


def group(text: str, sender: str = "Alex", ago: int = 0, **extra) -> InboundMessage:
    at = datetime.now() - timedelta(minutes=ago)
    return InboundMessage(id=7, sender=sender, text=text, timestamp=int(at.timestamp() * 1000),
                          in_group=True, **extra)


@pytest.fixture
def ask(fake, gw, llm, settings, store):
    async def _ask(text: str, *args, **extra) -> str | None:
        return await chat.handle(group(text, *args, **extra), gw, llm, settings, store)
    return _ask


async def test_the_switch(fake, ask, gw, llm, settings, store):
    assert await ask("what's on tomorrow?") is None and fake.llm_calls == []
    private = InboundMessage(id=1, sender="Alex", text="answer all", timestamp=0, in_group=False)
    assert "family group" in await chat.handle(private, gw, llm, settings, store)
    assert not audience.answers_all(store)
    assert "without my name" in await ask("Answer all")
    assert "Now: I answer all" in await ask("help")
    fake.llm_replies = ["Swimming."]
    assert await ask("what's on tomorrow?") == "Swimming."
    assert audience.SKIP in fake.llm_calls[-1]["messages"][0]["content"]
    assert "only when" in await ask("antworte nur mit Namen")
    assert await ask("what's on tomorrow?") is None and len(fake.llm_calls) == 1


@pytest.mark.parametrize("text,extra", [
    ("Sam, can you get bread?", {}),
    ("can you get bread?", {"to_members": ["Sam"]}),
    ("thanks!", {}),
    ("long day today", {"ago": 60}),
    ("what's on tomorrow?", {"ago": 600}),
])
async def test_not_for_the_brain_never_reaches_the_model(fake, ask, store, text, extra):
    audience.set_answers_all(store, True)
    assert await ask(text, **extra) is None
    assert fake.llm_calls == [] and fake.ever_seen == []


async def test_an_answer_to_a_family_member_is_left_alone(fake, ask, store):
    audience.set_answers_all(store, True)
    assert await ask("Sam, can you get bread?") is None
    assert await ask("I'll bring some at five", "Sam") is None
    assert fake.llm_calls == []
    # A question from Sam is not an answer; the model sees what was said before.
    fake.llm_replies = ["Swimming."]
    assert await ask("when is swimming?", "Sam") == "Swimming."
    assert "- Alex to Sam: Sam, can you get bread?" in fake.llm_calls[0]["messages"][1]["content"]


async def test_an_earlier_question_still_counts_after_another_one(fake, ask, store):
    audience.set_answers_all(store, True)
    await ask("Sam, can you get bread?", "Alex")
    await ask("Alex, did you call Oma?", "Kim")
    assert await ask("I'll bring some at five", "Sam") is None
    assert fake.llm_calls == []


async def test_the_model_can_decide_it_is_not_for_the_brain(fake, ask, store):
    audience.set_answers_all(store, True)
    fake.llm_replies = ["SKIP", "SKIP."]
    assert await ask("who left the door open?") is None
    assert fake.ever_seen == [7] and fake.seen == []  # the reaction is taken back
    assert await ask("the door was open") is None
    assert fake.ever_seen == [7]
    assert store.get("history:group") is None


async def test_mention_and_reply_count_as_addressed_with_the_switch_off(fake, ask):
    fake.llm_replies = ["Swimming.", "At the pool."]
    assert await ask("what's on tomorrow?", to_brain="mention") == "Swimming."
    assert await ask("where?", to_brain="reply") == "At the pool."
    assert await ask("thanks!", to_brain="reply") is None
    assert await ask("Sam, did you see this?", to_brain="reply") is None
    assert fake.ever_seen == [7, 7] and len(fake.llm_calls) == 2


async def test_only_a_recent_unaddressed_yes_saves_dates(fake, ask, store):
    fake.shared_dates[(7, 0)] = {"name": "Waste", "dates": [
        {"title": "Paper", "start": f"{datetime.now().year + 1}-06-01"}]}
    audience.set_answers_all(store, True)
    await ask("", files=[{"name": "waste.ics", "calendar": True}])
    [key] = store.keys("dates")
    fresh = store.get(key)
    old = json.loads(fresh)
    old[0]["t"] -= 3600
    store.set(key, json.dumps(old))
    assert await ask("ok") is None
    store.set(key, fresh)
    assert "Saved 1 date" in await ask("ok")
    assert fake.llm_calls == []


async def test_a_photo_in_the_group_gets_no_answer(fake, ask, store):
    audience.set_answers_all(store, True)
    assert await ask("look at this", files=[{"name": "a.jpg"}]) is None
    assert fake.llm_calls == []


async def test_failures_are_reported_when_the_brain_said_it_is_on_it(fake, gw, settings, store):
    audience.set_answers_all(store, True)
    fake.llm_fails = True
    fake.inbox = [group(t).model_dump() | {"id": i} for i, t in enumerate(
        ["what's on tomorrow?", "the door was open", "Brain, what's on?"], start=10)]
    await Runner(settings, gw, store).tick_chat()
    assert fake.ever_seen == [10, 12]
    assert len(fake.sent) == 2 and all(s.startswith("Sorry") for s in fake.sent)
    assert fake.answered == [10, 12]
