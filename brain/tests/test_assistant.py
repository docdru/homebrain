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
    assert "2 lines moved to Notes/Dates/School dates" in out.say and "−" not in out.say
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
    out = await work("clear the chat", step("forget_chat"))
    assert out.forget_chat and out.change is None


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
        assistant._edited(text, [Edit(op="delete", line=1, to=2), Edit(op="delete", line=2)])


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
        assert not c.want or any(
            bool(re.search(p.removeprefix("!"), PAGES.get(page, ""))) == p.startswith("!")
            for page, ps in c.want.items() for p in ps), c


async def test_the_check_runs_and_reports(fake, llm, settings, monkeypatch):
    from brain import assistant_check, understanding_check
    monkeypatch.setattr(understanding_check, "PER_MINUTE", 1_000_000)
    monkeypatch.setattr(assistant_check, "Pace", lambda llm, n: understanding_check.Pace(
        llm, 1_000_000))
    fake.llm_replies = [edit(TODOS, ("add", -1, "- [ ] milk and bread")), DONE, step("other")]
    cases = [c for c in CASES if c.request in {"put milk and bread on the list",
                                               "when is the ski camp?"}]
    text, passed = assistant_check.summary(await assistant_check.run(
        llm, settings, cases=cases))
    assert passed and "2 of 2" in text
