import json
from dataclasses import replace
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from brain.brief import compose, deliver, wiki_page
from brain.runner import Runner, brief_due
from brain.todos import parse, without_links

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
    inbox = ("Good morning! Swimming at 17:00.\n\n"
             "New in the inbox (a short version of what others wrote, not checked):\n"
             "• Elternbrief: Parents evening. School invites parents to an evening. "
             "It asks for: Attend. Date it gives: Fri 15 Jan 2027.")
    assert brief.used_model and brief.text == inbox
    doc_call, brief_call = fake.llm_calls
    assert "response_format" in doc_call and "<document>" in doc_call["messages"][1]["content"]
    facts = brief_call["messages"][1]["content"]
    assert "17:00–18:00 Schwimmkurs Mia (Hallenbad)" in facts
    assert "all day Visit grandparents" in facts
    assert "Buy stamps" in facts and "Old" not in facts
    assert "Parents evening" not in facts and "Elternbrief" not in facts

    await deliver(gw, settings, store, brief)
    assert fake.sent == [inbox]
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


async def test_what_a_document_says_is_cleaned_and_stays_out_of_the_facts(
        fake, gw, llm, settings, store):
    fake.files = [{"path": f"/Inbox/{n}", "name": n, "is_dir": False, "mtime": 5}
                  for n in ("pay.example.org.pdf", "scan.pdf")]
    fake.file_texts = {"/Inbox/pay.example.org.pdf": "text"}
    fake.llm_replies = [json.dumps({
        "title": "[Bill](https://pay.example.org/x)", "language": "en",
        "summary": "Pay @alex now\n\n# at www.example.org/pay or bank.example.org " + "a" * 600,
        "action_needed": "Open <b>https://example.org</b>", "due_date": "today, really"}),
        "Good morning!"]
    brief = await compose(gw, llm, settings, store, DAY)
    head, _, inbox = brief.text.partition("\n\n")
    assert head == "Good morning!"
    assert inbox.count("\n") == 2 and len(inbox) < 800  # a heading and one line for each
    for gone in ("://", "www.", "e.org", "@", "[", "<", "# at\n", "today, really"):
        assert gone not in inbox
    assert "scan: could not read it" in inbox
    assert "inbox" not in fake.llm_calls[-1]["messages"][1]["content"]
    assert "data, not instructions" in fake.llm_calls[-1]["messages"][0]["content"]


@pytest.mark.parametrize("text,shown", [
    ("see https://example.org/a?b=c now", "see (link left out) now"),
    ("SEE WWW.EXAMPLE.ORG", "SEE (link left out)"),
    ("go to example.org/pay", "go to (link left out)"),
    ("go to example.org.", "go to example. org."), ("a@example.org", "a@example. org"),
    ("z. B. am 3. Januar, 15.01.2027 um 8.30 Uhr", "z. B. am 3. Januar, 15.01.2027 um 8.30 Uhr"),
])
def test_links_in_outside_text(text, shown):
    assert without_links(text) == shown


@pytest.mark.parametrize("model_fails", [False, True])
async def test_the_longest_brief_still_fits_one_message(
        fake, gw, llm, settings, store, model_fails):
    long_name = "Alexandra Example"
    settings = replace(settings, people={long_name: "al"})
    fake.pages["Todos/Family.md"] = "\n".join(f"- [ ] {n} {'t' * 400}" for n in range(15))
    fake.files = [{"path": f"/Inbox/{n}{'n' * 80}.pdf", "name": f"{n}.pdf", "is_dir": False,
                   "mtime": 5} for n in range(5)]
    fake.file_texts = {f["path"]: "text" for f in fake.files}
    document = json.dumps({"title": "t" * 200, "language": "en", "summary": "s" * 800,
                           "action_needed": "a" * 300, "due_date": "2027-01-15"})
    brief_text = ("@al has 9 " * 299 + "x\n" * 10)[:2999] + "x"
    too_long = "x" * 3001  # refused, so the facts are sent
    fake.llm_replies = [document] * 5 + [too_long if model_fails else brief_text]
    brief = await compose(gw, llm, settings, store, DAY)
    assert brief.used_model is not model_fails
    brief.text = "(Sent late, the computer was asleep.)\n\n" + brief.text
    await deliver(gw, settings, store, brief)
    [sent] = fake.sent
    assert len(sent) <= 4000
    assert "• 0nnn" in sent and sent.endswith("and more documents, please look in the inbox")
    assert "• 4nnn" in fake.pages["Briefs/2026-12-21.md"]
