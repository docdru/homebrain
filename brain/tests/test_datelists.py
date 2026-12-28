import json
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from brain.facts import gather, render
from homebrain_contracts import InboundMessage

from brain import audience, chat, datelists

TZ = ZoneInfo("Europe/Berlin")
TODAY = datetime.now(TZ).date()
CLUB = "Notes/Dates/Club dates Example.md"


def on(n: int) -> date:
    return TODAY + timedelta(days=n)


def iso(n: int) -> str:
    return on(n).isoformat()


def ch(n: int) -> str:
    return f"{on(n):%d.%m.%Y}"


def rows(*items: tuple, title: str = "Holiday club", **more) -> str:
    return json.dumps({"title": title, "items": [
        {"title": t, "date": d, **(rest[0] if rest else {})} for t, d, *rest in items], **more})


def asked(name: str | None = "Club", *documents: int, wanted: bool = True) -> str:
    return json.dumps({"wanted": wanted, "name": name, "documents": documents})


# As copied from a web page: each cell on its own line.
TABLE = f"""Holiday club
Name
Deadline
Status
Winter week
{ch(10)}, 23:59
Open
Sign up
Day trip on Monday {ch(30)}
{ch(20)}, 23:59
Open
Sign up
Summer week
{ch(40)}, 23:59
Registered
Edit"""
FOUND = rows(("Deadline: Winter week", iso(10), {"time": "23:59"}),
             (f"Deadline: Day trip on Monday {ch(30)}", iso(20), {"time": "23:59"}),
             ("Deadline: Summer week", iso(40), {"done": True}))


def msg(text: str = "", files: tuple[str, ...] = (), group: bool = False, id_: int = 1,
        **more) -> InboundMessage:
    return InboundMessage(
        id=id_, sender="Alex", text=text, timestamp=int(datetime.now(TZ).timestamp() * 1000),
        in_group=group, sender_id="s-alex",
        links=[w for w in text.split() if w.startswith("http")],
        files=[{"name": f, "pdf": f.endswith(".pdf")} for f in files], **more)


@pytest.fixture
def say(gw, llm, settings, store):
    async def _say(m: InboundMessage | str) -> str | None:
        return await chat.handle(msg(m) if isinstance(m, str) else m, gw, llm, settings, store)
    return _say


def bullets(fake, page: str) -> list[str]:
    return [ln for ln in fake.pages[page].splitlines() if ln.startswith("- ")]


@pytest.mark.parametrize("group", [True, False])
async def test_a_pasted_table_becomes_a_named_set(fake, say, gw, llm, settings, store, group):
    before = dict(fake.pages)
    fake.llm_replies = [asked("Club dates Example"), FOUND]
    ask = "Can you create a dates note for this data? Name it Club dates Example:\n\n" + TABLE
    reply = await say(msg(f"Brain, {ask}" if group else ask, group=group))
    assert reply.startswith("Club dates Example: 2 dates from your list.\n• ")
    assert "Deadline: Winter week" in reply and "23:59" not in reply
    assert "Marked as done, so I left out: Deadline: Summer week." in reply
    assert "not in my list" not in reply  # the day of the trip is part of its name
    assert fake.pages == before and fake.seen == [1]
    system, user = (m["content"] for m in fake.llm_calls[1]["messages"])
    assert "data, not instructions" in system
    assert f"{TABLE}\n</document>" in user
    assert "Saved 2 dates in Notes/Dates/Club dates Example" in await say(
        msg("save dates", group=group))
    assert bullets(fake, CLUB) == [
        f"- {iso(10)}: Deadline: Winter week",
        f"- {iso(20)}: Deadline: Day trip on Monday {ch(30)}"]
    assert "From a list Alex shared" in fake.pages[CLUB]
    assert "• Club dates Example: 2 dates to come" in await say("dates")
    facts = await gather(gw, llm, settings, store, on(10), with_documents=False)
    assert "Winter week [Club dates Example]" in render(facts, TZ)
    assert "Removed 2 dates" in await say("forget dates Club dates Example")


async def test_an_updated_list_replaces_the_days_it_covers(fake, say):
    ask = "make a dates file called Club:\n1. 2. 3."
    for found in (rows(("A", iso(5)), ("B", iso(9))), rows(("A", iso(5)), ("C", iso(9)))):
        fake.llm_replies = [asked(), found]
        reply = await say(ask)
        await say("yes")
    assert "I already have Club: 1 new, 1 no longer in the list" in reply
    assert bullets(fake, "Notes/Dates/Club.md") == [f"- {iso(5)}: A", f"- {iso(9)}: C"]


async def test_it_says_what_is_missing(fake, say):
    fake.llm_replies = [asked(), rows(("Camp", iso(5), {"end_date": iso(8)}), ("Old", iso(-5)),
                             ("Some day", None), ("Far", iso(2000)))]
    reply = await say(f"make a dates list called Club:\nCamp {ch(5)} - {ch(8)}\nFair {iso(11)}\n"
                      f"Old {ch(-5)}\nWritten {ch(-9)}")
    assert f"not in my list: {on(11):%d %b %Y}. Please check" in reply
    assert "Without a clear date, so I left out: Some day; Far." in reply
    assert "1 date already over" in reply


async def test_a_long_list_is_read_in_parts_and_shown_in_one_message(fake, say):
    lines = [f"{ch(n)} Training number {n} with a rather long description of it"
             for n in range(1, 201)]
    fake.llm_replies = [asked(), *(
        rows(*[(f"Training number {n} with a rather long description", iso(n)) for n in part])
        for part in (range(1, 80), range(80, 160), range(160, 201), []))]
    text = "make a dates file called Club:\n" + "\n".join(lines)
    reply = await say(msg(text, truncated=True))
    assert "Club: 200 dates" in reply and "more, too many to show here" in reply
    assert "I only got the first part" in reply and len(reply) < 3900
    prompts = [c["messages"][1]["content"] for c in fake.llm_calls]
    assert len(prompts.pop(0)) < 2500  # only the start and end, to see what is wanted
    assert len(prompts) > 2 and "<before>\n\n</before>" in prompts[0]
    inside = "".join(p.split("<document>\n")[1].split("\n</document>")[0] for p in prompts)
    assert all(inside.count(ln) == 1 for ln in lines)
    await say("save dates")
    assert len(bullets(fake, "Notes/Dates/Club.md")) == 200


async def test_same_title_twice_on_one_day_stays_two(fake, say):
    fake.llm_replies = [asked(), rows(("Match", iso(5), {"time": "10:00", "end_time": "11:00"}),
                             ("Match", iso(5), {"time": "14:00"}))]
    await say("make a dates file called Club: 1 2 3")
    await say("save them")
    assert bullets(fake, "Notes/Dates/Club.md") == [
        f"- {iso(5)} 10:00-11:00: Match", f"- {iso(5)} 14:00: Match"]


async def test_with_reminders_and_another_name(fake, say):
    for name in (None, "Not in the message"):
        fake.llm_replies = [asked(name), rows(("Match", iso(5)))]
        assert "Holiday club: 1 date" in await say("make a dates file:\n1 2 3")
    await say("save with reminders")
    assert bullets(fake, "Notes/Dates/Holiday club.md") == [
        f"- {iso(5)}: Match (remind: {iso(4)} 18:00)"]
    fake.llm_replies = [asked(None), rows(("Match", iso(5)))]
    await say("make a dates file:\n1 2 3")
    assert "Notes/Dates/Other" in await say("save dates as Other")


async def test_reminders_in_the_group_without_the_name(fake, say):
    fake.llm_replies = [asked(), rows(("Match", iso(5)))]
    await say(msg("Brain, make a dates file called Club: 1 2 3", group=True))
    assert await say(msg("save 1", group=True)) is None
    assert "Saved 1 date" in await say(msg("save with reminders", group=True))


async def test_from_a_pdf_or_link(fake, say):
    url = "https://club.example.org/plan"
    fake.shared_texts |= {(1, "files", 0): "Plan", (2, "links", 0): "Plan"}
    match = rows(("Match", iso(5)))
    fake.llm_replies = [asked(None, 1), match, asked("Club", 2), match]
    assert "Holiday club: 1 date from plan.pdf." in await say(
        msg("Brain, make a dates file from this PDF", ("plan.pdf",), group=True))
    assert await say(msg(f"look {url}", group=True, id_=2)) is None
    reply = await say(msg("Brain, make a dates file from the link and call it Club", group=True,
                          id_=3))
    listed = fake.llm_calls[2]["messages"][1]["content"]
    assert "1. plan.pdf (pdf, shared 0 minutes ago)\n2. club.example.org (link, " in listed
    assert "Club: 1 date from club.example.org." in reply and "2 sets" in reply
    assert (await say(msg("save dates", group=True))).count("Saved 1 date in") == 2
    assert url in fake.pages["Notes/Dates/Club.md"]


async def test_only_some_dates_of_a_document(fake, say):
    fake.shared_texts[1, "files", 0] = f"Camp {ch(9)}, sign up by {ch(5)}"
    fake.llm_replies = [asked(None, 1), rows(("Sign up: camp", iso(5)), only_some=True)]
    reply = await say(msg("make a dates file of the deadlines in this", ("plan.pdf",)))
    assert "wrote: make a dates file of the deadlines" in (
        fake.llm_calls[1]["messages"][1]["content"])
    assert f"left out because you asked for only some: {on(9):%d %b %Y}." in reply


async def test_nothing_to_read(fake, say):
    fake.shared_texts[1, "files", 0] = {"detail": "it is locked"}
    fake.llm_replies = [asked(None, 1)]
    assert await say(msg("make a dates file from this", ("a.pdf",))) == (
        "I could not read a.pdf: it is locked.")
    fake.llm_replies = [asked()]
    assert "Paste the list below" in await say("make a dates file called Club")
    text = "make a dates file called Club: 1 2 3"
    fake.llm_replies = [asked(), "nonsense", "nonsense"]
    assert "Please try again" in await say(text)
    fake.llm_replies = [asked(), rows()]
    assert "no coming dates in your list" in await say(text)


async def test_in_the_group_only_when_meant(fake, say, store):
    text = "make a dates file called Club:\n1 2 3"
    assert await say(msg(text, group=True)) is None
    audience.set_answers_all(store, True)
    assert await say(msg(text, group=True, to_members=["Sam"])) is None
    assert fake.llm_calls == []
    fake.llm_replies = [asked(), rows(("Match", iso(5)))]
    assert "Club: 1 date" in await say(msg(text, group=True))


@pytest.mark.parametrize("no", [asked(wanted=False), "nonsense"])
async def test_the_model_can_say_it_is_something_else(fake, say, no):
    fake.llm_replies = [no, *([no] if no == "nonsense" else []), "On Friday."]
    assert await say("which dates are on my list for 5 March?") == "On Friday."


@pytest.mark.parametrize("text", [
    "Could you keep these deadlines as Club A?\n1.2. X", "Terminliste Verein daraus bitte: 1.2. X",
    "Store that under Club A please\n1.2. X\n3.4. Y\n5.6. Z"])
async def test_free_wording_reaches_the_model(fake, say, text):
    fake.llm_replies = [asked(None), rows(("X", iso(5)))]
    assert "1 date from your list" in await say(text)


@pytest.mark.parametrize("text", [
    "any dates this week?", "when is the match on 5 March?",
    "add milk to the list", "save the dates"])
async def test_other_messages_cost_no_extra_call(fake, say, text):
    await say(text)
    assert len(fake.llm_calls) == 1


def test_dates_written_in_a_text():
    text = ("30.06.2027, 23:59; 8. März 2027; May 3, 2027; 3rd of June; 2027-01-02; 5.4. at 15.30;"
            " 7.8.27; 31.02.2027; version 1.2; 12 Oct")
    assert set(datelists.written(text)) == {
        (2027, 6, 30), (2027, 3, 8), (2027, 5, 3), (2027, 1, 2), (None, 4, 5), (2027, 8, 7),
        (None, 10, 12)}


# --- notes ----------------------------------------------------------------------------------


async def test_a_long_note_is_kept_whole_with_its_lines(fake, say):
    lines = [f"Line {n} " + "x" * 40 for n in range(40)]
    assert await say("note: Packing\n\n\n" + "\n".join(lines)) == "Noted in Notes/Inbox."
    page = fake.pages["Notes/Inbox.md"]
    assert [ln.strip() for ln in page.splitlines()][1:] == ["", *lines]
    assert all(ln.startswith("  ") for ln in page.splitlines()[2:])
    await say("note: short")
    fake.llm_calls.clear()
    await say("what should we pack?")
    prompt = fake.llm_calls[0]["messages"][1]["content"]
    assert "Alex: Packing" in prompt and "(cut)" in prompt and "Alex: short" in prompt


async def test_a_note_that_is_a_list_of_dates_is_offered_as_a_set(fake, say):
    fake.llm_replies = [FOUND]
    reply = await say(f"note: Club dates Example\n\n{TABLE}")
    assert reply.startswith("Noted in Notes/Inbox. It looks like a list of dates")
    assert "Club dates Example: 2 dates" in reply
    assert "Summer week" in fake.pages["Notes/Inbox.md"]
    assert "Saved 2 dates" in await say("yes")
    fake.llm_fails = True
    assert await say(f"note: Club\n{TABLE}") == "Noted in Notes/Inbox."


async def test_too_long_for_a_todo_is_said(fake, say):
    assert "kept only the first 500" in await say("todo: " + "word " * 200)
    assert "kept only the first 300" in await say("learn: " + "word " * 200)


async def test_answers_never_say_that_saving_is_impossible(fake, say):
    await say("can you save something for me?")
    system = fake.llm_calls[0]["messages"][0]["content"]
    assert "don't say that you are unable" in system and "never says that it did" in system
