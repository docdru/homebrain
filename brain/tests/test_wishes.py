"""Requests in free wording, with a scripted model: what is done at once, after a yes, or not."""

import json
from datetime import datetime, timedelta

import httpx
import pytest
from homebrain_contracts import InboundMessage
from test_dates import TZ, day, msg, say  # noqa: F401 - say is a fixture

from brain import audience, changes, chat, wishes

INBOX, TODOS, REMINDERS = "Notes/Inbox.md", "Todos/Family.md", "Notes/Reminders.md"
CONVENTIONS = "Notes/Conventions.md"


def wants(*actions: tuple[str, str], about=()) -> str:
    return json.dumps({"for_me": True, "about": list(about),
                       "actions": [{"do": d, "words": w} for d, w in actions]})


def group(text: str, sender: str = "Alex") -> InboundMessage:
    return msg(text, group=True, sender=sender)


async def test_a_note_and_a_todo_are_saved_at_once_and_undone_together(fake, say):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("note", "the ladder is at Sam's"), ("todo", "buy  Milk and eggs"))]
    reply = await say(group("Brain, write down the ladder is at Sam's and put buy milk\nand eggs "
                            "on the list"))
    assert "Note: “the ladder is at Sam's”" in reply and "Todo: “buy milk\nand eggs”" in reply
    assert reply.count("undo") == 1 and fake.llm_calls == []
    assert fake.pages[INBOX].rstrip().endswith("· Alex: the ladder is at Sam's")
    assert fake.pages[TODOS].endswith("- [ ] buy milk and eggs\n")  # as they wrote it
    assert "Undone" in await say(group("Brain, undo"))
    assert fake.pages[TODOS] == before[TODOS] and not fake.pages[INBOX].strip()
    assert "nothing to undo" in await say(group("Brain, undo"))


async def test_words_that_are_not_in_the_message_need_a_yes(fake, say):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("todo", "sell the car"))]
    reply = await say("put it on the list, you know what")
    assert "I would add this todo: “sell the car”" in reply and "Shall I?" in reply
    assert fake.pages == before
    # The yes needs no model.
    calls = len(fake.understand_calls)
    assert "Saved in Todos/Family" in await say("ja, gerne!")
    assert fake.pages[TODOS].endswith("- [ ] sell the car\n")
    assert len(fake.understand_calls) == calls and fake.llm_calls == []


@pytest.mark.parametrize("words", ["", "that", "das bitte"])
async def test_it_asks_what_that_is(fake, say, words):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("note", words))]
    assert "What should I write down" in await say("write that down, das bitte")
    assert fake.pages == before


async def test_a_long_note_is_taken_from_the_message(fake, say):  # noqa: F811
    text = "The plan starts with the cellar and then " + "goes on and on " * 200 + "to the end"
    fake.understood = [wants(("note", "The plan starts with the cellar and then goes on"))]
    reply = await say(f"Please note this down:\n{text}")
    assert "to the end”" in reply and len(reply) < 600
    assert text in fake.pages[INBOX]


async def test_a_reminder(fake, say):  # noqa: F811
    tomorrow = day(1)
    fields = json.dumps({"title": "Buy a tree", "date": tomorrow, "time": "09:00"})
    fake.understood = [wants(("reminder", "buy a tree tomorrow"))]  # their order doesn't matter
    fake.llm_replies = [fields]
    reply = await say("could you tell us tomorrow to buy a tree?")
    assert "Reminder set: Buy a tree" in reply and '"undo"' in reply
    assert fake.llm_calls[0]["messages"][1]["content"] == "buy a tree tomorrow"
    # Other words than theirs: the whole message is read instead.
    fake.understood, fake.llm_replies = [wants(("reminder", "purchase"))], [fields]
    await say("could you tell us tomorrow to buy a tree?")
    assert "could you tell us" in fake.llm_calls[1]["messages"][1]["content"]
    assert fake.pages[REMINDERS].count("Buy a tree") == 2
    await say("undo")
    assert fake.pages[REMINDERS].count("Buy a tree") == 1
    fake.understood = [wants(("reminder", "tomorrow"))]
    fake.llm_replies = [json.dumps({"title": "That", "date": tomorrow})]
    assert "What should I remind you of" in await say("remind me of that tomorrow")


async def test_a_fact_always_needs_a_yes_from_the_same_person(fake, say):  # noqa: F811
    fake.understood = [wants(("fact", "Kim is allergic to nuts"))]
    reply = await say(group("Brain, remember for good that Kim is allergic to nuts"))
    assert "Shall I?" in reply and CONVENTIONS not in fake.pages
    await say(group("Brain, yes", sender="Sam"))
    assert CONVENTIONS not in fake.pages
    assert "Saved in Notes/Conventions" in await say(group("Brain, yes"))
    assert fake.pages[CONVENTIONS].startswith("# Conventions")
    assert "- Kim is allergic to nuts (Alex, " in fake.pages[CONVENTIONS]
    fake.understood = [wants(("fact", "the bin is green"))]
    await say(group("Brain, learn for good: well, the bin is green"))
    fake.pages[CONVENTIONS] += "- By hand\n"
    assert "Someone has edited" in await say(group("Brain, yes"))


async def test_a_page_that_appears_before_the_yes_is_not_lost(fake, say):  # noqa: F811
    fake.understood = [wants(("fact", "the bin is green"))]
    await say("you should know that the bin is green")
    fake.pages[CONVENTIONS] = "By hand\n"
    assert "Someone has edited" in await say("yes")
    assert fake.pages[CONVENTIONS] == "By hand\n"


async def test_cancelling_a_reminder(fake, say):  # noqa: F811
    fake.pages[REMINDERS] = (f"- [ ] Order the gift (Sam) due: {day(2)} at: 09:00\n"
                             f"- [ ] Bin day (Sam) due: {day(1)}\n")
    before = fake.pages[REMINDERS]
    ask = wants(("cancel_reminder", "about the gift"))
    fake.understood, fake.llm_replies = [ask, ask], ['{"numbers": []}', '{"numbers": [2]}']
    reply = await say("the reminder about the gift isn't needed")
    assert "not sure which" in reply and "Bin day" in reply
    reply = await say("the reminder about the gift isn't needed")
    assert "Order the gift" in reply and "Bin day" not in reply and "Shall I?" in reply
    assert fake.pages[REMINDERS] == before
    assert "Cancelled" in await say("go ahead")
    assert "- [x] Order the gift" in fake.pages[REMINDERS]
    assert "- [ ] Bin day" in fake.pages[REMINDERS]
    await say("undo")
    assert fake.pages[REMINDERS] == before


@pytest.fixture
def sets(fake):
    for name, n in (("Swimming", 3), ("School dates", 5)):
        fake.pages[f"Notes/Dates/{name}.md"] = (
            f'---\ntype: dates\nsource: "{name}"\n---\n\n# {name}\n\n- {day(n)}: {name} one\n')


async def test_merging_and_removing_sets(fake, say, sets):  # noqa: F811
    before = dict(fake.pages)
    names = sorted(p for p in before if "Dates/" in p)
    order = [names.index(f"Notes/Dates/{n}.md") + 1 for n in ("Swimming", "School dates")]
    fake.understood = [wants(("merge_sets", "swimming with School dates"))]
    fake.llm_replies = [json.dumps({"numbers": order})]
    reply = await say("can you merge swimming with School dates?")
    assert "Together that is 2 dates in School dates" in reply and fake.pages == before
    assert "Done." in await say("yes")
    await say("undo")
    assert fake.pages == before
    # One name alone is not enough.
    fake.understood = [wants(("merge_sets", "School dates"))]
    fake.llm_replies = [json.dumps({"numbers": order[1:]})]
    assert "Which set should I merge with School dates?" in await say("merge with School dates")
    fake.understood = [wants(("remove_set", "Swimming"))]
    fake.llm_replies = [json.dumps({"numbers": order[:1]})]
    assert "I would remove Swimming (1 date)" in await say("we don't need Swimming any more")
    assert fake.pages == before
    assert "Removed" in await say("ja")
    assert "Swimming one" not in fake.pages["Notes/Dates/Swimming.md"]
    await say("undo")
    assert fake.pages == before
    await say("forget dates Swimming")  # the short form asks nothing, but can be undone too
    await say("undo")
    assert fake.pages == before


async def test_switching_answering(fake, say, store):  # noqa: F811
    want = wants(("switch_answering", "answer everything"))
    fake.understood, fake.llm_replies = [want] * 3, ['{"numbers": [1]}'] * 2
    reply = await say(group("Brain, please answer everything from now on"))
    assert "Shall I?" in reply and not audience.answers_all(store)
    assert "OK, from now on" in await say(group("Brain, yes"))
    assert audience.answers_all(store)
    assert "I already" in await say(group("Brain, please answer everything from now on"))
    await say(group("Brain, undo"))
    assert not audience.answers_all(store)
    assert "in the family group" in await say("please answer everything from now on")


async def test_a_question_is_answered_from_the_whole_message(fake, say):  # noqa: F811
    fake.understood = [wants(("todo", "milk"), ("answer", "when is swimming"))]
    fake.llm_replies = ["At five."]
    text = "put milk on the list, and when is swimming? And who goes?"
    reply = await say(text)
    assert reply.index("Todo: “milk”") < reply.index("At five.")
    system, user = (m["content"] for m in fake.llm_calls[0]["messages"])
    assert user.endswith(text) and "already dealt with" in system
    assert "Todo: “milk”" in user and "Todo: “milk”" not in system


async def test_what_he_cannot_do_and_lists(fake, say):  # noqa: F811
    before = dict(fake.pages)
    for do, words in (("not_possible", "I can't do that"), ("change_entry", "single entry"),
                      ("rename_set", "can't rename"), ("make_dates_set", "Which dates?"),
                      ("show_todos", "Open todos:\n• Buy stamps")):
        fake.understood = [wants((do, ""))]
        assert words in await say("hm, please")
    assert fake.pages == before and fake.llm_calls == []


async def test_one_question_at_a_time_and_three_things_at_most(fake, say):  # noqa: F811
    fake.understood = [wants(("fact", "Kim likes tea"), ("fact", "Sam likes cake"),
                             ("todo", "milk"), ("todo", "bread"))]
    reply = await say("know that Kim likes tea, know that Sam likes cake, list: milk, bread")
    assert "“bread”, “Sam likes cake”" in reply
    assert reply.index("“milk”") < reply.index("“Kim likes tea”") < reply.index("Shall I?")
    await say("yes")
    assert "Kim likes tea" in fake.pages[CONVENTIONS] and "cake" not in fake.pages[CONVENTIONS]


async def test_an_open_question_is_asked_again(fake, say):  # noqa: F811
    fake.understood = [wants(("fact", "Kim likes tea")), wants()]
    await say("know that Kim likes tea")
    assert 'answer "yes" or "no"' in await say("hm, let me think about it")
    assert "Waiting: you asked Alex" in fake.understand_calls[1]["messages"][1]["content"]
    assert "changed nothing" in await say("lieber nicht")


async def test_when_something_fails(fake, say, caplog, monkeypatch):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = ["secret words"] * 2
    assert await say("put milk on the list") == wishes.NOT_UNDERSTOOD
    assert fake.pages == before and "secret" not in caplog.text and "milk" not in caplog.text
    # The first part is done, the second is not: say both.
    fake.understood = [wants(("todo", "milk"), ("note", "the ladder"))]

    add = changes.add

    async def no_notes(page, *args):
        if page == INBOX:
            raise httpx.ConnectError("x")
        await add(page, *args)
    monkeypatch.setattr(changes, "add", no_notes)
    reply = await say("todo milk please, and note the ladder")
    assert "Todo: “milk”" in reply and "The rest did not work" in reply
    await say("undo")
    assert fake.pages == before
    fake.understood = [wants(("note", "the ladder"))]
    with pytest.raises(httpx.ConnectError):  # the runner says so
        await say("note the ladder please")
    fake.understood = [wants(("todo", "milk"), ("answer", ""))]
    fake.llm_replies = [""]
    reply = await say("put milk on the list, and when is swimming?")
    assert "Todo: “milk”" in reply and "could not answer your question" in reply


async def test_short_commands_and_small_talk_do_not_ask_what_is_meant(fake, say):  # noqa: F811
    await say("note: x")
    await say("undo")
    fake.llm_replies = ["You're welcome."]
    assert await say("thanks!") == "You're welcome."
    assert fake.understand_calls == []


async def test_overheard_messages_still_change_nothing(fake, gw, llm, settings, store):
    audience.set_answers_all(store, True)
    fake.understood, fake.llm_replies = [wants(("todo", "milk"))], ["SKIP"]
    text = group("we need to put milk on the list").model_copy(
        update={"timestamp": int(datetime.now(TZ).timestamp() * 1000)})
    before = dict(fake.pages)
    assert await chat.handle(text, gw, llm, settings, store) is None
    assert fake.pages == before and fake.understand_calls == []


async def test_the_situation_has_no_text_from_documents(fake, gw, say, settings, store):  # noqa: F811
    fake.llm_replies = ["Tea."]
    await say("what do we drink?")
    now = datetime.now(TZ) + timedelta(minutes=3)
    fake.llm_replies = ["Cake."]
    await say("and eat?")
    user = fake.understand_calls[-1]["messages"][1]["content"]
    assert "Before that, Alex wrote to you: what do we drink?" in user
    assert "Tea." not in user  # his own answers stay out
    where = await wishes.situation(msg("x"), [], gw, settings, store, now)
    assert where.private and where.addressed and "Sam" in where.members
