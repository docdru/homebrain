from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from brain.brief import compose, deliver, wiki_page
from brain.runner import Runner, brief_due
from brain.todos import parse

TZ = ZoneInfo("Europe/Berlin")
DAY = date(2026, 12, 21)

EVENTS = [
    {"calendar": "family", "uid": "a", "title": "Schwimmkurs Mia",
     "start": "2026-12-21T17:00:00+01:00", "end": "2026-12-21T18:00:00+01:00",
     "location": "Hallenbad"},
    {"calendar": "family", "uid": "b", "title": "Visit grandparents", "start": "2026-12-22",
     "end": "2026-12-24", "all_day": True},
]

DOC_JSON = ('{"title": "Parents evening", "language": "de", "summary": "School invites '
            'parents to an evening.", "action_needed": "Attend", "due_date": "2027-01-15"}')


def test_todo_parsing_skips_code_blocks():
    md = "- [ ] a\n* [x] b\n```\n- [ ] not a task\n```\n  - [ ] nested\n- plain"
    assert [(t.text, t.done) for t in parse("p", md)] == [("a", False), ("b", True),
                                                          ("nested", False)]


@pytest.mark.parametrize("now,last,expected", [
    (time(6, 59), None, None),
    (time(7, 0), None, "send"),
    (time(11, 0), None, "send"),
    (time(12, 30), None, "skip"),
    (time(9, 0), "2026-12-21", None),
])
def test_brief_due(settings, now, last, expected):
    assert brief_due(datetime.combine(DAY, now, TZ), settings, last) == expected


async def test_brief_uses_facts_and_summarises_german_documents(fake, gw, llm, settings, store):
    fake.events = EVENTS
    fake.files = [{"path": "/Inbox/Elternbrief.txt", "name": "Elternbrief.txt",
                   "is_dir": False, "mtime": 5}]
    fake.file_texts = {"/Inbox/Elternbrief.txt": "Liebe Eltern, Elternabend am 15.01."}
    fake.llm_replies = [DOC_JSON, "Good morning! Swimming at 17:00."]
    brief = await compose(gw, llm, settings, store, DAY)
    assert brief.used_model and brief.text == "Good morning! Swimming at 17:00."
    doc_call, brief_call = fake.llm_calls
    assert "response_format" in doc_call and "<document>" in doc_call["messages"][1]["content"]
    facts = brief_call["messages"][1]["content"]
    assert "17:00–18:00 Schwimmkurs Mia (Hallenbad)" in facts
    assert "all day Visit grandparents" in facts
    assert "Buy stamps" in facts and "Old" not in facts
    assert "Parents evening" in facts and "Due: 2027-01-15" in facts

    await deliver(gw, settings, store, brief)
    assert fake.sent == ["Good morning! Swimming at 17:00."]
    page = fake.pages["Briefs/2026-12-21.md"]
    assert page.startswith("---\ntype: brief\ndate: 2026-12-21\n")
    assert "[[Todos/Family]]" in page
    assert store.file_seen("/Inbox/Elternbrief.txt", 5)


async def test_brief_falls_back_to_facts_when_the_model_fails(fake, gw, llm, settings, store):
    fake.events = EVENTS
    fake.llm_fails = True
    brief = await compose(gw, llm, settings, store, DAY)
    assert not brief.used_model
    assert "Schwimmkurs Mia" in brief.text
    assert "written_by: facts only" in wiki_page(brief, settings)


async def test_runner_sends_once_and_notes_lateness(fake, gw, settings, store):
    runner = Runner(settings, gw, store)
    fake.llm_replies = ["Morning!"]
    await runner.tick_brief(datetime.combine(DAY, time(9, 30), TZ))
    await runner.tick_brief(datetime.combine(DAY, time(9, 35), TZ))
    assert len(fake.sent) == 1 and fake.sent[0].startswith("(Sent late")


async def test_runner_handles_chat_and_moves_the_cursor(fake, gw, settings, store):
    fake.inbox = [{"id": 10, "sender": "Sam", "text": "todo: tickets", "timestamp": 0,
                   "in_group": True},
                  {"id": 11, "sender": "Sam", "text": "nice weather", "timestamp": 0,
                   "in_group": True}]
    runner = Runner(settings, gw, store)
    await runner.tick_chat()
    await runner.tick_chat()
    assert fake.sent == ["Added to Todos/Family."]
    assert store.get("inbox_after") == "11"


async def test_private_messages_get_private_answers_without_the_name(fake, gw, settings,
                                                                    store):
    fake.inbox = [{"id": 20, "sender": "Sam", "text": "todo: tickets", "timestamp": 0,
                   "in_group": False, "sender_id": "s-sam"},
                  {"id": 21, "sender": "Sam", "text": "what's on tomorrow?", "timestamp": 0,
                   "in_group": False, "sender_id": "s-sam"},
                  {"id": 22, "sender": "Sam", "text": "remind me later", "timestamp": 0,
                   "in_group": False, "sender_id": "s-sam"}]
    fake.llm_replies = ["Nothing much."]
    await Runner(settings, gw, store).tick_chat()
    assert fake.sent == []
    # "remind me later" without a colon is a question to the model, not a reminder.
    assert fake.sent_private == [("s-sam", "Added to Todos/Family."),
                                 ("s-sam", "Nothing much."), ("s-sam", "ok")]
    assert "Notes/Reminders.md" not in fake.pages
    assert "private Signal chat" in fake.llm_calls[-1]["messages"][0]["content"]
    assert "- [ ] tickets" in fake.pages["Todos/Family.md"]
