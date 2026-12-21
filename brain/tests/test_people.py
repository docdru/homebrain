from dataclasses import replace

import pytest
from brain.runner import Runner
from homebrain_contracts import InboundMessage

from brain import chat, people

PEOPLE = {"Alex": "alex", "Sam": "sam"}


def test_parse():
    assert people.parse("Alex=alex, Sam=@sam") == PEOPLE
    assert people.parse("") == {}
    with pytest.raises(ValueError):
        people.parse("Alex")
    with pytest.raises(ValueError):
        people.parse("Alex=alex,Al=ALEX")
    with pytest.raises(ValueError):
        people.parse("Alex=a,Alex=b")


def test_display_and_wiki_forms():
    assert people.to_display("@alex Check Bauplan, @someone else", PEOPLE) == (
        "Alex Check Bauplan, @someone else")
    assert people.to_wiki("@Alex and @SAM: tickets, ask @mallory", PEOPLE) == (
        "@alex and @sam: tickets, ask mallory")


def test_emails_and_punctuation_survive():
    assert people.to_wiki("email sam@example.com about @Alex.", PEOPLE) == (
        "email sam@example.com about @alex.")
    assert people.to_display("mail alex@example.com", PEOPLE) == "mail alex@example.com"


def test_names_with_spaces():
    crew = {"Parent A": "parent-a", "Parent": "solo"}
    assert people.to_wiki("ask @Parent A and @parent about tickets", crew) == (
        "ask @parent-a and @solo about tickets")
    assert people.to_display("@parent-a: tickets", crew) == "Parent A: tickets"


async def test_notes_map_mentions_too(fake, gw, llm, settings, store):
    from homebrain_contracts import InboundMessage
    settings = replace(settings, people=PEOPLE)
    msg = InboundMessage(id=1, sender="Sam", text="note: @Alex and @mallory", timestamp=0,
                         in_group=True)
    await chat.handle(msg, gw, llm, settings, store)
    assert "Sam: @alex and mallory" in fake.pages["Notes/Inbox.md"]


async def test_todo_mentions_become_logins_and_replies_use_names(fake, gw, settings, store):
    settings = replace(settings, people=PEOPLE)
    fake.pages["Todos/Family.md"] = "- [ ] @alex Check Bauplan\n"
    fake.inbox = [{"id": 1, "sender": "Sam", "text": "todo: @Alex call the gardener",
                   "timestamp": 0, "in_group": True},
                  {"id": 2, "sender": "Sam", "text": "todos", "timestamp": 0,
                   "in_group": True}]
    await Runner(settings, gw, store).tick_chat()
    assert "- [ ] @alex call the gardener" in fake.pages["Todos/Family.md"]
    assert "Alex Check Bauplan" in fake.sent[-1] and "@alex" not in fake.sent[-1]


async def test_question_knows_who_is_who(fake, gw, llm, settings, store):
    settings = replace(settings, people=PEOPLE)
    msg = InboundMessage(id=1, sender="Alex", text="Brain, what are my todos?", timestamp=0,
                         in_group=True)
    await chat.handle(msg, gw, llm, settings, store)
    assert "Alex = @alex" in fake.llm_calls[-1]["messages"][1]["content"]


def test_assignees():
    assert people.assignees("@alex and @Sam fix the gate, ask @mallory", PEOPLE) == [
        "Alex", "Sam", "mallory"]
    assert people.assignees("mail sam@example.com", PEOPLE) == []
    assert people.is_for("@ALEX renew the passports", "alex", PEOPLE)
    assert not people.is_for("@sam call Oma", "Alex", PEOPLE)


async def test_my_todos_are_filtered_by_code(fake, gw, settings, store, llm):
    settings = replace(settings, people=PEOPLE)
    fake.pages["Todos/Family.md"] = "- [ ] @alex Check Bauplan\n- [ ] @sam call Oma\n"
    fake.shared_pages["family"] = {"garden/todos.md": "- [ ] Fix the gate @alex\n- [ ] Paint\n"}
    msg = InboundMessage(id=1, sender="Alex", text="my todos", timestamp=0, in_group=True)
    reply = await chat.handle(msg, gw, llm, settings, store)
    assert reply.startswith("Your open todos:")
    assert "Check Bauplan" in reply and "Fix the gate" in reply
    assert "Oma" not in reply and "Paint" not in reply


async def test_question_gets_the_askers_items_worked_out(fake, gw, llm, settings, store):
    settings = replace(settings, people=PEOPLE)
    fake.shared_pages["family"] = {"garden/todos.md": "- [ ] Fix the gate @alex\n"
                                                      "- [ ] Paint @sam\n"}
    msg = InboundMessage(id=1, sender="Alex", text="Brain, what todos do I have?",
                         timestamp=0, in_group=True)
    await chat.handle(msg, gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    mine = prompt.split("Open items assigned to Alex, the person asking")[1].split("\n\n")[0]
    assert "Fix the gate Alex" in mine and "Paint" not in mine
    assert "[assigned to: Alex (that is you, the person asking)]" in prompt
    assert "[assigned to: Sam]" in prompt and "@alex" not in prompt.split("Family members")[0]


def test_assignees_dedup_ignores_case():
    assert people.assignees("@Mallory and @mallory, @ALEX @alex", PEOPLE) == ["Mallory", "Alex"]


async def test_long_own_list_says_it_is_cut(fake, gw, llm, settings, store):
    settings = replace(settings, people=PEOPLE)
    fake.pages["Todos/Family.md"] = "".join(f"- [ ] @alex item {n}\n" for n in range(35))
    msg = InboundMessage(id=1, sender="Alex", text="Brain, what is on my list?", timestamp=0,
                         in_group=True)
    await chat.handle(msg, gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    assert "(35 in all" in prompt and "… and 5 more" in prompt
