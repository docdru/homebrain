"""Registration deadlines: dates until someone wants the offer, then todos too."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from brain.facts import gather, render
from homebrain_contracts import InboundMessage

from brain import chat, dates, papers

TODAY = datetime.now(ZoneInfo("Europe/Berlin")).date()
TODOS = "Todos/Family.md"
CARE = "Notes/Dates/Holiday care.md"
DEADLINES = "Notes/Dates/Deadlines.md"


def day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def found(*items: tuple[str, str, int | None], title: str = "Holiday care", **more) -> str:
    return json.dumps({"summary": "A plan.", "title": title, "items": [
        {"kind": k, "title": t, "date": None if n is None else day(n)} for k, t, n in items],
        **more})


PLAN = found(("deadline", "Registration: winter week 1", 14),
             ("deadline", "Registration: winter week 2", 14),
             ("deadline", "Registration: summer week", 90),
             ("important", "Closed", 30), ("optional", "Open day", 40))


def msg(text: str = "", files: tuple[str, ...] = (), group: bool = False, **more
        ) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", sender_id="s-alex", text=text, in_group=group,
                          timestamp=0, files=[{"name": f, "pdf": True} for f in files], **more)


@pytest.fixture
def say(fake, gw, llm, settings, store):
    async def _say(text: str = "", files: tuple[str, ...] = (), **more) -> str | None:
        return await chat.handle(msg(text, files, **more), gw, llm, settings, store)
    fake.shared_texts[(1, "files", 0)] = "text"
    fake.pages[TODOS] = "# Todos\n- [ ] Old one\n"
    return _say


def lines(fake, page: str) -> list[str]:
    return [ln for ln in fake.pages.get(page, "").splitlines() if ln.startswith("- ")]


async def facts_text(gw, llm, settings, store, ahead: int = 0) -> str:
    return render(await gather(gw, llm, settings, store, TODAY + timedelta(days=ahead)),
                  settings.tz)


async def test_one_page_with_all_kinds(fake, say, gw, llm, settings, store):
    fake.llm_replies = [PLAN]
    reply = await say(files=("plan.pdf",))
    assert "1. ⏳" in reply and '"want 1 2" puts them on the todo list' in reply
    assert "5 dates in Notes/Dates/Holiday care" in await say("save all")
    assert lines(fake, CARE) == [
        f"- {day(14)}: ⏳ Registration: winter week 1",
        f"- {day(14)}: ⏳ Registration: winter week 2",
        f"- {day(30)}: Closed", f"- {day(40)}: 💡 Open day",
        f"- {day(90)}: ⏳ Registration: summer week"]
    assert lines(fake, TODOS) == ["- [ ] Old one"]
    text = await facts_text(gw, llm, settings, store)
    assert "closes in 14 days" in text and "winter week 1; Registration: winter week 2" in text
    assert "closes in 3 days" in await facts_text(gw, llm, settings, store, 11)
    for ahead, shown in ((1, "winter"), (14, "winter"), (40, "Open day")):
        assert shown not in await facts_text(gw, llm, settings, store, ahead)
    assert "Closed" in await facts_text(gw, llm, settings, store, 30)


async def test_want_by_number_then_the_rest(fake, say, gw, llm, settings, store):
    fake.llm_replies = [PLAN]
    await say(files=("plan.pdf",))
    reply = await say("want 1 2")
    assert "2 todos in Todos/Family" in reply and '3 more in the list; "save all"' in reply
    assert lines(fake, TODOS)[1] == (
        f"- [ ] Registration: winter week 1 (Holiday care) due: {day(14)}")
    assert lines(fake, CARE)[0] == f"- {day(14)}: ☑ Registration: winter week 1"
    await say("save all")
    assert "closes in" not in await facts_text(gw, llm, settings, store)
    # Sharing it again neither opens it again nor adds a second todo.
    fake.llm_replies = [PLAN]
    await say(files=("plan.pdf",))
    await say("save all")
    assert len(lines(fake, CARE)) == 5 and lines(fake, CARE)[0].count("☑") == 1


async def test_want_by_name(fake, say):
    fake.llm_replies = [PLAN]
    await say(files=("plan.pdf",))
    assert '"want 1 2" takes all of them' in await say("want winter")
    await say("save all")
    before = dict(fake.pages)
    reply = await say("Wir wollen die winter week")
    assert "That fits 2" in reply and fake.pages == before
    assert "On the todo list" in await say("yes")
    assert len(lines(fake, TODOS)) == 3 and fake.pages[CARE].count("☑ Reg") == 2
    assert "Undone" in await say("undo")
    assert fake.pages == before
    assert "On the todo list" in await say("want summer", group=True)  # one: at once
    assert lines(fake, TODOS)[1:] == [
        f"- [ ] Registration: summer week (Holiday care) due: {day(90)}"]


@pytest.mark.parametrize("text", ["want pizza", "want 1 2", "we want to go home", "want 2027"])
async def test_other_wishes_are_left_alone(fake, say, text):
    fake.pages[CARE] = f"- {day(20)}: ⏳ Registration: week 1 of 2\n"
    before = dict(fake.pages)
    assert await say(text, group=True) is None
    assert fake.pages == before


async def test_a_single_one_goes_to_the_shared_page(fake, say):
    fake.llm_replies = [found(("deadline", "Registration: chess", 20), ("todo", "Pay", 5),
                              ("deadline", "Register some time", None))]
    reply = await say(files=("letter.pdf",))
    assert "2. ☐ Pay" in reply and "3. ☐ Register some time" in reply
    await say("save all with reminders")
    assert lines(fake, DEADLINES) == [f"- {day(20)}: ⏳ Registration: chess (Holiday care)"]
    assert dates.reserved("deadlines")


async def test_the_family_corrects_the_kind(fake, say):
    fake.llm_replies = [found(("todo", "Register: chess", 20), ("deadline", "Return form", 5))]
    await say(files=("letter.pdf",))
    await say("save 1 as deadline")
    assert "⏳ Register: chess" in fake.pages[DEADLINES]
    await say("save 2 as important")
    assert "Return form" in fake.pages["Notes/Dates/Important.md"]
    assert "⏳" not in lines(fake, "Notes/Dates/Important.md")[0]


@pytest.mark.parametrize("text,want", [
    ("want 1 2", {"only": {1, 2}, "want": True}), ("wir wollen 1-3", {"only": {1, 2, 3}}),
    ("save 2 as deadline", {"only": {2}, "as_deadlines": True}),
    ("speichere alle als Fristen", {"as_deadlines": True}),
    ("want milk", None), ("want 2 pizzas", None), ("save 1 as deadline and 2 as important", None)])
def test_choice(text, want):
    c = papers.choice(text)
    assert (c is None) == (want is None)
    for key, value in (want or {}).items():
        assert getattr(c, key) == value


def test_signs_are_read_kept_and_never_taken_from_a_file():
    page = dates.parse_page("Notes/Dates/A.md", "- 2027-01-10: ⏳\ufe0f Camp (remind: 2027-01-08 "
                            "18:00)\n- 2027-01-11: ✅ Done\n- 2027-01-12: 📅 Fixed\n")
    assert [(d.sign, d.title) for d in page.dates] == [("⏳", "Camp"), ("☑", "Done"), ("", "Fixed")]
    assert page.dates[0].line == "- 2027-01-10: ⏳ Camp (remind: 2027-01-08 18:00)"
    assert dates.clean("⏳ 💡 Camp") == "Camp"


def test_an_updated_file_keeps_the_signs():
    page = dates.parse_page("Notes/Dates/A.md", f"- {day(5)}: 💡 Fair\n- {day(9)}: Old\n")
    offer = dates.Offer(t=0, file="a", name="A", source="A",
                        lines=[f"- {day(5)}: Fair", f"- {day(9)}: New"])
    assert dates._merge(page, offer, TODAY)[0] == [f"- {day(5)}: 💡 Fair", f"- {day(9)}: New"]


async def test_a_dates_file_marks_deadlines(fake, say):
    fake.llm_replies = [
        json.dumps({"wanted": True, "name": "Clubs", "documents": []}),
        json.dumps({"title": "Clubs", "items": [
            {"title": "Registration deadline: chess", "date": day(20), "deadline": True}]})]
    reply = await say(f"make a dates file called Clubs:\nchess until {day(20)}")
    assert "⏳ Registration deadline: chess" in reply
    await say("save dates")
    assert lines(fake, "Notes/Dates/Clubs.md") == [
        f"- {day(20)}: ⏳ Registration deadline: chess"]


def test_an_open_deadline_is_mentioned_also_if_another_page_has_it_as_important():
    def page(name: str, sign: str) -> dates.DateSet:
        return dates.parse_page(f"Notes/Dates/{name}.md", f"- {day(14)}: {sign}Ski camp\n")
    important, still_open, taken = page("A", ""), page("B", "⏳ "), page("C", "☑ ")
    assert len(dates.closing([important, still_open], TODAY)) == 1
    assert len(dates.for_brief([important, still_open])) == 1
    assert dates.closing([important, still_open, taken], TODAY) == []


async def test_wanting_an_optional_date_makes_it_important(fake, say):
    fake.llm_replies = [PLAN]
    await say(files=("plan.pdf",))
    assert "The optional one is important now, so the brief shows it" in await say("want 5")
    assert lines(fake, CARE) == [f"- {day(40)}: Open day"] and len(lines(fake, TODOS)) == 1
