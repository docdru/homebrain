"""Private chats with BRAIN_FREE_STEPS=private: the quick step first, then the free steps."""

import asyncio
import json
from dataclasses import replace
from datetime import datetime

import httpx
import pytest
from brain.chat import _conversation, recent
from brain.settings import Settings
from brain.understand import Situation, Understood
from test_assistant import DONE, FITS, NOT, edit, step
from test_dates import day, msg
from test_wishes import INBOX, TODOS, wants

from brain import assistant, changes, chat, free

SCHOOL = "Notes/Dates/School dates.md"


@pytest.fixture
def on(settings):
    return replace(settings, free_steps="private")


@pytest.fixture
def say(gw, llm, on, store):
    async def _say(m, **more) -> str | None:
        return await chat.handle(msg(m, **more) if isinstance(m, str) else m, gw, llm, on, store)
    return _say


@pytest.fixture(autouse=True)
def pages(fake):
    fake.pages[TODOS] = "# Todos\n- [ ] milk money\n- [ ] fix the gate\n"
    fake.pages[SCHOOL] = (f"---\ntype: dates\n---\n\n# School dates\n\n- {day(12)}: Ski camp\n"
                          f"- {day(20)}: Concert\n")


def prompts(fake) -> list[str]:
    return [c["messages"][-1]["content"] for c in fake.llm_calls]


def steps(fake) -> int:
    return sum("Your next step" in p for p in prompts(fake))


async def test_a_simple_request_stays_quick(fake, say):
    fake.understood = [wants(("note", "the ladder is at Sam's"))]
    assert "Noted" in await say("write down that the ladder is at Sam's")
    fake.understood = [wants(("show_todos", ""))]
    assert "milk money" in await say("show me the todos")
    fake.understood = [wants(("answer", ""))]
    fake.llm_replies = ["On Friday."]
    assert await say("when is the ski camp?") == "On Friday."
    assert steps(fake) == 0


async def test_a_change_is_done_at_once_and_can_be_undone(fake, say, store):
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "the ski camp is a day later"))]
    fake.llm_replies = [edit(SCHOOL, ("replace", 7, f"- {day(13)}: Ski camp")), DONE, FITS]
    reply = await say("the ski camp is a day later")
    assert f"- {day(12)}: Ski camp → - {day(13)}: Ski camp" in reply and '"undo"' in reply
    assert f"- {day(13)}: Ski camp" in fake.pages[SCHOOL]
    assert "whole family can read" in next(p for p in prompts(fake) if "next step" in p)
    await say("undo")
    assert fake.pages == before


async def test_the_chat_before_is_known_also_after_a_command(fake, say):
    assert "fix the gate" in await say("todos")
    fake.understood = [wants(("change_entry", "the second one is done"))]
    fake.llm_replies = [edit(TODOS, ("replace", 3, "- [x] fix the gate")), DONE, FITS]
    assert "[x] fix the gate" in await say("the second one is done")
    first = next(p for p in prompts(fake) if "next step" in p)
    assert "Alex: todos\nyou: " in first and "• fix the gate" in first


async def test_what_he_asks_first_waits_for_a_yes(fake, say):
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "drop the concert"))]
    fake.llm_replies = [edit(SCHOOL, ("delete", 8)), DONE, NOT, DONE, NOT]
    reply = await say("drop the concert")
    assert reply.startswith("I would change this:") and reply.endswith(changes.SHALL_I)
    assert "Done." not in reply and fake.pages == before
    assert "Done." in await say("yes")
    assert "Concert" not in fake.pages[SCHOOL]


async def test_a_page_is_deleted_after_a_yes_and_undo_brings_it_back(fake, say):
    before = dict(fake.pages)
    fake.understood = [wants(("remove_set", "delete everything with ski camp in it"))]
    fake.llm_replies = [step("delete", pages=[SCHOOL]), DONE, FITS]
    reply = await say("delete everything with ski camp in it")
    assert "School dates (page deleted):" in reply and reply.endswith(changes.SHALL_I)
    assert fake.pages == before
    assert "page deleted" in await say("yes")
    assert SCHOOL not in fake.pages
    assert "School dates is as it was before" in await say("undo")
    assert fake.pages == before


async def test_undo_does_not_overwrite_a_page_made_at_that_moment(fake, gw, say, monkeypatch):
    fake.understood = [wants(("remove_set", "delete the school dates"))]
    fake.llm_replies = [step("delete", pages=[SCHOOL]), DONE, FITS]
    await say("delete the school dates")
    await say("yes")
    look = gw.wiki_page

    async def then_someone_writes(path):
        found = await look(path)
        fake.pages[path] = "# Mine\n"
        return found
    monkeypatch.setattr(gw, "wiki_page", then_someone_writes)
    assert "Someone is editing" in await say("undo")
    assert fake.pages[SCHOOL] == "# Mine\n"


async def test_a_page_edited_since_is_not_deleted(fake, say):
    fake.understood = [wants(("remove_set", "delete the school dates"))]
    fake.llm_replies = [step("delete", pages=[SCHOOL]), DONE, FITS]
    await say("delete the school dates")
    fake.pages[SCHOOL] += f"- {day(25)}: Fair\n"
    assert "Someone has edited" in await say("yes")
    assert "Fair" in fake.pages[SCHOOL]


async def test_too_much_for_one_question_is_not_asked(fake, say):
    fake.pages[SCHOOL] += "".join(f"- {day(30 + i)}: Number {i} {'long ' * 18}\n"
                                  for i in range(40))
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "empty it"))]
    fake.llm_replies = [step("change", changes=[{"page": SCHOOL, "whole": "# School dates"}]),
                        DONE, FITS]
    assert await say("empty the school dates") == changes.TOO_LONG
    await say("yes")
    assert fake.pages == before


async def test_his_question_and_the_answer_to_it(fake, say):
    fake.understood = [wants(("change_entry", "move the camp")), wants(("answer", ""))]
    fake.llm_replies = [step("ask", say="To which day?")]
    assert await say("move the camp") == "To which day?"
    fake.llm_replies = [edit(SCHOOL, ("replace", 7, f"- {day(14)}: Ski camp")), DONE, FITS]
    assert day(14) in await say("ok")  # no small talk now
    assert day(14) in fake.pages[SCHOOL]


async def test_a_long_question_is_still_open(fake, say, store):
    rows = "\n".join(f"• Number {i} {'long ' * 9}" for i in range(55))
    long = f"Which of these?\n{rows}\nOr?"
    assert 2500 < len(long) < changes.MAX_REPLY
    fake.understood = [wants(("change_entry", "move it"))]
    fake.llm_replies = [step("ask", say=long)]
    assert await say("move it") == long
    fake.understood = [wants()]
    fake.llm_replies = [step("ask", say="And to when?")]
    assert await say("ok") == "And to when?"
    assert "Number 54" in prompts(fake)[-1] and "Or?" in prompts(fake)[-1]


@pytest.mark.parametrize("size", [17_000, 20_000])
async def test_a_long_pasted_message_is_known_to_its_end(fake, say, size):
    # 20,000 characters is the most that the gateway passes on.
    text = "What do you think of this? ".ljust(size - 13, "x") + " the last one"
    fake.understood = [wants(("answer", "")), wants(("change_entry", "add the last one"))]
    fake.llm_replies = ["Nice."]
    assert len(text) == size and await say(text) == "Nice."
    fake.llm_replies = [step("ask", say="Where?")]
    await say("add the last one to the todos")
    assert text in prompts(fake)[-1]


async def test_a_question_before_an_answer_is_still_open(fake, say):
    fake.understood = [wants(("change_entry", "move the camp"), ("answer", "when is the concert"))]
    fake.llm_replies = [step("ask", say="To which day?"), "On Monday."]
    assert await say("move the camp, and when is the concert?") == "To which day?\n\nOn Monday."
    fake.understood = [wants()]
    fake.llm_replies = [step("ask", say="Really?")]
    assert await say("ok") == "Really?"


async def test_a_new_question_replaces_the_old_one(fake, say):
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "x")), wants(("change_entry", "y"))]
    fake.llm_replies = [edit(SCHOOL, ("delete", 8)), DONE, NOT, DONE, NOT]
    await say("drop the concert")
    fake.llm_replies = [step("ask", say="Which one?")]
    assert await say("no, the other one") == "Which one?"
    fake.understood = [wants()]
    fake.llm_replies = [step("ask", say="Which one?")]
    await say("yes")
    assert fake.pages == before


async def test_a_question_beside_a_change_is_answered(fake, say):
    fake.understood = [wants(("change_entry", "milk money is done"),
                             ("answer", "when is the camp"))]
    fake.llm_replies = [edit(TODOS, ("replace", 2, "- [x] milk money")), DONE, FITS, "On Friday."]
    reply = await say("milk money is paid, and when is the camp?")
    assert "[x] milk money" in reply and reply.endswith("On Friday.")
    assert assistant.ANSWERED in next(p for p in prompts(fake) if "next step" in p)


async def test_what_is_not_about_the_pages_goes_the_usual_way(fake, say):
    fake.understood = [wants(("not_possible", "write to Robin"))]
    fake.llm_replies = [step("other")]
    assert "I can't do that" in await say("write to Robin that we are late")
    fake.understood = [wants()]
    fake.llm_replies = [step("other"), "You are welcome."]
    assert await say("that was a great help with the party") == "You are welcome."


async def test_clearing_the_chat(fake, say, store, on):
    await say("todos")
    fake.understood = [wants(("not_possible", "clear the chat"))]
    fake.llm_replies = [step("forget_chat"), step("done")]
    assert await say("clear the chat") == assistant.FORGOTTEN
    assert store.get(_conversation(msg("x"))) is None and not store.keys("forgot:")
    await say("todos")  # is remembered again
    assert store.get(_conversation(msg("x")))
    fake.understood = [wants(("answer", "when is the camp?"))]
    fake.llm_replies = [step("forget_chat"), step("other"), "On Friday."]
    reply = await say("forget our chat, then tell me the day of the camp please")
    assert reply == f"{assistant.FORGOTTEN}\n\nOn Friday."


async def test_without_a_usable_answer_the_usual_way_is_left(fake, say):
    before = dict(fake.pages)
    fake.understood = [wants(("cancel_reminder", "x"))]
    fake.llm_replies = ["no", "no"]
    assert await say("cancel it")
    fake.understood = ["no", "no"]
    fake.llm_replies = [edit(TODOS, ("add", -1, "- [ ] eggs")), DONE]
    assert "+ - [ ] eggs" in await say("eggs!!")  # the quick step failed, the free steps did not
    assert fake.pages[TODOS] == before[TODOS] + "- [ ] eggs\n"


async def test_it_gives_up_after_a_while(fake, say, monkeypatch):
    async def slow(*_, **__):
        await asyncio.sleep(5)
    monkeypatch.setattr(free, "SECONDS", 0.01)
    monkeypatch.setattr(assistant, "work", slow)
    fake.understood = [wants(("change_entry", "x"))]
    assert await say("move the camp") == free.TOO_SLOW


async def test_only_in_private_chats_and_only_if_switched_on(fake, say, gw, llm, settings, store):
    fake.understood = [wants(("note", "a b"), ("todo", "c d"))] * 2
    assert "Noted" in await say("Brain, note a b and put c d on the list", group=True)
    assert "Noted" in await chat.handle(msg("note a b and put c d on the list"), gw, llm, settings,
                                        store)
    assert steps(fake) == 0 and fake.pages[INBOX].count("a b") == 2


@pytest.fixture
def group(gw, llm, settings, store):
    """What someone writes in the group, with the free steps on there too."""
    s = replace(settings, free_steps="all")

    async def _say(text: str, sender: str = "Alex", private: bool = False) -> str | None:
        m = msg(text, group=not private, sender=sender)
        m.timestamp = int(datetime.now().timestamp() * 1000)
        return await chat.handle(m, gw, llm, s, store)
    return _say


async def test_the_group_gets_the_free_steps_when_spoken_to(fake, group):
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "the ski camp is a day later"))]
    fake.llm_replies = [edit(SCHOOL, ("replace", 7, f"- {day(13)}: Ski camp")), DONE, FITS]
    assert await group("the ski camp is a day later") is None and steps(fake) == 0
    assert '"undo"' in await group("Brain, the ski camp is a day later")
    first = next(p for p in prompts(fake) if "next step" in p)
    assert "This is the family group. Alex writes" in first and "private chat" not in first
    assert "nothing to undo" in await group("Brain, undo", "Sam")  # it was not Sam's
    assert day(13) in fake.pages[SCHOOL]
    await group("Brain, undo")
    assert fake.pages == before


async def test_only_the_person_who_asked_can_say_yes(fake, group):
    before = dict(fake.pages)
    fake.understood = [wants(("remove_set", "delete the school dates"))]
    fake.llm_replies = [step("delete", pages=[SCHOOL]), DONE, FITS]
    assert (await group("Brain, delete the school dates")).endswith(changes.SHALL_I)
    for word in ("yes", "go ahead", "no"):
        assert "only Alex can say yes or no" in await group(f"Brain, {word}", "Sam")
    assert fake.pages == before and len(fake.understand_calls) == 1
    assert "page deleted" in await group("Brain, yes")
    assert SCHOOL not in fake.pages


async def test_the_group_and_private_chats_know_nothing_of_each_other(fake, group):
    fake.understood = [wants(("answer", ""))] * 2
    fake.llm_replies = ["The private answer.", "The group answer."]
    await group("what about the surprise?", private=True)
    await group("Brain, what about the picnic?")
    for private in (True, False):
        fake.understood = [wants(("change_entry", "x"))]
        fake.llm_replies = [step("ask", say="Which?")]
        await group("move it, Brain", private=private)
        mine, other = ("surprise", "picnic") if private else ("picnic", "surprise")
        assert mine in prompts(fake)[-1] and other not in prompts(fake)[-1]


async def test_someone_else_can_go_on_from_a_question_in_the_group(fake, group):
    fake.understood = [wants(("change_entry", "move the camp")), wants(("change_entry", "14th"))]
    fake.llm_replies = [step("ask", say="To which day?")]
    await group("Brain, move the camp")
    fake.llm_replies = ["You are welcome."]
    await group("Brain, ok", "Sam")  # small talk: nobody asked Sam
    assert steps(fake) == 1
    fake.llm_replies = [edit(SCHOOL, ("replace", 7, f"- {day(14)}: Ski camp")), DONE, FITS]
    assert day(14) in await group("Brain, to the 14th", "Sam")
    assert "Alex: Brain, move the camp\nyou: To which day?" in prompts(fake)[-2]


async def test_an_overheard_answer_is_kept_once_and_changes_nothing(fake, group, store):
    await group("answer all", private=True)
    await group("Brain, answer all")
    before = dict(fake.pages)
    fake.llm_replies = ["On Friday."]
    n = steps(fake)
    assert await group("when is the ski camp?") == "On Friday."
    kept = json.loads(store.get("history:group"))
    assert [t["text"] for t in kept].count("On Friday.") == 1
    assert steps(fake) == n and fake.pages == before


async def test_a_request_without_the_name_is_asked_about_first(fake, group):
    await group("Brain, answer all")
    before = dict(fake.pages)
    fake.understood = [wants(("todo", "eggs"))]
    fake.llm_replies = [edit(TODOS, ("add", -1, "- [ ] eggs")), DONE]
    reply = await group("we need eggs, put them on the list")
    assert reply.startswith("I would change this:") and reply.endswith(changes.SHALL_I)
    assert "+ - [ ] eggs" in reply and fake.pages == before and fake.seen == [1, 1]
    assert assistant.OVERHEARD in prompts(fake)[-1]
    assert await group("yes", "Sam") is None and fake.pages == before
    assert "+ - [ ] eggs" in await group("yes")
    assert fake.pages[TODOS] == before[TODOS] + "- [ ] eggs\n"


@pytest.mark.parametrize("quick", [
    wants(("change_entry", "x"), for_me=False), wants(for_me=False), wants(("undo", ""))])
async def test_family_talk_changes_nothing_and_asks_nothing(fake, group, quick):
    await group("Brain, answer all")
    before = dict(fake.pages)
    fake.understood, fake.llm_replies = [quick], ["SKIP"]
    assert await group("we should tidy up the club dates sometime") is None
    assert steps(fake) == 0 and fake.pages == before


async def test_the_free_steps_can_still_find_it_was_not_for_him(fake, group, store):
    await group("Brain, answer all")
    before = dict(fake.pages)
    for did in ([step("other")], [step("forget_chat"), step("done")]):
        fake.understood, fake.llm_replies = [wants(("change_entry", "x"))], [*did, "SKIP"]
        assert await group("we should tidy up the club dates sometime") is None
    assert fake.pages == before and store.get("history:group")


async def test_a_failure_without_the_name_leaves_no_eyes(fake, group, monkeypatch):
    async def fails(*_, **__):
        raise httpx.ConnectError("no")
    await group("Brain, answer all")
    seen = list(fake.seen)
    monkeypatch.setattr(free, "work", fails)
    fake.understood = [wants(("todo", "eggs"))]
    assert await group("we need eggs, put them on the list") is None
    assert fake.seen == seen and len(fake.ever_seen) == len(seen) + 1


async def test_shall_i_is_shown_also_if_the_answer_beside_it_fails(fake, group):
    await group("Brain, answer all")
    fake.understood = [wants(("todo", "eggs"), ("answer", "when is the camp"))]

    def then_fails(_):
        fake.llm_fails = True
        return DONE
    fake.llm_replies = [edit(TODOS, ("add", -1, "- [ ] eggs")), then_fails]
    reply = await group("put eggs on the list, and when is the camp?")
    assert chat.NOT_ANSWERED in reply and reply.endswith(changes.SHALL_I)


async def test_going_on_from_his_question_without_the_name(fake, group):
    await group("Brain, answer all")
    fake.understood = [wants(("change_entry", "move the camp")), wants(for_me=False)]
    fake.llm_replies = [step("ask", say="To which day?")]
    await group("Brain, move the camp")
    fake.llm_replies = [edit(SCHOOL, ("replace", 7, f"- {day(14)}: Ski camp")), DONE, FITS]
    reply = await group("to the 14th")
    assert day(14) in reply and reply.endswith(changes.SHALL_I)


async def test_what_the_family_said_to_each_other_only_helps(fake, group):
    await group("Brain, answer all")
    await group("Sam, the ladder is at Kim's")
    fake.understood = [wants(("note", "that"))]
    fake.llm_replies = [step("ask", say="What?")]
    await group("Brain, note that")
    assert f"{assistant.HEARD}\nAlex to Sam: Sam, the ladder is at Kim's" in prompts(fake)[-1]
    fake.understood = [wants(("not_possible", "x")), wants(("note", "that"))]
    fake.llm_replies = [step("forget_chat"), step("done")]
    assert await group("Brain, clear the chat") == assistant.FORGOTTEN
    fake.llm_replies = [step("ask", say="What?")]
    await group("Brain, note that")
    assert "ladder" not in prompts(fake)[-1]


async def test_long_replies_are_kept_whole_for_the_free_steps_only(on, store):
    now = datetime.now(on.tz)
    chat.remember(store, msg("x"), "y" * 3900, now, whole=True)
    history = recent(store, msg("x"), now)
    assert len(history[-1]["text"]) == 3900 and len(chat.earlier(history)) < 700


PRIVATE = Situation(name="Brain", sender="Alex", private=True, addressed=True)
ASKS = [{"who": "Alex", "text": "x"}, {"who": "you", "text": "Which one?", "asks": True}]


@pytest.mark.parametrize(("text", "actions", "simple"), [
    ("remind us on Friday at 5pm to buy a cake", [("reminder", "on Friday at 5pm buy a cake")],
     True),
    ("undo that please", [("undo", "")], True),
    ("put milk on the list", [("todo", "milk")], True),
    ("put milk on the list by Friday", [("todo", "milk")], False),
    ("no, at 9", [("reminder", "at 9")], False),
    ("und auch Brot", [("todo", "Brot")], False),
    ("vergiss was wir geschrieben haben", [("undo", "")], False),
    ("can you clear our chat?", [("answer", "")], False),
    ("write that down", [("note", "that")], False),
    ("note the code is blue", [("note", "the code is red")], False),
    ("note the ladder is at Sam's and that thing we said about the gate and the garden too",
     [("note", "the ladder is at Sam's")], False),
    ("note a and move b", [("note", "a"), ("change_entry", "b")], False),
    ("remember that Kim likes tea", [("fact", "Kim likes tea")], False),
    ("the bin is blue now", [], False), ("the bin is blue now", [("answer", "")], False),
    ("tell me about the camp", [("answer", "")], True),
    ("what's on, and show the todos", [("answer", ""), ("show_todos", "")], True),
    ("put milk on the shopping list in the app", [("not_possible", "milk")], True),
    ("Milch auf die Einkaufsliste", [("not_possible", "Milch")], True),
    ("sort the todos", [("not_possible", "sort the todos")], False),
    ("antworte nur mit Namen", [("switch_answering", "")], True)])
def test_what_is_simple(text, actions, simple):
    got = Understood.model_validate(json.loads(wants(*actions)))
    assert free.is_simple(got, text, PRIVATE, []) is simple
    if simple and actions[0][0] in {"todo", "reminder"}:
        assert not free.is_simple(got, text, PRIVATE, ASKS)
        assert not free.is_simple(got, text, replace(PRIVATE, asked=True), [])


async def test_the_help_says_how_it_works(say, gw, llm, settings, store):
    here = await say("help")
    assert "exactly what changed" in here and "before I" not in here
    assert "before I" in await say("Brain, help", group=True)
    assert "before I" in await chat.handle(msg("help"), gw, llm, settings, store)


def test_the_setting(monkeypatch):
    for value, want in (("", "off"), ("Private", "private"), ("all", "all")):
        monkeypatch.setenv("BRAIN_FREE_STEPS", value)
        assert Settings.from_env().free_steps == want
    monkeypatch.setenv("BRAIN_FREE_STEPS", "group")
    with pytest.raises(ValueError):
        Settings.from_env()


def test_what_belongs_on_the_pages():
    got = Understood.model_validate(json.loads(wants(
        ("todo", "eggs"), ("answer", "when?"), ("not_possible", "call Robin"))))
    assert free.wants(got) == ['todo "eggs"'] and free.wants(None) == []
