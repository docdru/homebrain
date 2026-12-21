from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from brain.pagelookup import candidates
from homebrain_contracts import InboundMessage

from brain import chat, pagelookup

FAMILY = {"garden/todos.md": "# Todos\n- [ ] Fix the gate\n",
          "garden/ideas.md": "# Ideas\nSolar panels on the garage.\n"}


def dm(text: str) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=False,
                          sender_id="s-dan")


@pytest.mark.parametrize("question,cand", [
    ("What is written on family-wiki/garden/ideas?", "family-wiki/garden/ideas"),
    ("Can you acces https://gitquire.example.org/w/forgejo/me/Family-Wiki/#/garden/todos?",
     "garden/todos"),
    ("look at Garden/Ideas.md please", "garden/ideas"),
])
def test_candidates(question, cand):
    assert candidates(question) == [cand]


async def test_named_page_is_read_from_the_shared_wiki(fake, gw):
    fake.shared_pages["family"] = FAMILY
    found = await pagelookup.find(gw, "What is written on family-wiki/garden/ideas?")
    assert found == [("family:garden/ideas", FAMILY["garden/ideas.md"])]
    assert await pagelookup.find(gw, "what about garden/nothing?") == []


async def test_question_gets_the_page_and_follow_ups_keep_context(fake, gw, llm, settings,
                                                                  store):
    fake.shared_pages["family"] = FAMILY
    fake.llm_replies = ["Solar panels.", "Checked: solar panels on the garage."]
    await chat.handle(dm("What is written on family-wiki/garden/ideas?"), gw, llm, settings,
                      store)
    assert "Solar panels on the garage." in fake.llm_calls[-1]["messages"][1]["content"]
    await chat.handle(dm("Please check"), gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    assert "Page family:garden/ideas" in prompt
    assert "- Alex: What is written on family-wiki/garden/ideas?" in prompt
    assert "- you: Solar panels." in prompt


def test_history_expires(store):
    now = datetime(2026, 12, 21, 21, 0, tzinfo=ZoneInfo("Europe/Berlin"))
    chat.remember(store, dm("hi"), "hello", now)
    assert len(chat.recent(store, dm("x"), now)) == 2
    later = now.replace(hour=22)
    assert chat.recent(store, dm("x"), later) == []
    group = InboundMessage(id=2, sender="Alex", text="x", timestamp=0, in_group=True)
    assert chat.recent(store, group, now) == []
