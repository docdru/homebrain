from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from brain.facts import gather, render
from brain.settings import _choice
from homebrain_contracts import InboundMessage

from brain import chat, reminders, shared_todos

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
FAMILY = {
    "Lists/Trip.md": "- [ ] Pack passports\n- [x] Book hotel\n",
    "Projects/Garden.md": "- [ ] Prune roses due: 2026-12-21\n- [ ] Buy seeds\n",
    "Old/2019.md": "- [ ] Forgotten thing\n",
    "Lists/Ski.md": "# Ski\n- [ ] Wax the skis\n- [ ] Helmets\n"
                    "<!-- relevant from mid-January -->\n",
}


def msg(text):
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=True)


async def test_all_open_items_and_due_ones(fake, gw, settings):
    fake.shared_pages["family"] = FAMILY
    items = await shared_todos.open_items(gw)
    assert [t.text for t in items] == ["Pack passports", "Prune roses", "Buy seeds",
                                       "Forgotten thing", "Wax the skis", "Helmets"]
    due = await shared_todos.due_items(gw, settings)
    assert [t.text for t in due] == ["Prune roses"]
    assert due[0].page == "family:Projects/Garden.md"
    assert await shared_todos.due_items(gw, replace(settings, shared_due="off")) == []


async def test_undated_items_stay_out_of_the_brief(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    facts = await gather(gw, llm, settings, store, NOW.date(), with_documents=False)
    text = render(facts, settings.tz)
    assert "Prune roses" in text and "Pack passports" not in text


async def test_todos_command_lists_them_with_their_page(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    reply = await chat.handle(msg("todos"), gw, llm, settings, store)
    assert "Pack passports (family:Lists/Trip)" in reply and "Buy seeds" in reply


async def test_question_gets_fitting_items_first(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    await chat.handle(msg("Brain, what's left for the trip?"), gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    section = prompt.split("Open checklist items")[1]
    assert section.index("Pack passports") < section.index("Buy seeds")


async def test_shared_due_items_are_pinged_but_not_cancelled(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    settings = replace(settings, reminder_time=time(9, 45))
    evening = NOW.replace(hour=18, minute=0) - timedelta(days=1)
    assert await reminders.send_due(gw, settings, store, evening) == 1
    assert fake.sent == [
        "⏰ Last day tomorrow, Mon 21 Dec:\n• Prune roses (family:Projects/Garden)"]
    # "reminders" lists from the real today, so give it an item that is still ahead.
    ahead = (datetime.now(settings.tz).date() + timedelta(days=7)).isoformat()
    later = {"Projects/Later.md": f"- [ ] Order seeds due: {ahead}\n"}
    fake.shared_pages["family"] = {**FAMILY, **later}
    await chat.handle(msg("reminders"), gw, llm, settings, store)
    reply = await chat.handle(msg("cancel reminder 1"), gw, llm, settings, store)
    assert "only read" in reply


def test_shared_due_setting_is_checked():
    import pytest
    with pytest.raises(ValueError):
        _choice("sometimes", {"all", "off"})


async def test_commented_list_joins_the_brief_only_when_relevant(fake, gw, llm, settings,
                                                                 store):
    fake.shared_pages["family"] = FAMILY
    fake.llm_replies = ['{"relevant": false}']
    facts = await gather(gw, llm, settings, store, NOW.date(), with_documents=True)
    assert facts.checklists == []
    asked = len(fake.llm_calls)
    assert "mid-January" in fake.llm_calls[-1]["messages"][1]["content"]
    # Same note, same day: decided once.
    await gather(gw, llm, settings, store, NOW.date(), with_documents=True)
    assert not any("mid-January" in c["messages"][1]["content"]
                   for c in fake.llm_calls[asked:])
    later = date(2027, 1, 15)
    fake.llm_replies = ['{"relevant": true}']
    facts = await gather(gw, llm, settings, store, later, with_documents=True)
    text = render(facts, settings.tz)
    assert "Checklist family:Lists/Ski (relevant now: relevant from mid-January)" in text
    assert "- Wax the skis" in text and "Pack passports" not in text


async def test_question_sees_the_note(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    await chat.handle(msg("Brain, what do we need for skiing?"), gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    assert ("Wax the skis (family:Lists/Ski) [assigned to: nobody] "
            "[note on the list: relevant from mid-January]") in prompt
