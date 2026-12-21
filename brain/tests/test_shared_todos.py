from dataclasses import replace
from datetime import datetime, time
from zoneinfo import ZoneInfo

from brain.settings import _choice
from homebrain_contracts import InboundMessage

from brain import chat, reminders, shared_todos

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))
FAMILY = {
    "Lists/Trip.md": "- [ ] Pack passports\n- [x] Book hotel\n",
    "Projects/Garden.md": "- [ ] Prune roses due: 2026-12-21\n- [ ] Buy seeds\n",
    "Old/2019.md": "- [ ] Forgotten thing\n",
}


def msg(text):
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=True)


async def test_lists_only_named_pages_but_due_items_from_anywhere(fake, gw, settings):
    fake.shared_pages["family"] = FAMILY
    settings = replace(settings, shared_todo_pages=["family:Lists/"])
    listed, due = await shared_todos.collect(gw, settings)
    assert [t.text for t in listed] == ["Pack passports"]
    assert [t.text for t in due] == ["Prune roses"]
    assert due[0].page == "family:Projects/Garden.md"


async def test_nothing_listed_by_default(fake, gw, settings):
    fake.shared_pages["family"] = FAMILY
    listed, due = await shared_todos.collect(gw, settings)
    assert listed == [] and len(due) == 1
    _, due = await shared_todos.collect(gw, replace(settings, shared_due="off"))
    assert due == []


async def test_todos_command_names_the_shared_page(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    settings = replace(settings, shared_todo_pages=["Lists/"])
    reply = await chat.handle(msg("todos"), gw, llm, settings, store)
    assert "Pack passports (family:Lists/Trip)" in reply
    assert "Forgotten" not in reply


async def test_shared_due_items_are_pinged_but_not_cancelled(fake, gw, llm, settings, store):
    fake.shared_pages["family"] = FAMILY
    settings = replace(settings, reminder_time=time(9, 45))
    assert await reminders.send_due(gw, settings, store, NOW) == 1
    assert fake.sent == ["⏰ Reminder: Prune roses"]
    await chat.handle(msg("reminders"), gw, llm, settings, store)
    reply = await chat.handle(msg("cancel reminder 1"), gw, llm, settings, store)
    assert "only read" in reply


def test_shared_due_setting_is_checked():
    import pytest
    with pytest.raises(ValueError):
        _choice("sometimes", {"all", "listed", "off"})
