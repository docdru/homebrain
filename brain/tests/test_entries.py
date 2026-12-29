"""Documents, answers to a list, and changes to saved entries in free wording."""

import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from brain.dates import parse_page
from brain.runner import Runner
from test_dates import TODAY, day, ics, msg, say  # noqa: F401 - say is a fixture
from test_papers import msg as doc
from test_wishes import CONVENTIONS, INBOX, REMINDERS, TODOS, wants

from brain import audience, changelog, changes, chat, dates, entries, people, todos

SCHOOL, OPTIONAL = "Notes/Dates/School dates.md", "Notes/Dates/Optional.md"
IMPORTANT = "Notes/Dates/Important.md"


def nice(n: int) -> str:
    return (TODAY + timedelta(days=n)).strftime("%a %d %b %Y")


@pytest.fixture(autouse=True)
def saved(fake):
    fake.pages[SCHOOL] = (
        '---\ntype: dates\nsource: "School"\n---\n\n# School dates\n\n'
        f"- {day(12)}: Ski camp (remind: {day(11)} 18:00)\n  Bring the form.\n"
        f"- {day(16)}: ⏳ Anmeldefrist Skilager\n- {day(20)} 19:00-21:00: Parents' evening\n"
        f"- {day(24)}: 💡 Open day\n\nAsk Sam.\n")
    fake.pages[OPTIONAL] = (f"---\ntype: dates\nbrief: no\n---\n\n# Optional\n\n"
                            f"- {day(30)}: Spring concert\n")
    fake.pages[TODOS] = ("# Todos\n- [ ] milk money\n"
                         f"- [ ] Pay the trip (Letter) due: {day(9)}\n")
    fake.pages[REMINDERS] = f"- [ ] Dentist (Alex) due: {day(2)} at: 08:00\n"
    fake.pages[INBOX] = ("- 2026-12-01 10:00 · Sam: the ladder is at Kim's\n"
                         "- 2026-12-02 10:00 · Alex: plan  \n  second line\n")
    fake.pages[CONVENTIONS] = "# Conventions\n\n- the bin is green (Alex, 2026-12-01)\n"


@pytest.fixture
def change(fake, say):  # noqa: F811
    async def _change(text: str, entry: str, **fields) -> str:
        """`entry`: part of the entry that the model picks out of the list it gets."""
        def pick(user: str) -> str:
            rows = user.split("<list>\n")[1].split("\n</list>")[0].split("\n")
            n = next(int(r.split(".")[0]) for r in rows if entry in r)
            return json.dumps({"op": "change", "numbers": [n], **fields})
        fake.understood = [wants(("change_entry", text))]
        fake.llm_replies = [pick]
        return await say(text)
    return _change


async def test_a_new_date_is_shown_first_and_its_reminder_moves(fake, say, change):  # noqa: F811
    before = dict(fake.pages)
    reply = await change("the ski camp is two days later", "Ski camp", date=day(14))
    assert f"{nice(12)}: Ski camp → {nice(14)}: Ski camp" in reply and "Shall I?" in reply
    assert fake.pages == before
    assert "Changed:" in await say("yes")
    assert fake.pages[SCHOOL] == before[SCHOOL].replace(
        f"- {day(12)}: Ski camp (remind: {day(11)} 18:00)",
        f"- {day(14)}: Ski camp (remind: {day(13)} 18:00)")
    await say("undo")
    assert fake.pages == before


async def test_a_time_keeps_the_length(fake, say, change):  # noqa: F811
    await change("parents' evening is at 20:00", "Parents' evening", time="20:00")
    await say("yes")
    assert f"- {day(20)} 20:00-22:00: Parents' evening\n" in fake.pages[SCHOOL]


async def test_an_important_deadline_goes_on_the_todo_list(fake, say, change):  # noqa: F811
    before = dict(fake.pages)
    reply = await change("Mach die Anmeldefrist fürs Skilger wichtig und erinnere uns dran",
                         "Anmeldefrist", op="move", kind="important", remind=True)
    assert "Shall I?" not in reply and "todo list" in reply and '"undo"' in reply
    assert f"- {day(16)}: ☑ Anmeldefrist Skilager\n" in fake.pages[SCHOOL]
    assert fake.pages[TODOS].endswith(
        f"- [ ] Anmeldefrist Skilager (School dates) due: {day(16)}\n")
    await say("undo")
    assert fake.pages == before


async def test_a_new_date_and_important_in_one_message(fake, say, change):  # noqa: F811
    reply = await change("the open day is a day later and it's important", "Open day",
                         op="move", kind="important", date=day(25))
    assert "Shall I?" in reply
    await say("yes")
    assert f"- {day(25)}: Open day\n" in fake.pages[SCHOOL]
    await change("Anmeldefrist Skilager is a day later, and we want it", "Anmeldefrist",
                 op="move", kind="want", date=day(17))
    await say("yes")
    assert f"- {day(17)}: ☑ Anmeldefrist Skilager\n" in fake.pages[SCHOOL]
    assert f"due: {day(17)}" in fake.pages[TODOS]


async def test_important_moves_a_date_out_of_optional(fake, say, change):  # noqa: F811
    before = dict(fake.pages)
    reply = await change("make the concert important and remind us", "concert", op="move",
                         kind="important", remind=True)
    assert "The brief shows it" in reply
    assert "concert" not in fake.pages[OPTIONAL]
    [d] = parse_page(IMPORTANT, fake.pages[IMPORTANT]).dates
    assert d.line == f"- {day(30)}: Spring concert (remind: {day(29)} 18:00)"
    await say("undo")
    assert fake.pages[OPTIONAL] == before[OPTIONAL] and not fake.pages[IMPORTANT].strip()


async def test_it_asks_if_the_words_fit_two(fake, say, change):  # noqa: F811
    before = dict(fake.pages)
    reply = await change("remind us of the ski thing", "Ski camp", remind=True, days_before=3)
    assert "Shall I?" in reply and fake.pages == before
    await say("yes")
    assert f"(remind: {day(9)} 18:00)" in fake.pages[SCHOOL]


async def test_removing_a_date_and_ticking_off(fake, say, change):  # noqa: F811
    reply = await change("take the ski camp out", "Ski camp", op="remove")
    assert "I would remove" in reply
    await say("yes")
    assert "Ski camp" not in fake.pages[SCHOOL] and "Bring the form" not in fake.pages[SCHOOL]
    assert fake.pages[SCHOOL].endswith("\nAsk Sam.\n")
    assert "Ticked off" in await change("the money for the milk is paid", "milk money", op="done")
    assert "- [x] milk money" in fake.pages[TODOS]
    assert "can't tick it off" in await change("concert is over", "concert", op="done")


@pytest.mark.parametrize("fields,line", [
    ({"time": "09:00"}, "- [ ] Dentist (Alex) due: {2} at: 09:00"),
    ({"date": 3}, "- [ ] Dentist (Alex) due: {3} at: 08:00"),
    ({"title": "Orthodontist"}, "- [ ] Orthodontist (Alex) due: {2} at: 08:00"),
])
async def test_changing_a_reminder(fake, say, change, fields, line):  # noqa: F811
    if "date" in fields:
        fields = {"date": day(fields["date"])}
    assert "Shall I?" in await change("the dentist reminder, please", "Dentist", **fields)
    await say("yes")
    want = line.replace("{2}", day(2)).replace("{3}", day(3))
    assert fake.pages[REMINDERS] == want + "\n"


async def test_a_day_for_a_todo(fake, say, change):  # noqa: F811
    await change("milk money until then", "milk money", date=day(4), time="12:00")
    await say("yes")
    assert f"- [ ] milk money due: {day(4)} at: 12:00\n" in fake.pages[TODOS]
    assert "a week before" in await change("remind us of the trip", "Pay the trip", remind=True)
    assert "important or optional" in await change("trip is important", "Pay the trip",
                                                   op="move", kind="important")


async def test_notes_and_facts(fake, say, change):  # noqa: F811
    await change("the ladder is at Sam's now", "ladder", title="the ladder is at Sam's")
    await say("yes")
    assert "- 2026-12-01 10:00 · Sam: the ladder is at Sam's\n" in fake.pages[INBOX]
    await change("remove my plan note", "plan", op="remove")
    await say("yes")
    assert "second line" not in fake.pages[INBOX] and "ladder" in fake.pages[INBOX]
    await change("the bin is blue", "bin", title="the bin is blue")
    await say("yes")
    assert fake.pages[CONVENTIONS].endswith("- the bin is blue (Alex, 2026-12-01)\n")


async def test_what_can_not_be(fake, say, change):  # noqa: F811
    before = dict(fake.pages)
    assert "has passed" in await change("ski camp was last week", "Ski camp", date=day(-7))
    assert "could not read" in await change("ski camp", "Ski camp", date="2027-02-30")
    assert "like that already" in await change("concert optional", "concert", op="move",
                                               kind="optional")
    assert "not sure which entry" in await change("move it", "Ski camp", op="unclear")
    assert fake.pages == before


async def test_two_changes_and_a_question(fake, say):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "milk money is done"),
                             ("change_entry", "the trip is paid"), ("answer", ""))]

    def done(what: str):
        def pick(user: str) -> str:
            rows = user.split("<list>\n")[1].split("\n")
            return json.dumps({"op": "done", "numbers": [
                next(i for i, r in enumerate(rows, 1) if what in r)]})
        return pick
    fake.llm_replies = [done("milk"), done("trip"), "Nothing."]
    reply = await say("milk money is done, the trip is paid. Anything else?")
    assert "Nothing." in reply and fake.pages[TODOS].count("- [x]") == 2
    await say("undo")
    assert fake.pages == before


def test_only_likely_entries_go_to_the_model():
    book = [entries.Entry("todo", f"todo: thing {i}", f"thing {i}", []) for i in range(80)]
    book.append(entries.Entry("todo", "todo: Skilager", "Skilager zahlen", []))
    listed = entries.likely("das Skilger ist bezahlt", book)
    assert len(listed) == entries.MAX_ENTRIES and book[-1] in listed
    assert entries.named("das Skilger ist bezahlt", book[-1], book)
    assert not entries.named("thing", book[0], book)


async def test_renaming_a_set(fake, say):  # noqa: F811
    before = dict(fake.pages)
    want = wants(("rename_set", "School dates to School 2027"))
    fake.understood = [want, want]
    fake.llm_replies = [json.dumps({"op": "change", "numbers": [n], "title": "School 2027"})
                        for n in (1, 2)]
    assert "can't change" in await say("rename School dates to School 2027")  # Optional
    assert "I would rename School dates to School 2027" in await say(
        "rename School dates to School 2027")
    assert fake.pages == before
    await say("yes")
    assert fake.pages["Notes/Dates/School 2027.md"] == before[SCHOOL].replace(
        "# School dates", "# School 2027")
    assert "renamed this set to School 2027" in fake.pages[SCHOOL]
    assert parse_page(SCHOOL, fake.pages[SCHOOL]).dates == []
    await say("undo")
    assert fake.pages[SCHOOL] == before[SCHOOL]
    assert not fake.pages["Notes/Dates/School 2027.md"].strip()


# --- lists ------------------------------------------------------------------------------------


FOUND = {"summary": "A letter", "title": "Ski letter", "items": [
    {"kind": "todo", "title": "Sign the form", "date": day(12)},
    {"kind": "deadline", "title": "Registration: ski week", "date": day(17)},
    {"kind": "optional", "title": "Fair", "date": day(40)}]}


@pytest.fixture
async def shown(fake, say):  # noqa: F811
    fake.shared_texts[1, "files", 0] = "Dear parents"
    fake.llm_replies = [json.dumps(FOUND)]
    assert "2. ⏳" in await say(doc(files=("letter.pdf",)))


async def reply_to(fake, say, text: str, **fields) -> str:  # noqa: F811
    fake.understood = [wants(("reply_to_list", text))]
    fake.llm_replies = [json.dumps({"decision": "save", **fields})]
    return await say(text)


async def test_a_list_is_answered_by_name(fake, say, shown):  # noqa: F811
    before = dict(fake.pages)
    reply = await reply_to(fake, say, "the ski week is important, remind us", numbers=[2],
                           kind="important", remind=True)
    assert "2 more in the list" in reply
    assert "Registration: ski week" in fake.pages[TODOS]
    assert "1. ☐ Sign the form" in fake.llm_calls[-1]["messages"][1]["content"]
    # The other numbers stay as they were shown.
    await reply_to(fake, say, "and the fair a week before", numbers=[3], days_before=7, at="12:30")
    user = fake.llm_calls[-1]["messages"][1]["content"]
    assert "3. 💡" in user and "2. " not in user.split("</list>")[0]
    assert f"(remind: {day(33)} 12:30)" in fake.pages[OPTIONAL]
    await say("undo")
    assert "Fair" not in fake.pages[OPTIONAL]
    assert fake.pages[SCHOOL] == before[SCHOOL]


async def test_two_wishes_for_one_list_are_one_undo(fake, say, shown):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("reply_to_list", "the form as a date"),
                             ("reply_to_list", "the rest too"))]
    fake.llm_replies = [json.dumps({"decision": "save", "numbers": [1], "kind": "as_dates"}),
                        json.dumps({"decision": "save"})]
    reply = await say("the form as a date, the rest too")
    assert reply.count("Saved") == 2
    await say("undo")
    assert {p: t for p, t in fake.pages.items() if t.strip()} == before


async def test_unclear_or_no(fake, say, shown):  # noqa: F811
    before = dict(fake.pages)
    assert "not sure which ones" in await reply_to(fake, say, "the swimming one", numbers=[7])
    assert "left out 2" in await reply_to(fake, say, "not the ski week", decision="discard",
                                          numbers=[2])
    assert "What should the set be called" in await reply_to(fake, say, "as a set", name="Club")
    assert "didn't save" in await reply_to(fake, say, "we need none of it", decision="discard")
    assert fake.pages == before


async def test_a_list_into_a_saved_set(fake, say, shown):  # noqa: F811
    fake.understood = [wants(("merge_sets", "with School dates"))]
    fake.llm_replies = ['{"numbers": [2]}']
    reply = await say("can you merge this with School dates?")
    assert "Shall I?" not in reply and "School dates" in reply
    assert "Fair" in fake.pages[SCHOOL] and "Ski camp" in fake.pages[SCHOOL]


async def test_some_of_a_calendar_file(fake, say):  # noqa: F811
    fake.shared_dates[1, 0] = ics((7, "Paper"), (9, "Glass"), (14, "Paper"))
    await say(msg(files=("waste.ics",)))
    reply = await reply_to(fake, say, "only the paper ones, remind us at 7", numbers=[1, 3],
                           remind=True, days_before=0, at="7:00")
    [page] = [p for p in fake.pages if "aste" in p]
    assert "Saved 2 dates" in reply and "Glass" not in fake.pages[page]
    assert f"- {day(7)}: Paper (remind: {day(7)} 07:00)" in fake.pages[page]
    await say("undo")
    assert not fake.pages[page].strip()


# --- documents --------------------------------------------------------------------------------


async def test_which_document(fake, say):  # noqa: F811
    for i, name in enumerate(("menu.pdf", "camp.pdf"), 1):
        fake.shared_texts[i, "files", 0] = f"Text of {name}"
        await say(doc(files=(name,), group=True, id_=i))
    fake.understood = [wants(("read_document", "what the camp one says about lunch"))]
    fake.llm_replies = ['{"numbers": [2]}', json.dumps({"summary": "Lunch is at noon.",
                                                        "title": "Camp", "items": []})]
    reply = await say(msg("Brain, tell me what the camp one says about lunch", group=True, id_=5))
    assert "Lunch is at noon." in reply and "Text of camp.pdf" in str(fake.llm_calls[-1])
    fake.understood = [wants(("read_document", "the other"))]
    fake.llm_replies = ['{"numbers": []}']
    assert "Which one do you mean?" in await say(msg("Brain, read another", group=True, id_=6))


async def test_a_request_next_to_a_document_is_not_reading_it(fake, say):  # noqa: F811
    fake.shared_texts[1, "files", 0] = "Dear parents"
    await say(doc(files=("letter.pdf",), group=True))
    fake.understood = [wants(("note", "the letter is from the school"))]
    reply = await say(msg("Brain, note that the letter is from the school", group=True, id_=2))
    assert "Note:" in reply and fake.llm_calls == []


async def test_a_letter_is_still_read_when_understanding_fails(fake, say):  # noqa: F811
    fake.shared_texts[1, "files", 0] = "Dear parents"
    fake.understood, fake.llm_replies = ["x", "x"], [json.dumps(FOUND)]
    assert "1. ☐" in await say(doc("see here", files=("letter.pdf",)))


async def test_a_friendly_yes_to_a_list(fake, say, shown):  # noqa: F811
    assert "Saved" in await reply_to(fake, say, "ja gerne")
    # In the group, as a reply to the brain.
    fake.llm_replies = [json.dumps(FOUND)]
    await say(doc("Brain, check this", files=("letter.pdf",), group=True))
    fake.understood, fake.llm_replies = [wants(("reply_to_list", "ja gerne"))], [
        '{"decision": "save"}']
    assert "todo list" not in (reply := await say(
        doc("ja gerne", group=True, id_=2, to_brain="reply")) or "")
    assert reply and fake.understood == []


# --- found in review --------------------------------------------------------------------------


async def test_undo_never_takes_back_an_edit_in_between(fake, say, monkeypatch):  # noqa: F811
    fake.understood = [wants(("todo", "bread"), ("todo", "cheese"))]
    add = changes.add

    async def edited(page, line, *args):
        if "cheese" in line:
            fake.pages[page] += "- [ ] By hand\n"
        await add(page, line, *args)
    monkeypatch.setattr(changes, "add", edited)
    await say("put bread on the list, and cheese")
    now = fake.pages[TODOS]
    assert "Someone has edited" in await say("undo")
    assert fake.pages[TODOS] == now and "By hand" in now


async def test_renaming_writes_over_nothing(fake, say):  # noqa: F811
    target = "Notes/Dates/School 2027.md"
    fake.pages[target] = "Ask the school for a new list.\n"
    before = dict(fake.pages)

    async def rename(n: int, title: str) -> str:
        fake.understood = [wants(("rename_set", f"to {title}"))]
        fake.llm_replies = [json.dumps({"op": "change", "numbers": [n], "title": title})]
        return await say(f"rename that one to {title}")
    assert "already, with other text" in await rename(2, "School 2027")
    await say("yes")
    assert fake.pages == before
    # But a name that was given up can be used again.
    del fake.pages[target]
    await rename(2, "School 2027")
    await say("yes")
    assert "Shall I?" in await rename(2, "School dates")
    await say("yes")
    assert fake.pages[SCHOOL] == before[SCHOOL]


async def test_notes_below_a_date_move_with_it(fake, say, change):  # noqa: F811
    fake.pages[OPTIONAL] += "  Bring the form.\n  Ask Kim.\n"
    fake.pages[IMPORTANT] = f"# Important\n\n- {day(1)}: First\n  Its note.\n- {day(40)}: Last\n"
    before = dict(fake.pages)
    await change("make the concert important", "concert", op="move", kind="important")
    assert fake.pages[IMPORTANT].endswith(
        f"  Its note.\n- {day(30)}: Spring concert\n  Bring the form.\n  Ask Kim.\n"
        f"- {day(40)}: Last\n")
    assert "Bring the form" not in fake.pages[OPTIONAL]
    await say("undo")
    assert fake.pages == before
    assert "Bring the form." in await change("take the concert out", "concert", op="remove")


async def test_a_date_indented_below_another_one_stays(fake, say, change):  # noqa: F811
    fake.pages[OPTIONAL] += f"  Bring the form.\n  - {day(33)}: Fair\n"
    await change("take the concert out", "concert", op="remove")
    await say("yes")
    page = fake.pages[OPTIONAL]
    assert f"- {day(33)}: Fair" in page and "concert" not in page and "form" not in page


async def test_a_yes_and_what_was_saved_before_it_are_one_undo(fake, say):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("fact", "Kim likes tea"), ("todo", "bread"))] * 2
    text = "know that Kim likes tea, and put bread on the list"
    await say(text)
    await say("yes")
    assert "Kim likes tea" in fake.pages[CONVENTIONS] and "bread" in fake.pages[TODOS]
    await say("undo")
    assert fake.pages == before
    # Something else was saved in between: that is not part of it.
    await say(text)
    await say("note: later")
    await say("yes")
    await say("undo")
    assert "later" in fake.pages[INBOX] and "bread" in fake.pages[TODOS]
    assert fake.pages[CONVENTIONS] == before[CONVENTIONS]


async def test_a_switch_and_a_todo_are_one_undo(fake, say, store):  # noqa: F811
    before = dict(fake.pages)
    fake.understood = [wants(("switch_answering", "answer everything"), ("todo", "bread"))]
    fake.llm_replies = ['{"numbers": [1]}']
    await say(msg("Brain, answer everything, and put bread on the list", group=True))
    await say(msg("Brain, yes", group=True))
    assert audience.answers_all(store)
    await say(msg("Brain, undo", group=True))
    assert not audience.answers_all(store) and fake.pages == before


async def test_a_long_reply_fits_one_message(fake, say, monkeypatch):  # noqa: F811
    monkeypatch.setattr(changelog, "listing", lambda everything=False: "New:\n" + "• x\n" * 900)
    fake.pages[TODOS] += "".join(f"- [ ] {'long ' * 40}{i}\n" for i in range(20))
    fake.understood = [wants(("note", "the ladder"), ("show_new_features", ""),
                             ("show_todos", ""))]
    reply = await say("note the ladder, and show me what's new and the todos")
    assert len(reply) <= 4000 and "Note: “the ladder”" in reply and "undo" in reply
    assert "too long for one message" in reply and "Open todos:" in reply
    assert len(changes.fit(["y" * 9000, "short", "Shall I?"], {})) <= 4000
    # A question stays whole, because a "yes" answers all of it.
    question = "• x\n" * 600 + "Shall I?"
    fitted = changes.fit(["a\n" * 1500, "b\n" * 1500], {}, question)
    assert len(fitted) <= 4000 and fitted.endswith(question)


@pytest.mark.parametrize("numbers", [{}, {"numbers": [1, 2, 3]}])
async def test_everything_important_wants_the_deadlines(fake, say, shown, numbers):  # noqa: F811
    await reply_to(fake, say, "make everything important", kind="important", **numbers)
    assert "Registration: ski week" in fake.pages[TODOS]
    assert "Fair" in fake.pages[IMPORTANT]


async def test_deadlines_of_a_set_when_all_is_important(fake, say, gw, settings,  # noqa: F811
                                                        store):
    now = datetime.now(settings.tz)
    dates.set_offers(store, msg("x"), [dates.Offer(
        t=now.timestamp(), file="your list", name="Club", source="Club",
        lines=[f"- {day(7)}: ⏳ Registration", f"- {day(9)}: 💡 Fair"])])
    await reply_to(fake, say, "all of it is important", kind="important")
    page = fake.pages["Notes/Dates/Club.md"]
    assert "☑ Registration" in page and f"- {day(9)}: Fair" in page
    assert "Registration (Club)" in fake.pages[TODOS]


async def test_the_notes_of_every_page_are_shown_before_removing(fake, say, change):  # noqa: F811
    club = "Notes/Dates/Club.md"
    fake.pages[OPTIONAL] += "  Note on A.\n  On both.\n"
    fake.pages[club] = (f"---\ntype: dates\n---\n\n# Club\n\n- {day(30)}: Spring concert\n"
                        "  Note on B.\n  On both.\n")
    before = dict(fake.pages)
    reply = await change("take the concert out", "concert", op="remove")
    assert "Note on A." in reply and "Note on B." in reply and reply.count("On both.") == 1
    await say("yes")
    assert "Note on" not in fake.pages[OPTIONAL] + fake.pages[club]
    await say("undo")
    assert fake.pages == before


async def test_lines_below_a_note_are_shown_before_it_changes(fake, change):  # noqa: F811
    reply = await change("the plan note should say: new plan", "note: plan", title="new plan")
    assert "second line" in reply and "Shall I?" in reply


async def test_what_is_too_long_to_show_is_not_changed(fake, say, change):  # noqa: F811
    fake.pages[OPTIONAL] += "".join(f"  {'long ' * 30}{i}\n" for i in range(30))
    before = dict(fake.pages)
    assert "too much to show" in await change("take the concert out", "concert", op="remove")
    await say("yes")
    assert fake.pages == before


async def test_long_names_do_not_make_a_reply_too_long(fake, gw, settings, store,  # noqa: F811
                                                       monkeypatch):
    settings = replace(settings, people={"A" * 80: "a"})
    fake.inbox = [{"id": 1, "sender": "Sam", "text": "hello", "timestamp": 0, "in_group": False,
                   "sender_id": "s-sam"}]
    text = "\n".join(["Start", *["@a " + "x" * 340] * 10, "End"])
    assert len(text) < 4000 < len(people.to_display(text, settings.people))

    async def handle(*args) -> str:
        return text
    monkeypatch.setattr(chat, "handle", handle)
    await Runner(settings, gw, store).tick_chat()
    [(_, sent)] = fake.sent_private
    assert len(sent) <= 4000 and sent.startswith("Start\n" + "A" * 80) and sent.endswith("End")
    assert len(people.to_display(changes.fit([text, "ok"], settings.people),
                                 settings.people)) <= 4000


@pytest.mark.parametrize(("page", "row"), [
    (INBOX, "- 2026-12-03 10:00 · Sam: {}\n"), (CONVENTIONS, "- {} (Sam, 2026-12-03)\n")])
@pytest.mark.parametrize("fields", [{"op": "remove"}, {"title": "a boat"}])
async def test_a_long_text_is_shown_in_full(fake, say, change, page, row, fields):  # noqa: F811
    text = "boat plan " + "with many words " * 35 + "and its end"
    fake.pages[page] += row.format(text)
    reply = await change("the boat plan", "boat plan", **fields)
    assert text in reply and "Shall I?" in reply
    assert "and its end" not in fake.llm_calls[-1]["messages"][-1]["content"]
    # Too long to show in full: nothing is asked, so a "yes" does nothing.
    fake.pages[page] = row.format(text * 5)
    before = dict(fake.pages)
    assert "too much to show" in await change("the boat plan", "boat plan", **fields)
    await say("yes")
    assert fake.pages == before


async def test_a_question_that_names_make_too_long_is_not_asked(fake, gw, llm,  # noqa: F811
                                                                 settings, store):
    settings = replace(settings, people={"A" * 80: "a"})
    fake.pages[INBOX] += f"- 2026-12-03 10:00 · Sam: boat {'@a with some words ' * 30}the end\n"
    # What an older question asked must not happen on this "yes" either.
    fake.pages[TODOS] += "- [ ] boat one\n- [ ] boat two\n"
    before = dict(fake.pages)

    async def said(text: str) -> str:
        return await chat.handle(msg(text), gw, llm, settings, store) or ""
    assert "all of them?" in await said("done boat")

    def pick(user: str) -> str:
        rows = user.split("<list>\n")[1].split("\n</list>")[0].split("\n")
        return json.dumps({"op": "remove", "numbers": [
            next(int(r.split(".")[0]) for r in rows if "note: boat" in r)]})
    fake.understood = [wants(("change_entry", "delete the boat note"))]
    fake.llm_replies = [pick]
    assert changes.TOO_LONG in await said("delete the boat note")
    await said("yes")
    assert fake.pages == before
    # The same for the short commands that ask.
    fake.pages[TODOS] += f"- [ ] boat {'@a ' * 40}\n"
    before = dict(fake.pages)
    assert await said("done boat") == changes.TOO_LONG
    await said("yes")
    assert fake.pages == before


@pytest.mark.parametrize("parts", [["@a " * 500] * 4, ["@a\n" * 900, "x" * 9000], ["@a"] * 40])
def test_a_question_is_never_cut(parts):
    crew = {"A" * 80: "a"}
    question = "• old text\n" * 240 + changes.SHALL_I
    fitted = changes.fit(parts, crew, question)
    assert fitted.endswith(question) and len(people.to_display(fitted, crew)) <= 4000


OLD = "Notes/Dates/Holidays.md"


@pytest.fixture
def old(fake):
    """Deadlines saved before they had a sign of their own."""
    fake.pages[OLD] = ("---\ntype: dates\n---\n\n# Holidays\n\n"
                       f"- {day(12)}: Anmeldeschluss: Week 1 (Circus)\n"
                       f"- {day(12)}: Anmeldeschluss: Week 2 (Boats)\n"
                       f"- {day(20)}: Swimming (remind: {day(19)} 18:00)\n")


async def test_a_deadline_without_its_sign_goes_on_the_todo_list(fake, say, old):  # noqa: F811
    def both(user: str) -> str:
        rows = user.split("<list>\n")[1].split("\n</list>")[0].split("\n")
        return json.dumps({"op": "move", "kind": "important", "remind": True, "numbers": [
            int(r.split(".")[0]) for r in rows if "Anmeldeschluss" in r]})
    before = dict(fake.pages)
    fake.understood = [wants(("change_entry", "make the holiday deadlines important"))]
    fake.llm_replies = [both]
    reply = await say("make the holiday deadlines important and remind us")
    assert reply.count("→ ☑") == 2 and "it goes on the todo list" in reply
    assert "reminder:" not in reply and fake.pages == before
    await say("yes")
    assert fake.pages[TODOS].count("Anmeldeschluss: Week") == 2
    assert fake.pages[OLD].count("☑ Anmeldeschluss") == 2
    await say("undo")
    assert fake.pages == before


async def test_a_todo_for_the_deadline_is_not_added_twice(fake, say, change, old):  # noqa: F811
    fake.pages[TODOS] += f"- [ ] Anmeldeschluss: Week 1 (Circus) (Letter) due: {day(12)}\n"
    reply = await change("make the circus deadline important", "Circus", op="move",
                         kind="important")
    assert "the todo list has it already" in reply
    await say("yes")
    assert fake.pages[TODOS].count("Circus") == 1 and "☑ Anmeldeschluss: Week 1" in fake.pages[OLD]


@pytest.mark.parametrize(("fields", "said"), [
    ({"days_before": 2}, "Important already."), ({}, "is like that already.")])
async def test_it_says_that_a_date_is_important_already(change, old, fields, said):
    reply = await change("make swimming important", "Swimming", op="move", kind="important",
                         **fields)
    assert said in reply and entries.IS_IMPORTANT in reply


@pytest.mark.parametrize(("title", "is_one"), [
    ("Anmeldeschluss: Skilager", True), ("Registration deadline: ski camp", True),
    ("Registration: ski camp", True), ("Sportferien Anmeldefrist", True),
    ("Registration opens: ski camp", False), ("Spring concert", False),
    ("Concert: bring the registration", False)])
def test_what_counts_as_a_deadline(title, is_one):
    assert dates.is_deadline(dates.parse_line(f"- {day(5)}: {title}", "")) is is_one


@pytest.mark.parametrize(("page", "line"), [
    (TODOS, "Anmeldeschluss: Week 10 (Letter)"),
    ("Reminders.md", "Anmeldeschluss: Week 1 (Letter)")])
async def test_another_todo_or_a_reminder_is_not_the_todo(fake, say, change, old, settings, page,  # noqa: F811
                                                            line):
    page = settings.reminders_page if page == "Reminders.md" else page
    fake.pages[OLD] = fake.pages[OLD].replace("Week 1 (Circus)", "Week 1")
    fake.pages[page] = f"{fake.pages.get(page, '')}- [ ] {line} due: {day(12)} at: 09:00\n"
    reply = await change("make the week 1 deadline important", "Week 1", op="move",
                         kind="important")
    assert "has it already" not in reply
    await say("yes")
    assert f"- [ ] Anmeldeschluss: Week 1 (Holidays) due: {day(12)}" in fake.pages[TODOS]


@pytest.mark.parametrize(("title", "todo", "same"), [
    ("Frist: Week 1", "Frist: Week 1", True), ("Frist: Week 1", "frist: week 1 (Letter)", True),
    ("Frist: Week 1 (Circus)", "Frist: Week 1 (Circus) (Letter (2))", True),
    ("Frist: Week 1 (Circus)", "Frist: Week 1 (Boats) (Letter)", False),
    ("Frist: Week 1 (https://example.org/a)", "Frist: Week 1 (Holiday page)", True),
    ("Frist: Week 1", "Frist: Week 10 (Letter)", False),
    ("Frist: Week 1", "Ask about Frist: Week 1", False)])
def test_which_todo_is_for_a_deadline(title, todo, same):
    d = dates.parse_line(f"- {day(5)}: {title}", "")
    assert dates.has_todo(todos.parse("", f"- [ ] {todo} due: {day(5)}"), d) is same
    assert not dates.has_todo(todos.parse("", f"- [ ] {todo} due: {day(6)}"), d)


async def test_want_finds_a_deadline_without_its_sign(fake, say, old):  # noqa: F811
    before = dict(fake.pages)
    assert "On the todo list" in await say(msg("want Circus", group=True))
    assert "☑ Anmeldeschluss: Week 1 (Circus)" in fake.pages[OLD]
    assert fake.pages[TODOS].count("Circus") == 1
    await say(msg("undo", group=True))
    assert fake.pages == before
    fake.pages[TODOS] += f"- [ ] Anmeldeschluss: Week 1 (Circus) (Letter) due: {day(12)}\n"
    assert "it was there already" in await say(msg("want Circus", group=True))
    assert "☑ Anmeldeschluss: Week 1" in fake.pages[OLD] and fake.pages[TODOS].count("Circus") == 1
    assert not await say(msg("want swimming", group=True))  # no deadline
