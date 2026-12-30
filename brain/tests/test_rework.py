"""Merging sets and changing their entries as the family says, with a proposal from the model."""

import json

import pytest
from test_dates import day, msg, say  # noqa: F401 - say is a fixture
from test_wishes import TODOS, wants

from brain import dates, rework

CAMP, SCHOOL = "Notes/Dates/Camp.md", "Notes/Dates/School dates.md"


@pytest.fixture(autouse=True)
def two_sets(fake):
    fake.pages[CAMP] = (f"---\ntype: dates\n---\n\n# Camp\n\n- {day(-3)}: Old one\n"
                        f"- {day(10)}: Deadline: week 1\n  Bring the form.\n"
                        f"- {day(20)}: ⏳ Deadline: week 2 (remind: {day(19)} 18:00)\n"
                        f"- {day(30)}: Party\n")
    fake.pages[SCHOOL] = (f"---\ntype: dates\n---\n\n# School dates\n\nAsk Sam.\n\n"
                          f"- {day(10)}: Deadline: day care\n  At the office.\n"
                          f"- {day(20)}: 💡 Deadline: trip\n- {day(40)}: ☑ Deadline: choir\n"
                          f"- {day(40)}: Fair\n")
    fake.pages[TODOS] = "# Todos\n"


@pytest.fixture
def ask(fake, say):  # noqa: F811
    """The message, the sets it names, and the proposal: (parts of old texts, new text, more)."""
    async def _ask(text: str, *sets: str, new=(), out=(), do="merge_sets", also=(), **more) -> str:
        def numbers(user: str, parts) -> list[int]:
            rows = user.split("<list>\n")[1].split("\n</list>")[0].split("\n")
            return [next(int(r.split(".")[0]) for r in rows if p in r) for p in parts]

        def plan(user: str) -> str:
            return json.dumps({"entries": [
                {"old": numbers(user, parts), "text": t, **(rest[0] if rest else {})}
                for parts, t, *rest in new], "leave_out": numbers(user, out), **more})
        fake.understood = [wants((do, text), *also)]
        fake.llm_replies = [lambda user: json.dumps({"numbers": numbers(user, sets)}), plan]
        return await say(text)
    return _ask


JOIN = [(["week 1", "day care"], "Deadline: week 1; day care"),
        (["week 2", "trip"], "Deadline: week 2; trip")]


async def test_merging_and_joining_the_same_dates(fake, say, ask):  # noqa: F811
    before = dict(fake.pages)
    reply = await ask("Merge Camp, School dates. Merge entries with the same date by joining the "
                      "description", "Camp", "School dates", new=JOIN,
                      also=[("answer", "Merge entries with the same date")])
    assert "Together that is 8 dates in School dates" in reply
    assert "leaves 6 dates" in reply and "Deadline: week 1; day care" in reply
    assert "instead of" not in reply  # the new line has all of the old ones
    assert "I keep both" not in reply and "different kinds" in reply
    assert len(fake.llm_calls) == 2 and fake.pages == before  # no answer step for the second part
    assert "now has 6 dates" in await say("yes")
    page = fake.pages[SCHOOL]
    assert f"- {day(10)}: Deadline: week 1; day care\n" in page
    assert "  Bring the form.\n" in page and "  At the office.\n" in page and "Ask Sam." in page
    assert f"- {day(20)}: ⏳ Deadline: week 2; trip (remind: {day(19)} 18:00)" in page
    assert f"- {day(-3)}: Old one" in page and "Party" in page
    await say("undo")
    assert fake.pages == before


async def test_other_words_are_shown_beside_the_old_ones(fake, say, ask):  # noqa: F811
    reply = await ask("in Camp, call the first one Camp", "Camp", do="rework_set",
                      new=[(["week 1"], "Camp [x](http://example.org)")], out=["Party"])
    assert "instead of:" in reply and "Deadline: week 1" in reply
    assert "Left out:" in reply and "Party" in reply and "from 4 dates to 3" in reply
    await say("yes")
    page = fake.pages[CAMP]
    assert "week 1" not in page and "Party" not in page and "Bring the form." in page
    assert "[x]" not in page
    await say("undo")
    assert "week 1" in fake.pages[CAMP]


async def test_a_merge_alone_keeps_everything(fake, say, ask):  # noqa: F811
    reply = await ask("merge Camp with School dates", "Camp", "School dates")
    assert "I keep both" in reply and "join the entries on the same date" in reply
    await say("yes")
    assert "Deadline: day care" in fake.pages[SCHOOL] and "Deadline: week 1" in fake.pages[SCHOOL]


@pytest.mark.parametrize("answer", [
    {"entries": [{"old": [], "text": "Made up"}]},
    {"entries": [{"old": [99], "text": "Made up"}]},
    {"entries": [{"old": [1], "text": "Made up", "date": "2031-01-01"}]},
    {"entries": [], "leave_out": [99]}])
async def test_code_uses_nothing_made_up(fake, say, answer):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("rework_set", "tidy up Camp"))]
    fake.llm_replies = ['{"numbers": [1]}', json.dumps(answer)]
    reply = await say("tidy up Camp")
    assert "nothing to change" in reply and rework.PART in reply and "Made up" not in reply
    await say("yes")
    assert fake.pages == before


async def test_an_entry_is_used_only_once(fake, say, ask):  # noqa: F811
    reply = await ask("tidy up", "Camp", do="rework_set", out=["week 1"],
                      new=[(["week 1"], "First"), (["week 1", "Party"], "Second")])
    assert "First" in reply and "Second" not in reply and rework.PART in reply
    await say("yes")
    assert "First" in fake.pages[CAMP] and "Party" in fake.pages[CAMP]


async def test_what_is_on_the_todo_list_stays_apart(fake, ask):
    reply = await ask("one entry a day in School dates", "School dates", do="rework_set",
                      new=[(["choir", "Fair"], "Choir; fair")])
    assert "only some of them are on the todo list" in reply and "nothing to change" in reply


async def test_a_moved_entry_takes_its_reminder_along(fake, say, ask):  # noqa: F811
    reply = await ask("week 2 is a day later", "Camp", do="rework_set",
                      new=[(["week 2"], "", {"date": day(21)})])
    assert "instead of:" in reply
    await say("yes")
    assert f"- {day(21)}: ⏳ Deadline: week 2 (remind: {day(20)} 18:00)" in fake.pages[CAMP]


async def test_what_does_not_fit_stays_and_is_said(fake, say, ask):  # noqa: F811
    fake.pages[CAMP] += "".join(f"- {day(50 + i)}: Number {i}: {'long ' * 18}\n"
                                for i in range(30))
    reply = await ask("shorten them", "Camp", do="rework_set",
                      new=[([f"Number {i}:"], f"Short {i}") for i in range(30)])
    shown = reply.count("instead of:")
    assert 3 < shown < 30 and f"{30 - shown} more changes do not fit" in reply
    await say("yes")
    assert fake.pages[CAMP].count("Short ") == shown
    assert fake.pages[CAMP].count("Number ") == 30 - shown


async def test_a_merge_goes_on_without_a_proposal(fake, say):  # noqa: F811
    fake.understood = [wants(("merge_sets", "merge them"))]
    fake.llm_replies = ['{"numbers": [1, 2]}', "no", "no"]
    reply = await say("merge Camp and School dates, one entry a day")
    assert rework.NOT_WORKED_OUT in reply and "Shall I?" in reply
    await say("yes")
    assert "Deadline: week 1" in fake.pages[SCHOOL]


async def test_the_short_command_with_more_to_say(fake, say):  # noqa: F811
    fake.llm_replies = ['{"numbers": [1, 2]}', '{"entries": [{"old": [1, 2], "text": "Both"}]}']
    reply = await say("merge dates Camp into School dates and join the same date")
    assert "Deadline: day care; week 1" in reply and "instead of:" not in reply
    assert "now has 7 dates" in await say("yes")


async def test_which_set_is_meant(fake, say):  # noqa: F811
    fake.understood = [wants(("rework_set", "join them"))]
    fake.llm_replies = ['{"numbers": []}']
    assert "Which set do you mean?" in await say("join the same dates")
    fake.understood = [wants(("merge_sets", "join them"))]
    fake.llm_replies = ['{"numbers": [1]}']
    assert "change the entries in Camp" in await say("merge Camp")


@pytest.mark.parametrize("more", [
    " and shorten their names", " and leave out the concerts", ", without the concerts",
    ". Leave out the party", " und kürze die Namen"])
async def test_the_short_command_with_any_other_wish(fake, say, more):  # noqa: F811
    fake.llm_replies = ['{"numbers": [1, 2]}',
                        '{"entries": [{"old": [1], "text": "Short"}], "reword": true}']
    assert "Short" in await say(f"merge dates Camp into School dates{more}")


@pytest.mark.parametrize(("text", "answer"), [
    ("merge dates Camp into School dates", "Shall I?"),
    ("merge dates Camp into Schol dates and shorten them", "no saved dates called"),
    ("merge dates Camp into School dates 2031", "no saved dates called")])
async def test_the_short_command_alone_needs_no_model(fake, say, text, answer):  # noqa: F811
    assert answer in await say(text) and not fake.llm_calls


async def test_a_moved_entry_gets_no_reminder_in_the_past(fake, say, ask):  # noqa: F811
    await ask("week 2 is today", "Camp", do="rework_set",
              new=[(["week 2"], "", {"date": str(day(0))})])
    await say("yes")
    assert f"- {day(0)}: ⏳ Deadline: week 2\n" in fake.pages[CAMP]


@pytest.mark.parametrize("end", ["", "?"])
@pytest.mark.parametrize(("words", "answered"), [
    ("join the same dates", False), ("can you join the same dates?", False),
    ("Bitte fass sie zusammen", False), ("when is the party", True), ("", True),
    ("tell me when the party is", True), ("tell me the date of the party", True),
    ("the date of the party please", True), ("is the party in there", True),
    ("sag mir das Datum vom Fest", True)])
async def test_only_a_question_of_its_own_is_answered(fake, ask, end, words, answered):
    await ask(f"In Camp, can you join the same dates{end}", "Camp", do="rework_set",
              new=[(["week 1"], "First")], also=[("answer", words)])
    assert (len(fake.llm_calls) > 2) is answered


async def test_indented_dates_are_entries_and_not_notes(fake, say, ask):  # noqa: F811
    """A wiki editor can leave dates indented below another one."""
    fake.pages[CAMP] = (f"---\ntype: dates\n---\n\n# Camp\n\n- {day(10)}: Deadline: day club\n"
                        f"  Form at the desk.\n  - {day(20)}: Deadline: Monday club\n"
                        f"    Ring twice.\n  - {day(30)}: Deadline: choir (class 1)\n")
    fake.pages[SCHOOL] = (f"---\ntype: dates\n---\n\n# School dates\n\n- {day(10)}: Deadline: "
                          f"week 1 (Pirates)\n  - {day(10)}: Deadline: week 2 (Space)\n"
                          f"- {day(20)}: Deadline: training\n")
    before = dict(fake.pages)
    reply = await ask("Merge Camp into School dates, join the same dates", "Camp", "School dates",
                      new=[(["week 1", "week 2", "day club"], "Deadline: week 1; 2; day club"),
                           (["Monday", "training"], "Deadline: Monday club; training")])
    assert "Together that is 6 dates" in reply and "leaves 3 dates" in reply
    assert "instead of" not in reply
    await say("yes")
    assert fake.pages[SCHOOL].split("# School dates\n\n")[1] == (
        f"- {day(10)}: Deadline: day club; week 1 (Pirates); week 2 (Space)\n"
        f"  Form at the desk.\n"
        f"- {day(20)}: Deadline: Monday club; training\n  Ring twice.\n"
        f"- {day(30)}: Deadline: choir (class 1)\n")
    assert "Deadline" not in fake.pages[CAMP]
    await say("undo")
    assert fake.pages == before


async def test_other_texts_only_if_they_ask(fake, ask):
    new = [(["choir", "Fair"], "Choir")]
    fake.pages[SCHOOL] = fake.pages[SCHOOL].replace("☑ ", "")
    reply = await ask("one entry a day", "School dates", do="rework_set", new=new)
    assert "Deadline: choir; Fair" in reply and "instead of" not in reply
    reply = await ask("one entry a day, only the choir", "School dates", do="rework_set", new=new,
                      reword=True)
    assert ": Choir\n  instead of:" in reply


async def test_a_long_merge_is_done_in_one_go(fake, say, ask):  # noqa: F811
    for page, name in ((CAMP, "Camp"), (SCHOOL, "School")):
        fake.pages[page] = "# X\n\n" + "".join(
            f"- {day(50 + i)}: {name} {i}: {'long ' * 10}end\n" for i in range(30))
    reply = await ask("Merge Camp into School dates, join the same dates", "Camp", "School dates",
                      new=[([f"Camp {i}:", f"School {i}:"], "") for i in range(30)])
    assert "leaves 30 dates" in reply and "every word kept" in reply and "not fit" not in reply
    await say("yes")
    page = fake.pages[SCHOOL]
    assert page.count("\n- ") == 30 and page.count("Camp ") == page.count("School ") == 30


async def test_a_note_of_a_group_is_no_date(fake):
    text = f"- School\n  - {day(1)}: A\n    note\n- {day(2)}: B\n    - {day(3)}: C\n      note\n"
    assert dates.flat(text) == (f"- School\n  - {day(1)}: A\n    note\n- {day(2)}: B\n"
                                f"- {day(3)}: C\n  note\n")


@pytest.mark.parametrize("indent", [" ", "  ", "\t"])
async def test_a_page_with_all_dates_indented_looks_flat_and_is(fake, say, ask, indent):  # noqa: F811
    """In the wiki nobody sees that every line is indented."""
    for page in (CAMP, SCHOOL):
        rows = fake.pages[page].split("\n")
        fake.pages[page] = "\n".join(indent + r if r[:1] in {"-", " "} and r != "---" else r
                                     for r in rows)
    before = dict(fake.pages)
    reply = await ask("Merge Camp into School dates, join the same dates", "Camp", "School dates",
                      new=JOIN)
    assert "leaves 6 dates" in reply
    await say("yes")
    page = fake.pages[SCHOOL]
    assert page.count("\n- ") == 6 and page.count("week 1") == page.count("week 2") == 1
    assert "\n  Bring the form.\n" in page and "\n  At the office.\n" in page
    assert f"{indent}- " not in page
    await say("undo")
    assert fake.pages == before


def test_a_date_added_to_an_indented_page_is_not_a_parent():
    text = f"# S\n\n  - {day(1)}: A\n    note\n  - {day(3)}: C\n"
    new = dates.parse_line(f"- {day(2)}: B", "")
    assert dates._adding(text, [new], dates.exactly).text == (
        f"# S\n\n- {day(1)}: A\n  note\n- {day(2)}: B\n- {day(3)}: C\n")


async def test_a_merge_changes_no_text_unasked(fake, say, ask):  # noqa: F811
    reply = await ask("merge Camp with School dates", "Camp", "School dates",
                      new=[(["Party"], "Big party")])
    assert "Big party" not in reply and "I keep the texts" in reply and "8 dates" in reply
    reply = await ask("merge Camp with School dates, and call the party Big party", "Camp",
                      "School dates", new=[(["Party"], "Big party")], reword=True)
    assert "Big party" in reply
