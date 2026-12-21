from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from brain.reminders import ReminderFields, ReminderRejected, check, to_event
from homebrain_contracts import InboundMessage

from brain import chat

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=TZ)


@pytest.mark.parametrize("text,rest", [
    ("remind: Friday 9:00 order the gift", "Friday 9:00 order the gift"),
    ("Remind us: tomorrow call Oma", "tomorrow call Oma"),
    ("erinnere mich: morgen Müll rausbringen", "morgen Müll rausbringen"),
    ("Brain, remind us on Friday to buy a tree", "on Friday to buy a tree"),
])
def test_parse_remind(text, rest):
    cmd = chat.parse(text, "Brain")
    assert cmd == chat.Command("remind", rest)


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


def test_events_for_timed_and_all_day(settings):
    timed = check(ReminderFields(title="Order  gift", date="2026-12-26", time="9:00"), NOW)
    ev = to_event(timed, settings, "Alex")
    assert ev.title == "Order gift" and ev.alarm_minutes_before == 0
    assert ev.start == datetime(2026, 12, 26, 9, 0, tzinfo=TZ)
    assert (ev.end - ev.start).seconds == 1800
    day = to_event(check(ReminderFields(title="Bin day", date="2026-12-24"), NOW), settings, "A")
    assert day.start == date(2026, 12, 24) and day.alarm_minutes_before == -540
    assert settings.all_day_alert == time(9, 0)


def msg(text: str) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=True)


async def test_remind_list_cancel_flow(fake, gw, llm, settings, store):
    tomorrow = (datetime.now(TZ).date().toordinal() + 1)
    day = date.fromordinal(tomorrow).isoformat()
    fake.llm_replies = [f'{{"title": "Call Oma", "date": "{day}", "time": "18:30"}}']
    reply = await chat.handle(msg("remind: tomorrow 18:30 call Oma"), gw, llm, settings, store)
    assert reply.startswith("Reminder set:") and "18:30, Call Oma" in reply
    created = fake.own_events[0]
    assert created["title"] == "Call Oma" and created["alarm_minutes_before"] == 0
    assert "Alex" in created["description"]

    listing = await chat.handle(msg("reminders"), gw, llm, settings, store)
    assert "1. " in listing and "Call Oma" in listing
    assert await chat.handle(msg("cancel reminder 1"), gw, llm, settings, store) == (
        "Cancelled: Call Oma.")
    assert fake.own_events == []
    assert "first" in await chat.handle(msg("cancel reminder 1"), gw, llm, settings, store)


async def test_unreadable_reminder_creates_nothing(fake, gw, llm, settings, store):
    fake.llm_replies = ["no idea", "still no idea"]
    reply = await chat.handle(msg("remind: sometime maybe"), gw, llm, settings, store)
    assert "could not work out" in reply and fake.own_events == []
