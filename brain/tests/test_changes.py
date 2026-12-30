"""Merging sets of dates, adding to one, and undoing it."""

import json
from datetime import datetime, timedelta

import pytest
from brain.dates import parse_page
from homebrain_contracts import SharedFile
from test_dates import TZ, day, ics, lines, msg, say  # noqa: F401 - say is a fixture

from brain import audience, changes, chat, dates

CLUB, SCHOOL = "Notes/Dates/Swimming.md", "Notes/Dates/School dates.md"


@pytest.fixture(autouse=True)
def two_sets(fake):
    fake.pages[CLUB] = (f'---\ntype: dates\nsource: "Swimming"\n---\n\n# Swimming\n\n'
                        "Bring a cap.\n\n"
                        f"- {day(3)}: Course\n- {day(5)}: Ski camp\n"
                        f"- {day(9)}: Fair (remind: {day(8)} 18:00)\n")
    fake.pages[SCHOOL] = (f'---\ntype: dates\nsource: "School"\n---\n\n# School dates\n\n'
                          "## Spring\n\n"
                          f"- {day(1)}: Meeting\n  Bring the form.\n\n## Summer\n\n"
                          f"- {day(5)}: Ski trip\n- {day(9)}: Fair\n  At the gym.\n\nAsk Sam.\n")


async def test_a_merge_is_shown_first_then_done_then_undone(fake, say):  # noqa: F811
    before = dict(fake.pages)
    reply = await say("merge dates swimming into “School dates” please")
    assert "School dates has 3 dates, Swimming has 3 dates. 1 is the same in both." in reply
    assert "Together that is 5 dates" in reply and '"Ski trip" and "Ski camp"' in reply
    assert "1 date gets a reminder" in reply and "Shall I?" in reply
    assert fake.pages == before
    assert "School dates now has 5 dates" in await say("yes")
    # Every line the family wrote is where it was; new ones are in between.
    assert fake.pages[SCHOOL].split("# School dates")[1] == (
        f"\n\n## Spring\n\n- {day(1)}: Meeting\n  Bring the form.\n\n## Summer\n\n"
        f"- {day(3)}: Course\n- {day(5)}: Ski camp\n- {day(5)}: Ski trip\n"
        f"- {day(9)}: Fair (remind: {day(8)} 18:00)\n  At the gym.\n\nAsk Sam.\n")
    assert 'merged: ["Swimming"]' in fake.pages[SCHOOL]
    assert lines(fake, CLUB) == [] and "source:" not in fake.pages[CLUB]
    assert "Bring a cap." in fake.pages[CLUB] and "to School dates on" in fake.pages[CLUB]
    assert "Undone" in await say("undo")
    assert fake.pages == before
    assert "nothing to undo" in await say("undo")
    assert fake.llm_calls == []


async def test_no_and_other_peoples_yes_change_nothing(fake, say):  # noqa: F811
    before = dict(fake.pages)
    await say(msg("merge dates Swimming into School dates", group=True))
    fake.llm_replies = ["Hm?"]
    assert await say(msg("Brain, yes", group=True, sender="Sam")) == "Hm?"
    assert await say(msg("yes", group=True)) is None  # not said to the brain
    assert "changed nothing" in await say(msg("Brain, no", group=True))
    assert fake.pages == before


async def test_yes_without_the_name_when_it_answers_all(fake, say, store):  # noqa: F811
    audience.set_answers_all(store, True)
    await say(msg("merge dates Swimming into School dates", group=True))
    assert "now has 5" in await say(msg("ok", group=True))


@pytest.mark.parametrize("text,expected", [
    ("merge dates Swimming into Skiing", 'called "Skiing"'),
    ("merge dates Skiing into Swimming", 'called "Skiing"'),
    ("merge dates A into B", "don't know these sets"),
    ("merge dates Swimming", "Which ones?"),
    ("merge dates Swimming into swimming", "same set twice"),
    ("Termine zusammenführen Swimming und School dates", "Shall I?"),
])
async def test_which_sets(say, text, expected):  # noqa: F811
    assert expected in await say(text)


async def test_a_name_can_have_the_word_in_it(fake, say):  # noqa: F811
    fake.pages["Notes/Dates/Back to school.md"] = f"- {day(2)}: Start\n"
    assert "Back to school has 1 date." in await say("merge dates Back to school into Swimming")


async def test_important_can_get_dates_but_is_not_emptied(fake, say):  # noqa: F811
    fake.pages["Notes/Dates/Optional.md"] = (
        f"---\ntype: dates\nbrief: no\n---\n\n- {day(4)}: Concert\n")
    assert "can't empty it" in await say("merge dates Optional into Swimming")
    assert "The brief leaves out the dates in Optional" in await say(
        "merge dates Swimming into Optional")


async def test_an_edit_in_between_stops_it(fake, say):  # noqa: F811
    await say("merge dates Swimming into School dates")
    fake.pages[SCHOOL] += "One more line.\n"
    before = dict(fake.pages)
    assert "has edited Notes/Dates/School dates" in await say("yes")
    assert fake.pages == before
    await say("merge dates Swimming into School dates")
    await say("yes")
    fake.pages[CLUB] += "A line.\n"
    after = dict(fake.pages)
    assert "edited Notes/Dates/Swimming since" in await say("undo")
    assert fake.pages == after


async def test_half_a_merge_loses_nothing(fake, say):  # noqa: F811
    before = dict(fake.pages)
    await say("merge dates Swimming into School dates")
    fake.broken_pages = {CLUB}
    assert "Only half of it worked" in await say("yes")
    assert len(lines(fake, SCHOOL)) == 5 and fake.pages[CLUB] == before[CLUB]
    fake.broken_pages = set()
    assert "Undone" in await say("undo")
    assert fake.pages == before


async def test_questions_and_copies_expire(say, store):  # noqa: F811
    now = datetime.now(TZ)
    await say("merge dates Swimming into School dates")
    assert changes.asked(store, msg(), now + timedelta(minutes=11)) is None
    changes.prune(store, now + timedelta(minutes=11))
    assert not store.keys(changes.ASKED_PREFIX)
    await say("merge dates Swimming into School dates")
    await say("yes")
    changes.prune(store, now + timedelta(minutes=29))
    assert store.keys(changes.DONE_PREFIX)
    changes.prune(store, now + timedelta(minutes=31))
    assert not store.keys(changes.DONE_PREFIX)


async def test_undo_does_not_reach_past_something_else(say):  # noqa: F811
    await say("merge dates Swimming into School dates")
    await say("yes")
    await say("note: something")
    assert "Notes/Inbox is gone again" in await say("undo")
    assert "nothing to undo" in await say("undo")


async def test_yes_is_for_the_newer_question(fake, say):  # noqa: F811
    await say("merge dates Swimming into School dates")
    fake.shared_dates[1, 0] = ics((7, "Paper"))
    await say(msg(files=("waste.ics",)))
    assert "Saved 1 date in Notes/Dates/" in await say("yes")


async def test_a_file_shared_again_only_adds_to_a_merged_set(fake, say):  # noqa: F811
    await say("merge dates Swimming into School dates")
    await say("yes")
    fake.shared_dates[1, 0] = ics((3, "Course"), (12, "Gala"), name="Swimming")
    reply = await say(msg(files=("s.ics",)))
    assert "I already have School dates: 1 new, 1 there already" in reply
    assert "Added 1 date to Notes/Dates/School dates. 1 there already." in await say("save dates")
    assert len(lines(fake, SCHOOL)) == 6 and lines(fake, CLUB) == []


@pytest.mark.parametrize("text", ["add dates to School dates", "save dates as School dates",
                                  "Termine zu School dates hinzufügen"])
async def test_new_dates_go_into_a_set_without_removing_any(fake, say, text):  # noqa: F811
    before = fake.pages[SCHOOL]
    fake.shared_dates[1, 0] = ics((0, "Start"), (9, "Fair"), (20, "End"), name="Trip")
    await say(msg(files=("trip.ics",)))
    assert "Added 2 dates" in await say(text)
    assert len(lines(fake, SCHOOL)) == 5 and "Notes/Dates/Trip.md" not in fake.pages
    assert "Undone" in await say("rückgängig")
    assert fake.pages[SCHOOL] == before


async def test_add_needs_a_set_and_dates(fake, say):  # noqa: F811
    assert "no dates from you waiting" in await say("add dates to School dates")
    fake.shared_dates[1, 0] = ics((7, "Paper"))
    await say(msg(files=("waste.ics",)))
    assert 'called "Skool". I have: ' in await say("add dates to Skool")
    assert "Added 1 date" in await say("add dates to School dates")


async def test_single_dates_never_push_out_others(fake, gw, settings):
    page = "Notes/Dates/Important.md"
    fake.pages[page] = (f"# Important\n- {day(2)} 14:00: Training (Hall A)\n"
                        f"- {day(2)} 14:00: Training (Hall B)\n")
    [new] = parse_page(page, f"- {day(2)} 14:00: Training (Hall C)\n").dates
    await dates.add("important", [new], "Alex", gw, settings, datetime.now(TZ).date())
    assert f"- {day(2)} 14:00: Training (Hall A)" in lines(fake, page)
    assert f"- {day(2)} 14:00: Training (Hall B)" in lines(fake, page)


@pytest.mark.parametrize("text,name", [
    ("save dates as well please", ""), ("save dates please", ""), ("save dates", ""),
    ("save dates as Swimming please", "Swimming"), ("Termine speichern als Bad 2027", "Bad 2027"),
])
def test_save_dates_wording(text, name):
    cmd = chat.parse(text, "Brain")
    assert cmd and (cmd.kind, cmd.text) == ("savedates", name)


@pytest.mark.parametrize("text", ["Todo - nothing today, lets relax", "Erinnerung - heute Abend",
                                  "Note - see you later", "termine zu Ostern"])
def test_a_dash_is_not_a_command_unless_said_to_the_brain(text):
    assert chat.parse(text, "Brain") is None


async def test_deadlines_from_a_letter_go_into_a_set_and_back(fake, say):  # noqa: F811
    before = dict(fake.pages)
    fake.shared_texts[1, "files", 0] = "Letter"
    fake.llm_replies = [json.dumps({"title": "Letter", "items": [
        {"kind": "todo", "title": "Register for the gala", "date": day(20)}]})]
    pdf = msg("check this for todos and dates").model_copy(
        update={"files": [SharedFile(name="letter.pdf", pdf=True)]})
    assert "Register for the gala" in await say(pdf)
    assert '"undo" takes it back' in await say("add dates to School dates")
    assert f"- {day(20)}: Register for the gala (Letter)" in lines(fake, SCHOOL)
    assert len(lines(fake, SCHOOL)) == 4
    assert "Undone" in await say("undo")
    assert fake.pages == before


async def test_notes_below_a_date_are_merged_too(fake, say):  # noqa: F811
    fake.pages[CLUB] += (f"- {day(20)}: Match (home)\n  Bring water.\n"
                         f"- {day(20)}: Match (away)\n  Bus at 8.\n")
    before = dict(fake.pages)
    await say("merge dates Swimming into School dates")
    await say("yes")
    assert f"- {day(20)}: Match (home)\n  Bring water.\n" in fake.pages[SCHOOL]
    assert f"- {day(20)}: Match (away)\n  Bus at 8.\n" in fake.pages[SCHOOL]
    assert "Bus at 8." not in fake.pages[CLUB] and "Bring a cap." in fake.pages[CLUB]
    await say("undo")
    assert fake.pages == before
