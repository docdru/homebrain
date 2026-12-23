from dataclasses import replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from brain.birthdays import Reminders, for_question, message, upcoming
from brain.brief import compose, deliver
from homebrain_contracts import Birthday, InboundMessage

from brain import chat

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 21, 9, 0, tzinfo=TZ)
TODAY = NOW.date()


def bday(name: str, on: date, year: int | None = None, private: bool = False) -> dict:
    return {"name": name, "month": on.month, "day": on.day, "year": year, "private": private}


def born(name: str, month: int, day: int, year: int | None = None) -> Birthday:
    return Birthday(name=name, month=month, day=day, year=year)


def msg(text: str, private: bool = False) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=not private,
                          sender_id="s-alex")


@pytest.mark.parametrize("today,on,turns", [
    (date(2027, 2, 27), date(2027, 2, 28), 7),  # not a leap year
    (date(2028, 2, 28), date(2028, 2, 29), 8),
    (date(2027, 3, 1), date(2028, 2, 29), 8),
])
def test_29_february_comes_every_year(today, on, turns):
    [n] = upcoming([born("Leap", 2, 29, 2020)], today)
    assert (n.on, n.turns) == (on, turns)


def test_message_covers_the_day_and_a_week_ahead_across_new_year():
    people = [born("Mia", 12, 28, 2018), born("Oma", 1, 4), born("Sam", 12, 29, 1980)]
    assert message(people, date(2026, 12, 28), [7, 0]) == (
        "🎂 Today: Mia turns 8\n🎂 In 7 days (Mon 04 Jan): Oma's birthday")
    assert message(people, date(2026, 12, 20), [7, 0]) is None
    assert message([born("New", 12, 28, 2026)], date(2026, 12, 28), [0]) == (
        "🎂 Today: New's birthday")


def test_question_lines():
    people = [born("Mia Example", 2, 3, 2018), born("Oma Example", 5, 1)]
    assert for_question(people, "what's on tomorrow?", TODAY) == []
    [line] = for_question(people, "Was wünscht sich Mia?", TODAY)
    assert line == ("Mia Example: 03 February 2018, next on Wednesday 03 February 2027, "
                    "is 8 now and turns 9 then")
    named_first = for_question(people, "Wann ist Omas Geburtstag?", TODAY)
    assert len(named_first) == 2 and named_first[0].startswith("Oma Example: 01 May, next")
    many = [born(f"P{i}", 1, 1) for i in range(130)]
    assert for_question(many, "whose birthday is next?", TODAY)[-1].startswith("… and 30 more")


async def test_reminders_split_family_and_private_and_go_once(fake, gw, settings, store):
    fake.birthdays = [bday("Mia", TODAY, 2018), bday("Oma", TODAY + timedelta(days=7)),
                      bday("Colleague", TODAY, private=True)]
    job = Reminders(gw, settings, store)
    await job.tick(NOW - timedelta(minutes=1))
    assert fake.sent == []
    await job.tick(NOW)
    await Reminders(gw, settings, store).tick(NOW + timedelta(hours=1))  # after a restart
    assert fake.sent == ["🎂 Today: Mia turns 8\n🎂 In 7 days (Mon 28 Dec): Oma's birthday"]
    assert fake.sent_private == [
        ("s-alex", "🎂 Today: Colleague's birthday\n(from your own contacts)")]


async def test_reminders_wait_after_a_failure_then_catch_up(fake, gw, settings, store):
    fake.birthdays, fake.birthdays_fail = [bday("Mia", TODAY)], True
    job = Reminders(gw, settings, store)
    await job.tick(NOW)
    fake.birthdays_fail = False
    await job.tick(NOW + timedelta(minutes=5))
    assert fake.sent == []
    await job.tick(NOW + timedelta(minutes=16))
    assert fake.sent == ["🎂 Today: Mia's birthday"]


async def test_reminders_can_be_off(fake, gw, settings, store):
    fake.birthdays = [bday("Mia", TODAY)]
    off = replace(settings, birthday_remind_days=[])
    await Reminders(gw, off, store).tick(NOW)
    assert fake.sent == []


async def test_contacts_added_later_in_the_day_still_get_todays_reminder(fake, gw, settings,
                                                                         store):
    await Reminders(gw, settings, store).tick(NOW)  # none configured yet
    assert fake.sent == []
    fake.birthdays = [bday("Mia", TODAY)]
    await Reminders(gw, settings, store).tick(NOW + timedelta(hours=2))
    assert fake.sent == ["🎂 Today: Mia's birthday"]


async def test_brief_and_its_page_never_have_private_birthdays(fake, gw, llm, settings, store):
    today = datetime.now(TZ).date()
    fake.birthdays = [bday("Mia", today), bday("Colleague", today, private=True)]
    await chat.handle(msg("brief", private=True), gw, llm, settings, store)
    brief = await compose(gw, llm, settings, store, today)
    await deliver(gw, settings, store, brief)
    for call in fake.llm_calls:
        assert "Birthdays:\n- Today: Mia's birthday" in call["messages"][1]["content"]
    assert "Colleague" not in str(fake.llm_calls) + str(fake.pages) + str(fake.sent)


async def test_brief_says_when_birthdays_are_unavailable(fake, gw, llm, settings, store):
    fake.birthdays, fake.birthdays_fail = [], True
    brief = await compose(gw, llm, settings, store, TODAY)
    assert "birthdays unavailable" in brief.facts_text


async def test_own_contacts_are_used_only_in_the_private_chat(fake, gw, llm, settings, store):
    fake.birthdays = [bday("Colleague", TODAY, 1990, private=True), bday("Mia", TODAY, 2018)]
    for private in (False, True):
        await chat.handle(msg("Brain, when is Colleague's birthday?", private), gw, llm,
                          settings, store)
        prompt = fake.llm_calls[-1]["messages"][1]["content"]
        assert ("- Colleague: 21 December 1990" in prompt) is private
        assert "- Mia: 21 December 2018" in prompt
        reply = await chat.handle(msg("Geburtstage", private), gw, llm, settings, store)
        assert ("Colleague" in reply) is private and "Mia" in reply


async def test_an_old_i_dont_know_does_not_hide_the_new_answer(fake, gw, llm, settings, store):
    fake.birthdays = [bday("Colleague", TODAY, private=True)]
    fake.llm_replies = ["I don't know when that is.", "On 21 December."]
    ask = msg("Brain, when is Colleague's birthday?")
    await chat.handle(ask, gw, llm, settings, store)
    fake.birthdays[0]["private"] = False  # now shared with the family
    await chat.handle(ask, gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    assert "I don't know" not in prompt and "- Colleague: 21 December" in prompt


async def test_birthdays_command_without_contacts(fake, gw, llm, settings, store):
    assert "no contacts" in await chat.handle(msg("birthdays"), gw, llm, settings, store)
