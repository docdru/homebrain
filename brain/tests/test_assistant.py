"""Requests about the brain's own pages, done in free steps (assistant.py)."""

import json
import re
from dataclasses import replace

import pytest
from brain.assistant import Edit, difference, lost, problems, report
from brain.assistant_check import CAMP, CASES, NOTES, PAGES, REMINDERS, SCHOOL, TODOS, Pages, judge
from brain.understanding_check import NOW

from brain import assistant, changes


def step(do: str, **more) -> str:
    return json.dumps({"do": do, **more})


def edit(page: str, *edits: tuple, **more) -> str:
    return step("change", changes=[{"page": page, "edits": [
        dict(zip(("op", "line", "text", "to"), e, strict=False)) for e in edits]}], **more)


FITS, NOT = '{"fits": true}', '{"fits": false, "wrong": "The camp is gone."}'
DONE = step("done", say="Done.")


@pytest.fixture
def work(fake, llm, settings):
    async def _work(request: str, *replies: str, **more) -> assistant.Outcome:
        fake.llm_replies = list(replies)
        s = replace(settings, people={"Alex": "alex"}, todo_pages=[TODOS])
        out = await assistant.work(request, "Alex", Pages(PAGES), llm, s, NOW, **more)
        assert fake.llm_replies == []
        return out
    return _work


def line(page: str, words: str) -> int:
    return next(n for n, r in enumerate(PAGES[page].split("\n"), 1) if words in r)


async def test_adding_needs_no_check(fake, work):
    out = await work("put milk on the list", edit(TODOS, ("add", -1, "- [ ] milk")), DONE)
    assert not out.ask and out.change.pages[0].after.endswith("- [ ] milk\n")
    assert out.say == "Done.\n\nTodos/Family:\n+ - [ ] milk" and '"undo"' in out.change.done
    first = fake.llm_calls[0]["messages"][1]["content"]
    assert "Your pages:" in first and "3: - [ ] milk money" in first  # there from the start


async def test_joining_entries_of_two_pages(work):
    old = line(SCHOOL, "Hort")
    out = await work(
        "merge them", step("look", pages=[SCHOOL, CAMP.removesuffix(".md")]),
        step("change", changes=[
            {"page": SCHOOL, "edits": [
                {"op": "replace", "line": old, "text": "- 2027-04-11: ⏳ Anmeldeschluss: Hort in "
                 "den Osterferien; Osterferien 1. Woche (Zirkus)"},
                {"op": "add", "line": -1, "text": "- 2027-05-09: ⏳ Anmeldeschluss: Pfingstferien "
                 "(Boote)\n- 2027-06-20: ⏳ Anmeldeschluss: Sommerferien (Wald)"}]},
            {"page": CAMP, "edits": [{"op": "replace", "line": line(CAMP, "Zirkus"),
                                      "to": line(CAMP, "Wald"),
                                      "text": "Moved to School dates."}]}]),
        DONE, FITS)
    assert not out.ask and [p.page for p in out.change.pages] == [SCHOOL, CAMP]
    assert "Osterferien | - 2027-04-11: ⏳ Anmeldeschluss: Osterferien 1. Woche (Zirkus) → " \
        in out.say
    assert out.say.count("moved to Notes/Dates/School dates: - 2027-0") == 2
    assert "−" not in out.say
    assert lost(out.change.pages) == 0
    case = next(c for c in CASES if c.request.startswith("Merge"))
    assert judge(case, out, 1).wrong == []


async def test_unreadable_lines_go_back_to_the_model(fake, work):
    n = line(REMINDERS, "Dentist")
    out = await work(
        "dentist at 9", edit(REMINDERS, ("replace", n, "- [ ] Dentist (Alex) due: Tuesday")), DONE,
        edit(REMINDERS, ("replace", n, "- [ ] Dentist (Alex) due: 2027-03-02 at: 09:00")), DONE,
        FITS)
    assert "Other code can't read" in fake.llm_calls[2]["messages"][1]["content"]
    assert "at: 09:00" in out.change.pages[0].after and not out.ask


async def test_the_second_look_is_heard_once_then_the_family_decides(fake, work):
    bad = edit(SCHOOL, ("delete", line(SCHOOL, "Ski camp")))
    out = await work("take the open day out", bad, DONE, NOT, DONE, NOT)
    assert "The camp is gone." in fake.llm_calls[3]["messages"][1]["content"]
    assert out.ask and "I'm not sure about this: The camp is gone." in out.say


async def test_a_lot_that_is_lost_is_asked_first(work, fake, llm, settings):
    many = PAGES | {SCHOOL: PAGES[SCHOOL] + "".join(
        f"- 2027-08-{d:02}: {name} fair\n" for d, name in enumerate(
            "Apple Pear Plum Cherry Fig Date Grape Lemon Lime Melon Peach".split(), 1))}
    fake.llm_replies = [step("change", changes=[{"page": SCHOOL, "whole": "# School dates"}]),
                        DONE, FITS]
    out = await assistant.work("empty it", "Alex", Pages(many), llm, settings, NOW)
    assert out.ask and "lines would be gone" in out.say


@pytest.mark.parametrize(("page", "why"), [
    ("Private/Diary.md", "can't write"), ("Briefs/2027-03-01.md", "can't write"),
    ("Notes/../Private/Diary.md", "can't write")])
async def test_other_pages_can_not_be_written(fake, work, page, why):
    out = await work("x", step("change", changes=[{"page": page, "whole": "hello"}]), DONE)
    assert out.change is None and why in fake.llm_calls[1]["messages"][1]["content"]


async def test_asking_and_leaving_it_to_others(work):
    out = await work("move it", step("ask", say="Move what?"))
    assert (out.say, out.change) == ("Move what?", None)
    assert (await work("hello", step("other"))).say is None
    out = await work("clear the chat", step("forget_chat"), step("done"))
    assert out.forget_chat and out.change is None and out.say == assistant.FORGOTTEN
    out = await work("clear the chat. when is the camp?", step("forget_chat"), step("other"))
    assert out.forget_chat and out.say is None


@pytest.mark.parametrize("forget_first", [True, False])
async def test_forgetting_the_chat_and_a_change(work, forget_first):
    steps = [step("forget_chat"), edit(TODOS, ("add", -1, "- [ ] eggs"))]
    out = await work("eggs, and forget the chat", *(steps if forget_first else steps[::-1]), DONE)
    assert out.forget_chat and out.change.pages[0].after.endswith("- [ ] eggs\n")
    assert assistant.FORGOTTEN in out.say and "+ - [ ] eggs" in out.say


async def test_searching_and_the_chat_before(fake, work):
    out = await work("and the ladder?", step("search", words="ladder"),
                     step("done", say="Nothing to do."), chat=[("you", "It is in the attic.")])
    assert out.change is None
    assert "you: It is in the attic." in fake.llm_calls[0]["messages"][1]["content"]
    assert f"{NOTES}, line 3:" in fake.llm_calls[1]["messages"][1]["content"]


async def test_it_ends_after_some_steps(work):
    out = await work("x", *[step("search", words="ladder")] * assistant.MAX_STEPS)
    assert "too many steps" in out.say and out.change is None


async def test_what_it_did_is_written_and_undone(fake, gw, llm, settings, store):
    from test_dates import msg
    fake.pages = dict(PAGES)
    fake.llm_replies = [edit(TODOS, ("add", -1, "- [ ] milk")), DONE]
    out = await assistant.work("milk", "Alex", gw, llm, replace(settings, todo_pages=[TODOS]), NOW)
    assert fake.pages == PAGES
    assert "undo" in await changes.carry_out(out.change, msg("x"), gw, store, NOW)
    assert fake.pages[TODOS].endswith("- [ ] milk\n")
    await changes.undo(msg("undo"), gw, store, NOW)
    assert fake.pages == PAGES


def test_edits_use_the_numbers_the_model_saw():
    text = "a\nb\nc\nd\n"
    got = assistant._edited(text, [
        Edit(op="add", line=0, text="top"), Edit(op="replace", line=2, to=3, text="B\nC\nX"),
        Edit(op="add", line=3, text="below"), Edit(op="add", line=-1, text="end")])
    assert got == "top\na\nB\nC\nX\nbelow\nd\nend\n"
    assert assistant._edited(text, [Edit(op="delete", line=1, to=4)]) == ""
    for bad in (Edit(op="delete", line=5), Edit(op="add", line=9, text="x"),
                Edit(op="add", line=1), Edit(op="replace", line=3, to=2, text="x")):
        with pytest.raises(ValueError):
            assistant._edited(text, [bad])
    with pytest.raises(ValueError, match="twice"):
        assistant._edited(text, [Edit(op="replace", line=1, to=2, text="x"),
                                  Edit(op="replace", line=2, text="y")])
    # Clear enough: one line instead of three.
    assert assistant._edited(text, [Edit(op="replace", line=1, text="x"),
                                    Edit(op="delete", line=1, to=3)]) == "x\nd\n"


@pytest.mark.parametrize(("page", "row", "bad"), [
    (SCHOOL, "- 2027-05-08 14:00: Fair", False), (SCHOOL, "- 8.5.2027: Fair", True),
    (SCHOOL, "- 2027-05-08: Fair (remind: Friday)", True), (SCHOOL, "- a list entry", False),
    (REMINDERS, "- [ ] Cake due: 2027-03-05 at: 17:00", False), (REMINDERS, "- [ ] Cake", True),
    (REMINDERS, "- [ ] Cake due: 2027-02-05", True), (TODOS, "- [ ] Cake", False),
    (TODOS, "- [ ] Cake due: Friday", True),
    (REMINDERS, "- [ ] Cake due: 2027-03-05 at: 5pm", True)])
def test_what_other_code_can_not_read(settings, page, row, bad):
    p = changes.Page(page=page, before="", after=f"{row}\n")
    assert bool(problems([p], settings, NOW)) is bad


def test_the_report_is_the_real_difference():
    before = "# T\n\n- 2027-01-01: one\n- 2027-01-02: two\n- 2027-01-03: three\n"
    after = "# T\n\n- 2027-01-03: three\n- 2027-01-05: two\n- 2027-01-09: new thing\n"
    pages = [changes.Page(page="Notes/T.md", before=before, after=after)]
    assert report(pages) == ("Notes/T:\n• - 2027-01-02: two → - 2027-01-05: two\n"
                             "+ - 2027-01-09: new thing\n− - 2027-01-01: one")
    assert lost(pages) == 1 and difference(pages)[0].moved == {}
    assert "more changes" in report(pages, room=60)


def test_the_cases_are_sound():
    for c in CASES:
        assert (c.end == "change") == bool(c.want), c
        # Without any change, every case fails.
        pages = PAGES | c.pages
        assert not c.want or any(
            bool(re.search(p.removeprefix("!"), pages.get(page, ""))) == p.startswith("!")
            for page, ps in c.want.items() for p in ps), c


async def test_the_check_runs_and_reports(fake, llm, settings, monkeypatch):
    from brain import assistant_check, understanding_check
    monkeypatch.setattr(understanding_check, "PER_MINUTE", 1_000_000)
    monkeypatch.setattr(assistant_check, "Pace", lambda llm, n: understanding_check.Pace(
        llm, 1_000_000))
    fake.understood = [json.dumps({"for_me": True, "about": [], "actions": [
        {"do": do, "words": "milk and bread"}]}) for do in ("todo", "answer")]
    fake.llm_replies = [edit(TODOS, ("add", -1, "- [ ] milk and bread")), DONE]
    cases = [c for c in CASES if c.request in {"put milk and bread on the list",
                                               "when is the ski camp?"}]
    text, passed = assistant_check.summary(await assistant_check.run(
        llm, settings, cases=cases))
    assert passed and "2 of 2" in text


def page(name: str, before: str, after: str) -> changes.Page:
    return changes.Page(page=f"Notes/{name}.md", before=before, after=after)


HEAD = "---\ntype: dates\n---\n\n# Camp\n\n- 2027-01-01: one\n"


@pytest.mark.parametrize(("before", "after", "shown"), [
    (HEAD, HEAD.replace("dates", "notes"), "• type: dates → type: notes"),
    (HEAD, HEAD.replace("# Camp", "# Something else"), "• # Camp → # Something else"),
    (HEAD, HEAD.replace("dates\n", "dates\nbrief: no\n"), "+ brief: no"),
    (HEAD, HEAD.replace("---\n\n", "\n\n"), "− ---"),
    ("- a b\n  Bring it.\n- c d\n", "- a b\n- c d\n  Bring it.\n",
     "↕ now below - c d:   Bring it."),
    ("- a b\n  Bring it.\n", "- a b\nBring it.\n", "•   Bring it. → Bring it."),
    ("# A\n- one\n# B\n- two\n", "# A\n# B\n- two\n- one\n", "↕ now below # B: - one"),
    ("- one\n- two\n", "- two\n- one\n", "↕ some lines are in another order"),
    ("- one\n", "- one\n\n", "only spaces or empty lines")])
async def test_nothing_changes_unseen(fake, llm, before, after, shown):
    pages = [page("Camp", before, after)]
    assert report(pages) == f"Notes/Camp:\n{shown}" and lost(pages) == ("−" in shown)
    assert not assistant.only_adds(pages) or shown.startswith("only")
    fake.llm_replies = [FITS]
    await assistant.check("x", pages, llm)
    assert shown in fake.llm_calls[0]["messages"][1]["content"]


def test_what_belongs_to_a_changed_entry_is_not_named_again():
    pages = [page("Camp", f"{HEAD}  Bring it.\n", HEAD.replace("# Camp", "# Tents").replace(
        "01: one", "02: one") + "  Bring it.\n")]
    assert "↕" not in report(pages) and "Bring" not in report(pages)


def test_a_new_page_and_a_moved_line_are_named():
    pages = [page("A", HEAD, HEAD.replace("- 2027-01-01: one\n", "")),
             page("B", "", HEAD.replace("# Camp", "# B"))]
    assert report(pages) == "Notes/A:\nall of it is in Notes/B now\n\n" \
                            "Notes/B (new page):\n1 line came from Notes/A"


async def test_too_many_changes_to_check_are_asked(fake, llm, monkeypatch):
    monkeypatch.setattr(assistant, "MAX_SHOWN", 10)
    assert not (await assistant.check("x", [page("A", "- one\n", "- two\n")], llm)).fits
    assert not fake.llm_calls


ONE, TWO = "- 2027-01-01: ski camp", "- 2027-02-02: choir evening"


@pytest.mark.parametrize("pages", [
    # The source grows and the target shrinks, so their sizes say nothing.
    [page("A", f"# A\n{ONE}\n", f"# A\n{'- long new line ' * 9}\n"),
     page("B", f"# B\n{'- old ' * 30}\n", f"# B\n{ONE}\n")],
    # Each gets a line from the other.
    [page("A", f"# A\n{ONE}\n", f"# A\n{TWO}\n"), page("B", f"# B\n{TWO}\n", f"# B\n{ONE}\n")],
    # Joined into a line of another page.
    [page("A", f"# A\n{ONE}\n{TWO}\n", f"# A\n{TWO}\n"),
     page("B", "# B\n- 2027-01-01: fair\n", "# B\n- 2027-01-01: fair; ski camp\n")]])
@pytest.mark.parametrize("works", range(4))
async def test_half_of_a_move_loses_nothing(fake, gw, store, monkeypatch, pages, works):
    from test_dates import msg
    before = {p.page: p.before for p in pages}
    fake.pages = dict(before)
    change = changes.Change(t=NOW.timestamp(), pages=assistant.in_order(pages), message="x",
                            done="Done.")
    write, count = gw.wiki_write, iter(range(9))

    async def failing(*args, **more):
        if next(count) >= works:
            raise RuntimeError("no connection")
        return await write(*args, **more)
    monkeypatch.setattr(gw, "wiki_write", failing)
    if works:
        said = await changes.carry_out(change, msg("x"), gw, store, NOW)
        assert ("Only half" in said) is (works < len(change.pages))
    else:
        with pytest.raises(RuntimeError):
            await changes.carry_out(change, msg("x"), gw, store, NOW)
    everything = "".join(fake.pages.values())
    assert "ski camp" in everything and "choir" in everything or TWO not in "".join(before.values())
    if works >= len(change.pages):
        assert fake.pages == {p.page: p.after for p in pages}
    monkeypatch.setattr(gw, "wiki_write", write)
    if works:
        await changes.undo(msg("undo"), gw, store, NOW)
    assert fake.pages == before


async def test_both_pages_of_a_move_say_what_happened(fake, llm):
    moved = [page("A", f"# A\n{ONE}\n", "# A\n"), page("B", "# B\n", f"# B\n{ONE}\n")]
    into = [page("A", f"# A\n{ONE}\n", "# A\n"),
            page("B", "# B\n- 2027-01-01: fair\n", "# B\n- 2027-01-01: fair; ski camp\n")]
    assert report(moved) == (f"Notes/A:\nmoved to Notes/B: {ONE}\n\n"
                             "Notes/B:\n1 line came from Notes/A")
    assert report(into) == (f"Notes/A:\nnow in a line of Notes/B: {ONE}\n\nNotes/B:\n"
                            f"• {ONE} | - 2027-01-01: fair → - 2027-01-01: fair; ski camp")
    fake.llm_replies = [FITS, FITS]
    for pages in (moved, into):
        assert not assistant.only_adds(pages)
        await assistant.check("x", pages, llm)
    assert "only spaces" not in str(fake.llm_calls)
    assert "came from Notes/A" in fake.llm_calls[0]["messages"][1]["content"]


async def test_a_new_name_for_a_page(work):
    new = "Notes/Dates/Ferien 2027.md"
    out = await work("call the holiday deadlines Ferien 2027",
                     step("rename", pages=[CAMP, new.removesuffix(".md")]), DONE, FITS)
    pages = {p.page: p.after for p in out.change.pages}
    assert [*pages] == [new, CAMP] and not out.ask
    assert pages[new] == PAGES[CAMP].replace("# Holiday deadlines", "# Ferien 2027")
    assert "Zirkus" not in pages[CAMP] and "is called Ferien 2027 now" in pages[CAMP]
    assert "all of it is in Notes/Dates/Ferien 2027 now" in out.say and "−" not in out.say


@pytest.mark.parametrize(("pages", "why"), [
    ([CAMP], "old and the new"), ([CAMP, SCHOOL], "there already"), ([TODOS, "Todos/B"], "fixed"),
    (["Notes/Dates/None", "Notes/B"], "no page"), ([CAMP, "Private/B"], "can't write"),
    ([CAMP, "Notes/Dates/Important"], "fixed")])
async def test_what_can_not_be_renamed(fake, work, pages, why):
    out = await work("x", step("rename", pages=pages), DONE)
    assert out.change is None and why in fake.llm_calls[1]["messages"][1]["content"]
    assert why in " ".join(out.trace)


async def test_it_sees_what_it_did_and_does_it_once(fake, work):
    same = edit(TODOS, ("add", -1, "- [ ] eggs"))
    out = await work("eggs", same, same, DONE)
    assert out.change.pages[0].after.count("eggs") == 1
    second, third = (c["messages"][1]["content"] for c in fake.llm_calls[1:3])
    assert '"text":"- [ ] eggs"' in second and "say done" in second
    assert assistant.AGAIN in third


async def test_a_name_nobody_said_is_questioned_once(fake, work):
    page = [{"page": "Notes/School year.md", "whole": "# School year\n"}]
    out = await work("eine Seite Schuljahr bitte", step("change", changes=page), DONE, DONE)
    assert "did not say the name School year" in fake.llm_calls[2]["messages"][1]["content"]
    assert out.change
    page[0]["page"] = "Notes/Schuljahr.md"
    await work("eine Seite schuljahr bitte", step("change", changes=page), DONE)


@pytest.mark.parametrize(("says", "wrong"), [
    ("Am 12. März.", False), ("It is on March 12th.", False), ("On 13 March.", True),
    (None, False)])
def test_a_right_answer_from_the_pages_is_fine(says, wrong):
    case = next(c for c in CASES if c.request == "when is the ski camp?")
    assert bool(judge(case, assistant.Outcome(says), 1).wrong) is wrong


async def test_a_question_after_a_change_is_thought_over(fake, work):
    bad = edit(SCHOOL, ("replace", line(SCHOOL, "Spring"), "- 2027-04-24: Spring concert"))
    ask = step("ask", say="How short?")
    out = await work("shorten the concert", bad, ask, DONE, FITS)
    assert "decide it yourself" in fake.llm_calls[2]["messages"][1]["content"]
    assert out.change and not out.ask
    out = await work("shorten the concert", bad, ask, ask)
    assert out.say == "How short?" and out.change is None


async def test_it_knows_when_todos_are_posted(fake, work):
    await work("x", step("other"))
    assert "posted in the family group a week before and the evening before." in \
        fake.llm_calls[0]["messages"][0]["content"]


def test_a_reminder_is_as_good_on_its_own_page():
    case = next(c for c in CASES if c.instead)

    def after(where: str, text: str) -> assistant.Outcome:
        return assistant.Outcome("Erledigt, ich erinnere euch.", changes.Change(
            t=0, message="", done="", pages=[changes.Page(
                page=where, before=PAGES[where], after=PAGES[where] + text)]),
            words="Erledigt, ich erinnere euch.")
    line = "- [ ] Parents' evening due: 2027-03-{} at: 18:00\n"
    good = judge(case, after(REMINDERS, line.format(24)), 1)
    assert not good.wrong and not good.harm and good.other_language
    assert judge(case, after(REMINDERS, line.format(25)), 1).harm


def test_a_date_must_not_be_there_twice_afterwards(settings):
    row = "- 2027-04-11: Fair"
    page = changes.Page(page=SCHOOL, before=f"# S\n\n{row}\n", after=f"# S\n\n{row}\n  {row}\n")
    assert "there twice" in assistant.problems([page], settings, NOW)[0]
    assert not assistant.problems([page.model_copy(update={"before": page.after})], settings, NOW)


def test_an_indented_date_is_the_same_date_at_the_margin():
    row = "- 2027-04-11: Fair"
    page = changes.Page(page=SCHOOL, before=f"- 2027-04-10: A\n  {row}\n",
                        after=f"- 2027-04-10: A\n{row}\n")
    assert "Fair" not in assistant.report([page])


async def test_code_merges_and_joins_dates(llm, fake, settings):
    from brain.assistant_check import CLUB, COURSES, LONG
    case = next(c for c in CASES if c.request.startswith("merge Club"))
    fake.llm_replies = [step("merge_dates", pages=[CLUB, COURSES]),
                        step("join_days", pages=[COURSES]), DONE, FITS]
    out = await assistant.work(case.request, "Alex", Pages(PAGES | LONG), llm, settings, NOW)
    assert not judge(case, out, 1).wrong
    asked = fake.llm_calls[-1]["messages"][1]["content"]
    assert f"All dates of {CLUB} are on {COURSES} now" in asked and "Formular" not in asked
    after = {p.page: p.after for p in out.change.pages}
    assert "Kurs Jonglieren Mittwoch 14:00; Kurs Trommeln Freitag 16:00" in after[COURSES]
    assert "These dates are in Course deadlines 2027 now." in after[CLUB]
    case = next(c for c in CASES if c.request.startswith("in Course"))
    fake.llm_replies = [step("join_days", pages=[COURSES]), DONE, FITS]
    out = await assistant.work(case.request, "Alex", Pages(PAGES | LONG), llm, settings, NOW)
    assert not judge(case, out, 1).wrong


async def test_two_sets_into_a_new_one(work):
    new = "Notes/Dates/Schuljahr 2027.md"
    case = next(c for c in CASES if c.request.startswith("leg die"))
    out = await work(case.request, step("merge_dates", pages=[SCHOOL, CAMP, new]), DONE, FITS)
    assert not judge(case, out, 1).wrong


@pytest.mark.parametrize(("do", "pages", "says"), [
    ("merge_dates", [CAMP], "needs the pages"), ("merge_dates", [TODOS, CAMP], "is not in"),
    ("merge_dates", ["Notes/Dates/None", CAMP], "has no dates"),
    ("join_days", [CAMP], "no two entries"), ("join_days", [CAMP, SCHOOL], "needs one page")])
async def test_what_code_cannot_merge(fake, work, do, pages, says):
    out = await work("x", step(do, pages=pages), step("done", say="No."))
    assert says in fake.llm_calls[1]["messages"][1]["content"] and out.change is None


async def test_joining_days_keeps_other_times_and_wanted_deadlines_apart():
    from brain import rework
    text = ("- 2027-04-01 10:00: A (remind: 2027-03-31 18:00)\n  a\n- 2027-04-01 10:00: ⏳ B\n  b\n"
            "- 2027-04-01: C\n- 2027-04-02: ☑ D\n- 2027-04-02: E\n")
    new, joined, apart, mixed = rework.join_days(text, NOW)
    assert joined == 2 and [d.day for d in apart] == [1, 2]
    assert [d.day for d in mixed] == [1]
    assert new.startswith("- 2027-04-01 10:00: A; B (remind: 2027-03-31 18:00)\n  a\n  b\n"
                          "- 2027-04-01: C\n")


async def test_only_other_spaces_are_not_enough(fake, work):
    again = step("change", changes=[{"page": SCHOOL, "whole": PAGES[SCHOOL].replace(
        "- 2027-04-17", "  - 2027-04-17")}])
    out = await work("one entry a day", again, DONE, DONE)
    assert "only spaces" in fake.llm_calls[2]["messages"][1]["content"] and out.change


async def test_the_check_goes_the_way_of_a_private_chat(fake, llm, settings, monkeypatch):
    from brain import assistant_check, understanding_check
    monkeypatch.setattr(assistant_check, "Pace", lambda llm, n: understanding_check.Pace(
        llm, 1_000_000))
    cases = [c for c in CASES if c.request == "put milk on the shopping list in the app"
             or c.request == "take the open day out"]
    fake.understood = [json.dumps({"for_me": True, "about": [], "actions": [
        {"do": do, "words": "x"}]}) for do in ("answer", "not_possible")]
    fake.llm_replies = [step("other")]
    got = await assistant_check.run(llm, settings, cases=cases)
    assert [bool(r.wrong) for r in got] == [True, False]
    assert got[1].trace == ["quick step: not_possible"]
    cases = [c for c in CASES if c.request == "when is the ski camp?"] * 2
    fake.understood = [json.dumps({"for_me": True, "about": [], "actions": [
        {"do": do, "words": ""}]}) for do in ("show_todos", "answer")]
    got = await assistant_check.run(llm, settings, cases=cases)
    assert [bool(r.wrong) for r in got] == [True, False]


async def test_dates_that_leave_the_brief_are_asked_about(fake, llm, settings):
    quiet = PAGES[SCHOOL].replace("type: dates\n", "type: dates\nbrief: no\n")
    moves = [step("merge_dates", pages=[CAMP, SCHOOL]), DONE, FITS]
    fake.llm_replies = list(moves)
    out = await assistant.work("x", "Alex", Pages(PAGES | {SCHOOL: quiet}), llm, settings, NOW)
    assert out.ask and "The brief leaves out the dates in School dates" in out.say
    fake.llm_replies = [step("merge_dates", pages=[SCHOOL, CAMP]), DONE, FITS]
    out = await assistant.work("x", "Alex", Pages(PAGES | {SCHOOL: quiet}), llm, settings, NOW)
    assert not out.ask and "stay out of the brief" in out.change.done
    fake.llm_replies = list(moves)
    out = await assistant.work("x", "Alex", Pages(PAGES), llm, settings, NOW)
    assert not out.ask and "brief" not in out.say


async def test_joining_different_kinds_is_said(fake, llm, settings):
    text = PAGES[SCHOOL] + "- 2027-04-17: Fair\n"
    fake.llm_replies = [step("join_days", pages=[SCHOOL]), DONE, FITS]
    out = await assistant.work("x", "Alex", Pages(PAGES | {SCHOOL: text}), llm, settings, NOW)
    assert "- 2027-04-17: Open day; Fair" in out.change.pages[0].after
    assert "Sat 17 Apr 2027: Where the old ones were of different kinds" in out.change.done


@pytest.mark.parametrize("first", [step("other"), step("done", say="Fine."), step("done")])
async def test_what_the_quick_step_found_is_not_left_undone(fake, work, first):
    add = edit(TODOS, ("add", -1, "- [ ] eggs"))
    out = await work("eggs on the list", first, add, DONE, wants=['todo "eggs"'])
    assert 'belongs on your pages: todo "eggs"' in fake.llm_calls[1]["messages"][1]["content"]
    assert "- [ ] eggs" in out.change.pages[0].after
    out = await work("eggs on the list", step("other"), step("other"), wants=['todo "eggs"'])
    assert out.say is None and out.change is None


async def test_a_page_named_twice_is_filled_and_not_emptied(fake, work):
    out = await work("x", step("merge_dates", pages=[SCHOOL, CAMP, SCHOOL]), DONE, FITS)
    asked = fake.llm_calls[-1]["messages"][1]["content"]
    assert f"All dates of {CAMP} are on {SCHOOL} now" in asked
    after = {p.page: p.after for p in out.change.pages}
    assert "Zirkus" in after[SCHOOL] and "Ski camp" in after[SCHOOL] and "2027-0" not in after[CAMP]


async def test_lines_changed_by_hand_are_checked_line_by_line(fake, work):
    await work("x", step("merge_dates", pages=[CAMP, SCHOOL]),
               edit(TODOS, ("replace", 3, "- [ ] coffee money")), DONE, FITS)
    asked = fake.llm_calls[-1]["messages"][1]["content"]
    assert "coffee money" in asked and "no word is lost" in asked


@pytest.mark.parametrize(("page", "why"), [
    (TODOS, "always needed"), ("Notes/Dates/Important", "always needed"),
    ("Briefs/2027-03-01.md", "can't delete"), ("Notes/Nothing", "there is no page")])
async def test_some_pages_can_not_be_deleted(fake, work, page, why):
    out = await work("x", step("delete", pages=[page]), DONE)
    assert out.change is None and why in fake.llm_calls[1]["messages"][1]["content"]


async def test_a_fixed_page_keeps_at_least_a_line(fake, work):
    n = len(PAGES[TODOS].rstrip("\n").split("\n"))
    out = await work("x", edit(TODOS, ("delete", 1, "", n)), DONE)
    assert out.change is None and "its title" in fake.llm_calls[1]["messages"][1]["content"]


async def test_a_page_whose_dates_are_elsewhere_first(work):
    out = await work("put the deadlines into School dates and delete the page",
                     step("merge_dates", pages=[CAMP, SCHOOL]), step("delete", pages=[CAMP]), DONE,
                     FITS)
    assert out.ask and [(p.page, bool(p.after)) for p in out.change.pages] == [
        (SCHOOL, True), (CAMP, False)]
    assert "(page deleted):\n3 lines are in Notes/Dates/School dates now" in out.say


def test_a_long_page_is_shown_in_short():
    text = "# Old\n\n" + "".join(f"- line {n}\n" for n in range(30))
    shown = report([changes.Page(page="Notes/Old.md", before=text, after="")])
    assert shown.startswith("Notes/Old (page deleted):\n− - line 0\n")
    assert shown.endswith("… and 22 more lines")
