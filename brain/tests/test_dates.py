from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from brain.dates import DateSet, for_question, parse_page
from brain.facts import gather, render
from homebrain_contracts import InboundMessage

from brain import chat, dates

TZ = ZoneInfo("Europe/Berlin")
TODAY = datetime.now(TZ).date()
PAGE = "Notes/Dates/Waste.md"


def day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def ics(*rows: tuple, name: str | None = "Waste", **more) -> dict:
    """(day offset, title, reminders…) for whole days, as the gateway returns them."""
    return {"name": name, "first": day(min(r[0] for r in rows)) if rows else None,
            "dates": [{"title": t, "start": day(n), "end": day(n + 1), "reminders": list(rem)}
                      for n, t, *rem in rows], **more}


def msg(text: str = "", files: tuple[str, ...] = (), group: bool = False, id_: int = 1,
        sender: str = "Alex") -> InboundMessage:
    return InboundMessage(id=id_, sender=sender, text=text, timestamp=0, in_group=group,
                          sender_id=f"s-{sender.lower()}",
                          files=[{"name": f, "calendar": f.endswith(".ics")} for f in files])


@pytest.fixture
def say(gw, llm, settings, store):
    async def _say(m: InboundMessage | str) -> str | None:
        return await chat.handle(msg(m) if isinstance(m, str) else m, gw, llm, settings, store)
    return _say


def lines(fake, page: str = PAGE) -> list[str]:
    return [ln for ln in fake.pages[page].splitlines() if ln.startswith("- ")]


@pytest.mark.parametrize("group", [True, False])
async def test_shown_first_and_saved_only_after_a_yes(fake, say, group):
    fake.shared_dates[1, 0] = ics((7, "Paper", f"{day(6)}T19:00:00"), (14, "Paper"), (9, "Glass"))
    before = dict(fake.pages)
    reply = await say(msg(files=("waste.ics",), group=group))
    assert "waste.ics: 3 dates" in reply and "• Paper: 2 dates, next" in reply
    assert "1 date has a reminder" in reply
    assert fake.pages == before
    # Someone else's yes doesn't count.
    assert "no dates from you" in await say(msg("save dates", group=group, sender="Sam"))
    assert "Saved 3 dates in Notes/Dates/Waste" in await say(msg("save dates", group=group))
    assert lines(fake) == [f"- {day(7)}: Paper (remind: {day(6)} 19:00)", f"- {day(9)}: Glass",
                           f"- {day(14)}: Paper"]
    assert "no dates from you" in await say(msg("save dates", group=group))
    assert fake.llm_calls == []


async def test_plain_yes_and_no_work_when_spoken_to(fake, say, settings):
    fake.shared_dates[1, 0] = ics((7, "Paper"), (8, "Glass"))
    await say(msg(files=("waste.ics",), group=True))
    assert await say(msg("ja", group=True)) is None  # that may be for someone else
    assert "didn't save" in await say(msg("Brain, nein", group=True))
    await say(msg(files=("waste.ics",)))
    assert "Saved 2" in await say("Ja!")
    fake.llm_replies = ["Hm?"]
    assert await say("ja") == "Hm?"  # nothing waiting: an ordinary message


async def test_an_updated_file_replaces_only_the_days_it_covers(fake, say):
    fake.pages[PAGE] = (
        '---\ntype: dates\nsource: "Waste"\n---\n\n# Waste\n\nBins go left.\n\n'
        f"- {day(-3)}: Paper\n- {day(2)}: Paper\n- {day(10)}: Paper\n- {day(12)}: Glass\n"
        f"- {day(90)}: Paper\n\nAsk the town if unsure.\n")
    fake.shared_dates[1, 0] = ics((7, "Metal"), (10, "Paper"), (13, "Glass"))
    reply = await say(msg(files=("waste (1).ics",)))
    assert "I already have Waste: 2 new, 1 no longer in the file" in reply
    assert "3 others stay" in reply
    assert "2 new, 1 removed, 3 kept" in await say("save dates")
    assert [ln[2:].split(":")[0] for ln in lines(fake)] == [
        day(n) for n in (-3, 2, 7, 10, 13, 90)]
    assert "Bins go left." in fake.pages[PAGE] and "Ask the town" in fake.pages[PAGE]
    # The same file again changes nothing.
    before = fake.pages[PAGE]
    assert "0 new, 0 no longer" in await say(msg(files=("waste.ics",)))
    await say("save dates")
    assert fake.pages[PAGE] == before


async def test_own_name_is_found_again_by_the_files_name(fake, say):
    fake.shared_dates[1, 0] = ics((7, "Paper"), (8, "Glass"), name=None)
    await say(msg(files=("export-77.ics",)))
    assert "Notes/Dates/Bins 2027" in await say("save dates as Bins: 2027")
    assert "I already have Bins 2027" in await say(msg(files=("export-77 (2).ics",)))


async def test_single_events_from_a_phone_do_not_share_a_page(fake, say):
    for i, title in enumerate(["Dentist", "School fair"], 1):
        fake.shared_dates[i, 0] = ics((7 * i, title), name="Calendar")
        await say(msg(files=("event.ics",), id_=i))
    assert (await say("yes")).count("Saved 1 date in") == 2
    assert {"Notes/Dates/Dentist.md", "Notes/Dates/School fair.md"} <= set(fake.pages)


async def test_what_cannot_be_read_is_said(fake, say):
    fake.shared_dates[1, 0] = "it is not a readable calendar file"
    fake.shared_dates[1, 1] = ics((-9, "Old"), unreadable=2)
    fake.shared_dates[1, 2] = ics((5, "A"), (6, "B"), until=day(500), unreadable=1)
    reply = await say(msg(files=("bad.ics", "old.ics", "ok.ics")))
    assert "could not read bad.ics: it is not a readable" in reply
    assert "old.ics has no dates from today on.\n(2 entries in it I could not read.)" in reply
    assert "goes on after" in reply and "(1 entry in it" in reply


async def test_other_files(fake, say):
    assert await say(msg(files=("photo.jpg",), group=True)) is None
    assert await say(msg("look!", files=("photo.jpg",), group=True)) is None
    assert await say(msg(files=("letter.pdf",))) == dates.ONLY_CALENDARS
    assert await say(msg("Brain, read this", files=("letter.pdf",), group=True)
                     ) == dates.ONLY_CALENDARS
    assert "Added to" in await say(msg("todo: frame it", files=("photo.jpg",), group=True))
    assert fake.llm_calls == []


async def test_a_command_with_a_calendar_file_does_both(fake, say):
    fake.shared_dates[1, 0] = ics((7, "Paper"))
    reply = await say(msg("todo: buy bags", files=("waste.ics",)))
    assert reply.startswith("Added to") and "waste.ics: 1 date," in reply


async def test_text_from_the_file_cannot_become_markup_or_a_reminder(fake, say):
    fake.shared_dates[1, 0] = ics(
        (7, "[[Page]] @alex <!-- x --> `y`\n- [ ] do due: 2027-01-01 (remind: 2027-01-01 08:00)"))
    await say(msg(files=("x.ics",)))
    await say("save dates as X")
    text = fake.pages["Notes/Dates/X.md"]
    [line] = lines(fake, "Notes/Dates/X.md")
    assert not set("[]<>`@") & set(line) and "- [ ]" not in text
    assert parse_page("X.md", line).dates[0].reminders == ()


async def test_offers_expire(fake, say, store):
    fake.shared_dates[1, 0] = ics((7, "Paper"))
    await say(msg(files=("waste.ics",)))
    dates.prune(store, datetime.now(TZ) + timedelta(hours=23))
    assert store.keys(dates.OFFER_PREFIX)
    dates.prune(store, datetime.now(TZ) + timedelta(hours=25))
    assert not store.keys(dates.OFFER_PREFIX)


async def test_list_and_forget(fake, say):
    assert "no saved dates" in await say("dates")
    fake.pages[PAGE] = f"# Waste\n- {day(-1)}: Paper\n- {day(3)}: Glass\n"
    assert "• Waste: 1 date to come" in await say("Termine")
    assert 'called "Bins"' in await say("forget dates Bins")
    assert "Removed 2 dates" in await say("lösche termine waste")
    assert lines(fake) == [] and "no saved dates" in await say("dates")


async def test_dates_are_in_the_facts_once_and_not_todos(fake, gw, llm, settings, store):
    fake.pages |= {PAGE: f"- {day(1)}: Paper\n- {day(2)}: Glass\n",
                   "Notes/Dates/Trip.md": f"- {day(-1)} to {day(1)}: Trip\n"
                                          f"- {day(0)} 14:30-15:30: Dentist\n- {day(1)}: paper\n"}
    text = render(await gather(gw, llm, settings, store, TODAY, with_documents=False), TZ)
    today, tomorrow = text.split("Tomorrow,")
    assert "14:30–15:30 Dentist [Trip]" in today and "all day Trip [Trip]" in today
    assert "all day Trip [Trip]" in tomorrow and tomorrow.lower().count("paper") == 1
    assert "Glass" not in text and "Open todos (1)" in text


async def test_questions_get_the_coming_dates(fake, say):
    fake.pages[PAGE] = "".join(f"- {day(7 * n)}: Paper\n- {day(7 * n + 1)}: Glass\n"
                               for n in range(-5, 20))
    await say("When is the paper collected?")
    prompt = fake.llm_calls[0]["messages"][1]["content"]
    section = prompt.split("Coming dates")[1]
    assert f"{TODAY + timedelta(days=7 * 19):%a %d %b %Y}" in section  # all of the paper ones
    assert "Glass [Waste]: " in section and "17 more until" in section
    assert "[own] Notes/Dates" not in prompt


def test_compounds_match():
    s = DateSet("Notes/Dates/W.md", "", parse_page(
        "Notes/Dates/W.md", "\n".join(f"- 2027-01-{n:02}: Papier" for n in range(1, 11))).dates)
    assert "more until" not in for_question([s], ["papierabfuhr"], date(2027, 1, 1))[0]
    assert "more until" in for_question([s], ["karton"], date(2027, 1, 1))[0]


async def test_reminders_are_posted_once_together(fake, gw, settings, store):
    fake.pages[PAGE] = ("- 2027-01-07: Paper (remind: 2027-01-06 19:00, 2027-01-07 06:00)\n"
                        "- 2027-01-07: Glass (remind: 2027-01-06 19:00)\n- 2027-01-07: Metal\n"
                        "- 2027-02-30: Nonsense (remind: 2027-01-06 19:00)\n")

    async def at(*when: int) -> int:
        return await dates.send_due(gw, settings, store, datetime(2027, 1, *when, tzinfo=TZ))

    assert await at(6, 18, 59) == 0
    assert await at(6, 19, 0) == 2
    assert fake.sent == ["⏰ Tomorrow: Glass\n⏰ Tomorrow: Paper"]
    assert await at(6, 19, 1) == 0
    assert await at(7, 6, 5) == 1 and fake.sent[-1] == "⏰ Today: Paper"
    assert await at(8, 7, 0) == 0


@pytest.mark.parametrize("text", ["save dates for the summer", "dates are fine", "termine morgen",
                                  "yes", "discard"])
def test_ordinary_chat_is_left_alone(text):
    assert chat.parse(text, "Brain") is None
