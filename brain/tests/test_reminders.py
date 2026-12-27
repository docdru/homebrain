from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from brain.reminders import ReminderFields, ReminderRejected, check, to_line
from brain.todos import parse
from homebrain_contracts import InboundMessage

from brain import chat, reminders

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=TZ)


@pytest.mark.parametrize("text,rest", [
    ("remind: Friday 9:00 order the gift", "Friday 9:00 order the gift"),
    ("Remind us: tomorrow call Oma", "tomorrow call Oma"),
    ("erinnere mich: morgen Müll rausbringen", "morgen Müll rausbringen"),
    ("Brain, remind us on Friday to buy a tree", "on Friday to buy a tree"),
])
def test_parse_remind(text, rest):
    assert chat.parse(text, "Brain") == chat.Command("remind", rest)


@pytest.mark.parametrize("text", ["remind me later", "erinnerst du dich?", "reminder is set"])
def test_ordinary_chat_is_not_a_reminder(text):
    assert chat.parse(text, "Brain") is None


def test_parse_list_and_cancel():
    assert chat.parse("reminders", "Brain") == chat.Command("reminders")
    assert chat.parse("Erinnerungen", "Brain") == chat.Command("reminders")
    assert chat.parse("cancel reminder 2", "Brain") == chat.Command("cancel", "2")
    assert chat.parse("lösche Erinnerung #3", "Brain") == chat.Command("cancel", "3")


@pytest.mark.parametrize("fields,error", [
    ({"title": "x", "date": "2026-12-20"}, "passed"),
    ({"title": "x", "date": "2026-12-21", "time": "09:00"}, "passed"),
    ({"title": "x", "date": "2028-01-01"}, "year"),
    ({"title": "x", "date": "2026-02-30"}, "date"),
    ({"title": "x", "date": "2026-12-22", "time": "25:00"}, "date"),
])
def test_check_rejects(fields, error):
    with pytest.raises(ReminderRejected, match=error):
        check(ReminderFields.model_validate(fields), NOW)


def test_lines_are_gitquire_action_items_and_parse_back():
    timed = check(ReminderFields(title="Order  gift @alex due: 2027-01-01", date="2026-12-26",
                                 time="9:00"), NOW)
    line = to_line(timed, "Alex")
    assert line == "- [ ] Order gift alex (Alex) due: 2026-12-26 at: 09:00"
    item = parse("Notes/Reminders.md", line)[0]
    assert (item.text, item.due, item.at, item.done) == (
        "Order gift alex (Alex)", date(2026, 12, 26), time(9, 0), False)
    all_day = to_line(check(ReminderFields(title="Bin day", date="2026-12-24"), NOW), "Sam")
    assert all_day == "- [ ] Bin day (Sam) due: 2026-12-24"


def test_parse_understands_gitquire_due_forms():
    md = ("- [ ] a due 2026-12-24\n- [ ] b 📅 2026-12-25\n"
          "- [x] c @bob due: 2026-12-01 → done, see [[Garden]]\n- [ ] d")
    items = parse("p", md)
    assert [i.due for i in items] == [date(2026, 12, 24), date(2026, 12, 25),
                                      date(2026, 12, 1), None]
    assert items[2].text == "c @bob" and items[2].done


def msg(text: str) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=True)


async def test_remind_list_cancel_flow(fake, gw, llm, settings, store):
    day = (datetime.now(TZ).date() + timedelta(days=1)).isoformat()
    fake.llm_replies = [f'{{"title": "Call Oma", "date": "{day}", "time": "18:30"}}']
    reply = await chat.handle(msg("remind: tomorrow 18:30 call Oma"), gw, llm, settings, store)
    assert reply.startswith("Reminder set: Call Oma,") and "18:30" in reply
    assert fake.pages["Notes/Reminders.md"] == f"- [ ] Call Oma (Alex) due: {day} at: 18:30\n"

    listing = await chat.handle(msg("reminders"), gw, llm, settings, store)
    assert "1. " in listing and "Call Oma (Alex)" in listing
    assert await chat.handle(msg("cancel reminder 1"), gw, llm, settings, store) == (
        "Cancelled: Call Oma (Alex).")
    assert fake.pages["Notes/Reminders.md"].startswith("- [x] Call Oma")
    assert "→ cancelled" in fake.pages["Notes/Reminders.md"]
    assert "first" in await chat.handle(msg("cancel reminder 1"), gw, llm, settings, store)


async def test_unreadable_reminder_creates_nothing(fake, gw, llm, settings, store):
    fake.llm_replies = ["no idea", "still no idea"]
    reply = await chat.handle(msg("remind: sometime maybe"), gw, llm, settings, store)
    assert "could not work out" in reply and "Notes/Reminders.md" not in fake.pages


async def test_due_items_are_posted_once(fake, gw, settings, store):
    fake.pages["Notes/Reminders.md"] = (
        "- [ ] Call Oma (Alex) due: 2026-12-21 at: 09:40\n"
        "- [ ] Bin day (Sam) due: 2026-12-21\n"
        "- [ ] Later (Sam) due: 2026-12-21 at: 18:00\n"
        "- [x] Done already due: 2026-12-21 at: 08:00\n")
    fake.pages["Todos/Family.md"] += "- [ ] Pay the school trip due: 2026-12-21\n"
    settings = replace(settings, reminder_time=time(9, 45))
    now = NOW.replace(hour=9, minute=50)
    sent = await reminders.send_due(gw, settings, store, now)
    assert sent == 2  # a todo is not posted on its last day, but before
    assert sorted(fake.sent) == ["⏰ Reminder: Bin day (Sam)", "⏰ Reminder: Call Oma (Alex)"]
    assert await reminders.send_due(gw, settings, store, now + timedelta(minutes=5)) == 0


async def test_missed_reminders_catch_up_then_expire(fake, gw, settings, store):
    fake.pages["Notes/Reminders.md"] = "- [ ] Early one due: 2026-12-21 at: 06:00\n"
    await reminders.send_due(gw, settings, store, NOW)
    assert fake.sent == ["⏰ Reminder: Early one (sent late, the computer was asleep)"]
    fake.pages["Notes/Reminders.md"] = "- [ ] Long ago due: 2026-12-19 at: 06:00\n"
    assert await reminders.send_due(gw, settings, store, NOW) == 0


async def test_brief_lists_reminders_due(fake, gw, llm, settings, store):
    from brain.facts import gather, render
    fake.pages["Notes/Reminders.md"] = "- [ ] Call Oma (Alex) due: 2026-12-22 at: 18:30\n"
    facts = await gather(gw, llm, replace(settings, files_inbox=None), store,
                         date(2026, 12, 21))
    assert "by their last day:\n- Tue 22 Dec 18:30: Call Oma (Alex)" in render(facts, TZ)


TODOS = "Todos/Family.md"


async def test_a_todo_is_posted_a_week_before_and_the_evening_before(fake, gw, settings, store):
    fake.pages[TODOS] = ("- [ ] Pay the trip due: 2026-12-28\n- [ ] Return form due: 2026-12-28\n"
                         "- [ ] Bake due: 2026-12-22 at: 08:00\n- [ ] No day\n")

    async def at(day: int, hour: int) -> list[str]:
        fake.sent.clear()
        await reminders.send_due(gw, settings, store, NOW.replace(day=day, hour=hour))
        return list(fake.sent)

    assert await at(21, 17) == []
    bake, week = await at(21, 18)
    assert bake.startswith("⏰ Last day tomorrow, Tue 22 Dec:\n• Bake\n")
    assert week.startswith("⏰ Last day in a week, Mon 28 Dec:\n• Pay the trip\n• Return form\n")
    assert await at(21, 19) == []
    assert await at(22, 8) == ["⏰ Reminder: Bake"]
    for done in ("Pay", "Bake"):
        fake.pages[TODOS] = fake.pages[TODOS].replace(f"[ ] {done}", f"[x] {done}")
    [evening] = await at(27, 18)
    assert "tomorrow" in evening and "Return form" in evening and "Pay" not in evening
    assert await at(28, 9) == []


async def test_an_overdue_todo_is_asked_about_once(fake, gw, settings, store):
    fake.pages[TODOS] = "- [ ] Old one due: 2026-12-20\n- [ ] Pay due: 2026-12-21\n"
    fake.pages["Notes/Reminders.md"] = "- [ ] Gift due: 2026-12-21 at: 09:00\n"
    fake.shared_pages["family"] = {"A.md": "- [ ] Theirs due: 2026-12-21\n"}
    await reminders.send_due(gw, settings, store, NOW)  # the first day it runs
    fake.sent.clear()
    assert await reminders.send_due(gw, settings, store, NOW.replace(day=22, hour=8)) == 0
    assert await reminders.send_due(gw, settings, store, NOW.replace(day=22)) == 1
    assert "• Pay, until Mon 21 Dec" in fake.sent[0] and "Old one" not in fake.sent[0]
    assert await reminders.send_due(gw, settings, store, NOW.replace(day=23)) == 0


async def test_tick_off_and_drop(fake, gw, llm, settings, store):
    page = ("- [ ] Registration: ski camp (Plan) due: 2027-01-10\n- [ ] Ski wax\n"
            "- [ ] Homework sheet\n")
    fake.pages[TODOS] = page

    async def say(text: str) -> str | None:
        return await chat.handle(msg(text), gw, llm, settings, store)

    # Not for the brain, or about nothing it knows.
    for text in ("done with work", "ski camp is done", "done dinner", "done 1"):
        assert await say(text) is None and fake.pages[TODOS] == page
    assert (await say("done ski camp")).startswith("Ticked off:\n• Registration: ski camp (Plan)")
    assert fake.pages[TODOS].startswith("- [x] Registration")
    assert "Undone" in await say("undo") and fake.pages[TODOS] == page
    assert "That fits 2" in await say("Brain, ski is done")
    assert fake.pages[TODOS] == page
    assert "changed nothing" in await say("Brain, no")
    # Whole words first, then the start of one.
    fake.pages[TODOS] += "- [ ] Skiing trip\n"
    assert "Skiing" not in await say("Brain, ski is done")
    await say("Brain, no")
    assert "Skiing trip" in await say("done skii")
    assert "Cancelled" in await say("drop homework")
    assert "- [x] Homework sheet → cancelled" in fake.pages[TODOS]


async def test_the_brief_shows_a_dated_todo_only_in_its_last_week(fake, gw, llm, settings, store):
    from brain.facts import gather, render
    fake.pages[TODOS] = ("- [ ] Soon due: 2026-12-28\n- [ ] Much later due: 2027-09-19\n"
                         "- [ ] Any time\n")
    brief = render(await gather(gw, llm, settings, store, date(2026, 12, 21)), TZ)
    assert "- Mon 28 Dec: Soon" in brief and "Much later" not in brief and "- Any time" in brief
    # A question gets all of them, with the day.
    question = render(await gather(gw, llm, settings, store, date(2026, 12, 21),
                                   with_documents=False), TZ)
    assert "- Much later (until Sun 19 Sep 2027)" in question
