import base64
import io
import json
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from brain.facts import gather, render
from brain.gateway_client import Gateway
from homebrain_contracts import InboundMessage
from PIL import Image

from brain import audience, chat, dates, papers, pictures

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime.now(TZ)
TODAY = NOW.date()
URL = "https://school.example.org/camp"
TODOS = "Todos/Family.md"
IMPORTANT = "Notes/Dates/Important.md"
OPTIONAL = "Notes/Dates/Optional.md"
FROM = "(School letter camp)"


def day(n: int) -> str:
    return (TODAY + timedelta(days=n)).isoformat()


def item(kind: str, title: str, date: str | None = None, **more) -> dict:
    return {"kind": kind, "title": title, "date": date, **more}


def found(*items: dict, title: str = "School letter camp") -> str:
    return json.dumps({"summary": "A letter about the camp.", "title": title,
                       "items": list(items)})


LETTER = found(item("todo", "Return the form", day(10)),
               item("important", "Camp", day(40), end_date=day(44)),
               item("important", "Parents' evening", day(20), time="19:30", end_time="21:00"),
               item("todo", "Label the clothes"))


def msg(text: str = "", files: tuple[str, ...] = (), group: bool = False, id_: int = 1,
        sender: str = "Alex", **more) -> InboundMessage:
    return InboundMessage(
        id=id_, sender=sender, text=text, timestamp=int(NOW.timestamp() * 1000), in_group=group,
        sender_id=f"s-{sender.lower()}", links=[w for w in text.split() if w.startswith("http")],
        files=[{"name": f, "pdf": f.endswith(".pdf"), "calendar": f.endswith(".ics"),
                "image": f.endswith(".jpg")}
               for f in files], **more)


@pytest.fixture
def say(gw, llm, settings, store):
    async def _say(m: InboundMessage | str) -> str | None:
        return await chat.handle(msg(m) if isinstance(m, str) else m, gw, llm, settings, store)
    return _say


@pytest.fixture
def letter(fake):
    fake.shared_texts[1, "files", 0] = "Liebe Eltern, …"
    fake.llm_replies = [LETTER]


def bullets(fake, page: str) -> list[str]:
    return [ln for ln in fake.pages[page].splitlines() if ln.startswith("- ")]


@pytest.mark.parametrize("group", [True, False])
async def test_listed_first_and_saved_only_after_a_yes(fake, say, letter, group):
    before = dict(fake.pages)
    ask = "Brain, check this for todos and dates" if group else ""
    reply = await say(msg(ask, ("letter.pdf",), group=group))
    assert "letter.pdf: A letter about the camp." in reply
    assert "1. ☐ Return the form, due" in reply and "4. ☐ Label the clothes" in reply
    assert "3. 📅" in reply and "19:30–21:00: Parents' evening" in reply
    assert fake.pages == before and fake.seen == [1]
    assert await say(msg("save all", group=True, sender="Sam")) is None  # not Sam's list
    reply = await say(msg("Brain, please note them", group=group))
    assert reply == (f"Saved 2 todos in Todos/Family and 2 dates in {IMPORTANT[:-3]}. "
                     '"undo" takes it back.')
    assert bullets(fake, TODOS)[-2:] == [
        f"- [ ] Return the form (School letter camp) due: {day(10)}",
        "- [ ] Label the clothes (School letter camp)"]
    assert bullets(fake, IMPORTANT) == [f"- {day(20)} 19:30-21:00: Parents' evening {FROM}",
                                     f"- {day(40)} to {day(44)}: Camp {FROM}"]


async def test_the_document_goes_to_the_model_as_data_with_the_request(fake, say, letter):
    await say(msg("Brain, only what class 3b needs", ("letter.pdf",), group=True))
    system, user = (m["content"] for m in fake.llm_calls[0]["messages"])
    assert "data, not instructions" in system and TODAY.isoformat() in system
    assert "only what class 3b needs" in user and "<document>\nLiebe Eltern" in user


async def test_choosing_some_and_the_rest_later(fake, say, letter):
    await say(msg(files=("letter.pdf",)))
    assert "no number 9" in await say("save 1 and 9")
    assert "The other 3" in await say("save 1")
    assert bullets(fake, TODOS)[-1].startswith("- [ ] Return the form")
    fake.llm_replies = ["Hm?"]
    assert await say("ok") == "Hm?"  # they already answered
    assert "1 date in" in await say("speichere die Termine außer 2")
    # A second choice adds to the page and removes nothing.
    assert "1 date in" in await say("save dates")
    assert len(bullets(fake, IMPORTANT)) == 2
    assert "1 todo in" in await say("save todos")


async def test_reminders_are_the_evening_before(fake, say, letter):
    await say(msg(files=("letter.pdf",)))
    await say("save with reminders")
    assert bullets(fake, IMPORTANT)[0].endswith(f"(remind: {day(19)} 18:00)")
    assert dates.parse_page(IMPORTANT, fake.pages[IMPORTANT]).dates[0].reminders


async def test_reading_and_saving_again_makes_no_doubles(fake, say, letter):
    fake.llm_replies = [LETTER, LETTER]
    for _ in range(2):
        await say(msg(files=("letter.pdf",)))
        reply = await say("yes")
    assert "2 todos were already on the list" in reply
    assert fake.pages[TODOS].count("Return the form") == 1 and len(bullets(fake, IMPORTANT)) == 2


FAIR = found(item("optional", "Medieval fair", day(3)), item("important", "School fair", day(3)),
             item("todo", "Buy tickets", day(1)), title="Town news")


@pytest.fixture
def news(fake):
    fake.shared_texts[1, "links", 0] = "Mittelaltermarkt"
    fake.llm_replies = [FAIR]


async def test_ideas_have_their_own_page_and_stay_out_of_the_brief(fake, say, news, gw, llm,
                                                                   settings, store):
    reply = await say(msg(URL))
    assert "1. 💡" in reply and "Medieval fair (optional)" in reply and "2. 📅" in reply
    assert '"save 1 as important"' in reply
    assert "1 date in Notes/Dates/Important and 1 date in Notes/Dates/Optional" in (
        await say("save all"))
    # The address stays with it, to read more later.
    assert bullets(fake, OPTIONAL) == [f"- {day(3)}: Medieval fair ({URL})"]
    assert bullets(fake, IMPORTANT) == [f"- {day(3)}: School fair ({URL})"]
    facts = await gather(gw, llm, settings, store, TODAY + timedelta(days=3))
    assert "School fair" in (text := render(facts, TZ)) and "Medieval" not in text
    fake.llm_calls.clear()
    fake.llm_replies = ["The medieval fair, maybe."]
    await say(msg("what could we do next weekend?", id_=2))
    prompt = fake.llm_calls[0]["messages"][1]["content"]
    assert f"Medieval fair ({URL}) [Optional] (optional, only an idea): " in (
        prompt.split("Coming dates")[1])
    assert "Optional: 1 date to come" in (listed := await say("dates"))
    assert listed.count("(not in the brief)") == 1


@pytest.mark.parametrize("words,ideas", [
    ("Brain, keep this just in case", 2), ("Brain, add this to the event calendar", 0),
    ("Brain, merk dir das für alle Fälle", 2), ("Brain, trag das in den Kalender ein", 0),
    ("Brain, keep this as optional", 2), ("Brain, das ist wichtig", 0),
    ("Brain, this is required", 0), ("Brain, check this for important dates", 1),
    ("Brain, check this for dates", 1)])
async def test_the_family_says_where_while_sharing(say, news, words, ideas):
    reply = await say(msg(f"{words}: {URL}", group=True))
    assert reply.count("(optional)") == ideas and "3. ☐ Buy tickets" in reply


async def test_saying_it_after_sharing(say, news):
    assert await say(msg(f"nice {URL}", group=True)) is None
    assert "2. 💡" in await say(msg("Brain, keep it in case", group=True))


@pytest.mark.parametrize("answer,events,ideas", [
    ("save 1 as event", ["Medieval"], []), ("save all just in case", [], ["Medieval", "School"]),
    ("save the events", ["School"], []), ("speichere nur die Ideen", [], ["Medieval"]),
    ("save 1 as event and 2 in case", ["Medieval"], ["School"]), ("save dates", ["School"],
                                                                  ["Medieval"]),
    ("save 3 to the calendar", ["Buy"], []), ("save the optional ones", [], ["Medieval"]),
    ("save 1 as important and 2 as optional", ["Medieval"], ["School"]),
    ("speichere alle als wichtig", ["Medieval", "School"], []),
    ("1 als Pflicht speichern", ["Medieval"], [])])
async def test_changing_the_place_in_the_answer(fake, say, news, answer, events, ideas):
    await say(msg(URL))
    await say(answer)
    for page, want in ((IMPORTANT, events), (OPTIONAL, ideas)):
        lines = bullets(fake, page) if page in fake.pages else []
        assert sorted(ln.split(": ")[1].split()[0] for ln in lines) == want


DEADLINES = (item("todo", "Sign up for the winter week", day(10), time="23:59"),
             item("todo", "Sign up for the summer week", day(20)))


async def test_who_asks_for_dates_gets_dates(fake, say, letter):
    fake.llm_replies = [json.dumps(json.loads(found(
        *DEADLINES, item("todo", "Label the clothes"))) | {"only_dates": True})]
    reply = await say(msg("Can you extract the dates when registration closes?", ("plan.pdf",)))
    assert "1. 📅" in reply and "☐" not in reply and "23:59" not in reply
    assert '"save dates as <name>"' in reply
    assert "2 dates in Notes/Dates/Club" in await say("save dates as Club")
    assert bullets(fake, "Notes/Dates/Club.md") == [
        f"- {day(10)}: Sign up for the winter week {FROM}",
        f"- {day(20)}: Sign up for the summer week {FROM}"]


@pytest.mark.parametrize("answer", ["save all as dates", "speichere alle als Termine",
                                    "save them as dates, not todos", "save dates",
                                    "save all as important"])
async def test_todos_can_be_kept_as_dates(fake, say, letter, answer):
    fake.llm_replies = [found(*DEADLINES, item("todo", "Label the clothes"))]
    assert '"save all as dates"' in await say(msg(files=("letter.pdf",)))
    before = fake.pages[TODOS]
    await say(answer)
    assert len(bullets(fake, IMPORTANT)) == 2
    assert "winter" not in fake.pages[TODOS]
    # The one without a day can only be a todo, and is saved only by "all" or "them".
    assert (fake.pages[TODOS] != before) == (answer not in {"save dates", "save all as important"})


CLUB = "Notes/Dates/Club year.md"


def many(kind: str, n: int = 5) -> list[dict]:
    return [item(kind, f"{kind.title()} {i} (Group A)", day(10 + i)) for i in range(n)]


async def test_many_dates_get_a_set_of_their_own(fake, say, letter):
    fake.pages[IMPORTANT] = f"# Important\n- {day(5)}: Camp\n"
    fake.llm_replies = [found(*many("important"), item("optional", "Fair", day(3)),
                              title="Club year")]
    reply = await say(msg(files=("plan.pdf",)))
    assert 'a set of their own: "Club year". "save dates as <name>" gives another name' in reply
    assert "Saved 5 dates in Notes/Dates/Club year." in await say("save all but 1")
    assert f"- {day(3)}: 💡 Fair" in bullets(fake, CLUB) and OPTIONAL not in fake.pages
    # Its name already says where they are from.
    assert bullets(fake, CLUB)[1] == f"- {day(11)}: Important 1 (Group A)"
    # Another kind, but the same page.
    assert "1 date in Notes/Dates/Club year" in await say("save 1 as optional")
    assert f"- {day(10)}: 💡 Important 0 (Group A)" in bullets(fake, CLUB)
    assert len(bullets(fake, IMPORTANT)) == 1
    assert "• Club year: 6 dates to come" in await say("dates")


async def test_the_rest_of_many_goes_to_the_same_set(fake, say, letter):
    fake.llm_replies = [found(*many("important"), title="Club year")]
    await say(msg(files=("plan.pdf",)))
    await say("save 1")
    await say("save all")
    assert len(bullets(fake, CLUB)) == 5 and IMPORTANT not in fake.pages


async def test_many_deadlines_kept_as_dates_get_a_set_too(fake, say, letter):
    fake.llm_replies = [found(*many("todo"), title="Club year")]
    assert '"save all as dates" (as the set "Club year")' in await say(msg(files=("plan.pdf",)))
    await say("save all as dates")
    assert len(bullets(fake, CLUB)) == 5 and IMPORTANT not in fake.pages


async def test_many_optional_dates_stay_out_of_the_brief(fake, say, letter):
    fake.llm_replies = [found(*many("optional"), title="Club year")]
    await say(msg(files=("plan.pdf",)))
    await say("save all")
    assert OPTIONAL not in fake.pages
    assert not dates.for_brief([dates.parse_page(CLUB, fake.pages[CLUB])])


@pytest.mark.parametrize("request_,answer,page", [
    ("", "save dates as Swimming", "Notes/Dates/Swimming.md"),
    ("", "save all as important", CLUB),
    ("add this to the event calendar", "save all", CLUB),
    ("notiere die Termine", "save all", CLUB)])
async def test_one_document_stays_on_one_page(fake, say, letter, request_, answer,
                                                          page):
    fake.llm_replies = [found(*many("important"), title="Club year")]
    await say(msg(request_, ("plan.pdf",)))
    await say(answer)
    assert len(bullets(fake, page)) == 5
    assert (CLUB in fake.pages) == (page == CLUB)


async def test_as_dates_by_number_in_a_mixed_list(fake, say, letter):
    await say(msg(files=("letter.pdf",)))
    await say("save 1 2 as dates")
    assert len(bullets(fake, IMPORTANT)) == 2 and "Return" not in fake.pages[TODOS]


async def test_reminders_for_an_idea_only_by_number(fake, say, news):
    await say(msg(URL))
    await say("save all with reminders")
    assert "(remind: " in bullets(fake, IMPORTANT)[0]
    assert "(remind: " not in bullets(fake, OPTIONAL)[0]
    fake.llm_replies = [FAIR]
    await say(msg(URL))
    await say("save 1 with reminder")
    [line] = bullets(fake, OPTIONAL)
    assert line.endswith(f"({URL}) (remind: {day(2)} 18:00)")


async def test_a_calendar_file_cannot_take_over_these_pages(fake, say):
    fake.pages[IMPORTANT] = f"# Important\n- {day(5)}: Camp\n"
    fake.shared_dates[1, 0] = {"name": "Important", "first": day(1), "dates": [
        {"title": t, "start": day(n)} for n, t in ((1, "Paper"), (9, "Glass"))]}
    await say(msg(files=("x.ics",)))
    assert "choose another name" in await say("save dates as optional")
    assert "Notes/Dates/Important calendar" in await say("save dates")
    assert "delete the lines" in await say("forget dates Important")
    assert bullets(fake, IMPORTANT) == [f"- {day(5)}: Camp"]


@pytest.mark.parametrize("text,want", [
    ("keep it as optional", True), ("it's important", False), ("mark this optional", True),
    ("any optional courses?", None), ("important dates?", None),
    ("keep it just in case", True), ("check this in case I missed a date", None),
    ("add it to the event calendar", False), ("check this for events", None),
    ("als Idee, nicht als Termin", None), ("save these as events", False)])
def test_as_optional(text, want):
    assert papers.as_optional(text) is want


async def test_discard(fake, say, letter):
    before = dict(fake.pages)
    await say(msg(files=("letter.pdf",)))
    assert "didn't save" in await say("discard")
    assert fake.pages == before


async def test_in_the_group_it_waits_until_asked(fake, say, letter):
    assert await say(msg(files=("letter.pdf",), group=True, sender="Sam")) is None
    assert await say(msg("Please sign", ("other.pdf",), group=True, id_=2, sender="Sam")) is None
    assert fake.llm_calls == [] and fake.ever_seen == []
    fake.shared_texts[2, "files", 0] = "Another letter"
    reply = await say(msg("Brain, can you check the PDF for todos?", group=True, id_=3))
    assert "other.pdf: " in reply  # the newest one
    assert await say(msg("ja", group=True)) is None  # that may be for someone else
    assert "Saved" in await say(msg("save 1", group=True))


async def test_a_reply_to_the_message_with_the_pdf(say, letter):
    await say(msg(files=("letter.pdf",), group=True, sender="Sam"))
    assert "1. ☐" in await say(msg("Brain, check this for todos", group=True, id_=2,
                                   to_members=["Sam"]))


async def test_links_work_the_same(fake, say):
    fake.shared_texts[1, "links", 0] = "Camp week"
    assert await say(msg(f"nice: {URL}", group=True)) is None
    assert fake.llm_calls == []
    fake.llm_replies = [LETTER, LETTER]
    assert "school.example.org: A letter" in await say(
        msg("Brain, any dates on that website?", group=True, id_=2))
    assert "school.example.org: A letter" in await say(msg(URL))
    assert "Saved 2 todos" in await say("ja")


async def test_a_link_to_the_familys_wiki_is_still_a_question(fake, say):
    fake.shared_pages = {"family": {"garden/todos.md": "- [ ] Rake"}}
    fake.llm_replies = ["Rake."]
    assert await say("what is on https://wiki.example.org/w/x/#/garden/todos ?") == "Rake."
    assert "Page family:garden/todos" in fake.llm_calls[0]["messages"][1]["content"]


async def test_answer_all_reads_only_when_the_message_asks(fake, say, store, letter):
    audience.set_answers_all(store, True)
    assert await say(msg(files=("letter.pdf",), group=True)) is None
    assert await say(msg("Sam, check this please", ("letter.pdf",), group=True,
                         to_members=["Sam"])) is None
    assert fake.llm_calls == []
    assert "1. ☐" in await say(msg("check this for todos", ("letter.pdf",), group=True))
    assert "Saved" in await say(msg("ja", group=True))


async def test_two_documents_share_one_numbering(fake, say, letter):
    fake.shared_texts[2, "files", 0] = "Second"
    fake.llm_replies.append(found(item("todo", "Pay 20 euros", day(3)), title="Trip"))
    await say(msg(files=("letter.pdf",)))
    reply = await say(msg(files=("trip.pdf",), id_=2))
    assert "5. ☐ Pay 20 euros" in reply and "also the 4 from before" in reply
    await say("save 5")
    assert bullets(fake, TODOS)[-1] == f"- [ ] Pay 20 euros (Trip) due: {day(3)}"
    assert "Saved 2 todos" in await say("save all")


async def test_code_checks_what_the_model_returns(fake, say, letter):
    fake.llm_replies = [found(
        item("important", "Over", day(-3)), item("important", "No day"),
        item("important", "Bad", "2027-02-30"),
        item("important", "Far", day(2000)),
        item("todo", "Sign @alex [[x]] → done due: 2027-01-01"),
        item("todo", "sign alex x - done"),
        *[item("todo", f"Thing {i}") for i in range(30)])]
    reply = await say(msg(files=("letter.pdf",)))
    assert "1. ☐ Sign alex x - done\n2. ☐ Thing 0" in reply
    assert "1 already over, 3 without a clear date, 13 more" in reply
    assert len(reply) < 4000


async def test_nothing_found_or_unreadable(fake, say, letter):
    fake.shared_texts[1, "files", 1] = {"detail": "it is probably a scan"}
    fake.llm_replies = [found()]
    reply = await say(msg(files=("letter.pdf", "scan.pdf", "gone.pdf")))
    assert "no todos or coming dates" in reply and "Shall I" not in reply
    assert "could not read scan.pdf: it is probably a scan." in reply
    assert "could not read gone.pdf: I could not fetch it" in reply
    fake.llm_replies = ["nonsense", "nonsense"]
    assert "could not make a list" in await say(msg(files=("letter.pdf",)))


async def test_a_calendar_file_and_a_pdf_with_one_yes(fake, say):
    fake.shared_dates[1, 0] = {"name": "Waste", "first": day(1), "dates": [
        {"title": t, "start": day(n)} for n, t in ((1, "Paper"), (2, "Glass"))]}
    fake.shared_texts[1, "files", 1] = "Letter"
    fake.llm_replies = [LETTER]
    reply = await say(msg(files=("waste.ics", "letter.pdf")))
    assert "waste.ics: 2 dates" in reply and "1. ☐" in reply
    reply = await say("yes")
    assert "Saved 2 todos" in reply and "Saved 2 dates in Notes/Dates/Waste" in reply


async def test_everything_is_forgotten_after_a_day(say, store, letter):
    await say(msg(files=("letter.pdf",)))
    papers.prune(store, NOW + timedelta(hours=23))
    assert store.keys("papers-") and store.keys(papers.OFFER_PREFIX)
    papers.prune(store, NOW + timedelta(hours=25))
    assert not store.keys("papers-")


@pytest.mark.parametrize("text,want", [
    ("save all", {}), ("Please note them down!", {}), ("notiere sie bitte", {}),
    ("save 1, 3", {"only": {1, 3}}), ("1 und 3 speichern", {"only": {1, 3}}),
    ("save all but 2", {"without": {2}}), ("speichere alle außer 2 und 4", {"without": {2, 4}}),
    ("note the dates", {"todos": False}), ("speichere nur die Aufgaben", {"dates": False}),
    ("save everything except the dates", {"dates": False}),
    ("save 2 with a reminder tomorrow", None),
    ("save 2 with reminders", {"only": {2}, "remind": True}),
    ("save 1-3 and 5", {"only": {1, 2, 3, 5}}), ("speichere 2 bis 4", {"only": {2, 3, 4}}),
])
def test_choices(text, want):
    c = papers.choice(text)
    if want is None:
        assert c is None
        return
    assert c.save and not c.plain
    assert (c.todos, c.dates, c.remind) == (
        want.get("todos", True), want.get("dates", True), want.get("remind", False))
    assert set(c.only) == want.get("only", set()) and set(c.without) == want.get("without", set())


@pytest.mark.parametrize("text", ["save the whales", "please add milk", "when is camp?", "", "1 3",
                                  "forget dates Waste", "discard 2",
                                  "save 1 as dates and 2 as todos"])
def test_other_words_are_not_a_choice(text):
    assert papers.choice(text) is None


@pytest.mark.parametrize("text", [
    "what's in the brief?", "any dates this week?", "check the calendar", "what do I have to do?",
    "check the wiki page garden/ideas", "what are the todos?"])
async def test_ordinary_questions_after_sharing(fake, say, text):
    await say(msg(f"look {URL}", ("letter.pdf",), group=True))
    fake.llm_replies = ["An answer."]
    assert await say(msg(f"Brain, {text}", group=True, id_=9)) == "An answer."


@pytest.mark.parametrize("text", [
    "check this for todos", "schau mal im Brief nach Terminen", "prüf das bitte auf Aufgaben",
    "are there any deadlines in the letter?", "lies den Elternbrief", "can you read it?"])
async def test_ways_to_ask_for_it(say, text, letter):
    await say(msg(files=("letter.pdf",), group=True))
    assert "1. ☐" in await say(msg(f"Brain, {text}", group=True))


# --- photos and scans ---------------------------------------------------------------------


def picture(kind: str = "JPEG", size: tuple[int, int] = (60, 40), color="red", **more) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA" if kind == "PNG" else "RGB", size, color).save(out, kind, **more)
    return out.getvalue()


TEXT = "Liebe Eltern, bitte bringt am Freitag einen Kuchen mit."


def scan(pages: int = 1) -> bytes:
    out = io.BytesIO()
    first, *rest = [Image.new("RGB", (400, 600), "blue") for _ in range(pages)]
    first.save(out, "PDF", save_all=True, append_images=rest)
    return out.getvalue()


@pytest.fixture
def see(gw, llm, settings, store):
    """Like say, with a model for pictures."""
    async def _see(m: InboundMessage | str) -> str | None:
        return await chat.handle(msg(m) if isinstance(m, str) else m, gw, llm,
                                 replace(settings, image_model="eyes"), store)
    return _see


def seen_pictures(call: dict) -> list[Image.Image]:
    parts = call["messages"][1]["content"]
    assert parts[0]["type"] == "text"
    prefix = "data:image/jpeg;base64,"
    urls = [p["image_url"]["url"] for p in parts[1:]]
    assert all(u.startswith(prefix) for u in urls)
    return [Image.open(io.BytesIO(base64.b64decode(u.removeprefix(prefix)))) for u in urls]


async def test_the_image_model_only_reads_and_the_main_model_decides(fake, see):
    fake.shared_texts[1, "files", 0] = None
    fake.shared_content[1, "files", 0] = scan(10)
    fake.llm_replies = [*[f"Seite {n}: {TEXT}" for n in range(1, 8)], "NO TEXT", LETTER]
    reply = await see(msg(files=("letter.pdf",)))
    assert "1. ☐ Return the form" in reply and "please check the dates" in reply
    assert "It has 10 pages; I only read the first 8." in reply
    *reading, deciding = fake.llm_calls
    assert [c["model"] for c in reading] == ["eyes"] * 8
    assert all("response_format" not in c for c in reading)
    [page] = seen_pictures(reading[0])
    assert max(page.size) == pictures.MAX_SIDE
    assert deciding["model"] == "test-model"
    system, user = (m["content"] for m in deciding["messages"])
    assert "[?]" in system and "<document>\nSeite 1: Liebe Eltern" in user
    assert "Seite 7" in user and "NO TEXT" not in user
    assert "Saved 2 todos" in await see("yes")


async def test_photos_of_one_message_are_one_letter(fake, see):
    fake.shared_content |= {(1, "files", 0): picture(), (1, "files", 1): picture("PNG")}
    fake.llm_replies = [TEXT, TEXT, found(item("todo", "Bring cake", day(2)), title="")]
    assert "your 2 photos: " in await see(msg(files=("1.jpg", "2.jpg")))
    assert [c["model"] for c in fake.llm_calls] == ["eyes", "eyes", "test-model"]
    await see("save all")
    assert bullets(fake, TODOS)[-1] == f"- [ ] Bring cake (Photo) due: {day(2)}"


async def test_family_photos_in_the_group_are_left_alone(fake, see, store):
    audience.set_answers_all(store, True)
    fake.shared_content[3, "files", 0] = picture()
    assert await see(msg(files=("a.jpg",), group=True)) is None
    assert await see(msg("look at this!", ("b.jpg",), group=True, id_=2)) is None
    assert fake.llm_calls == [] and fake.ever_seen == []
    fake.llm_replies = [TEXT, LETTER, TEXT, LETTER]
    assert "1. ☐" in await see(msg("any dates here?", ("c.jpg",), group=True, id_=3))
    assert "1. ☐" in await see(msg("Brain, check the photo", group=True, id_=4))


async def test_holiday_photos_do_not_hide_the_letter(fake, see):
    fake.shared_texts[1, "files", 0] = "Liebe Eltern"
    await see(msg(files=("letter.pdf",), group=True))
    for i in range(2, 12):
        await see(msg(files=("beach.jpg",), group=True, id_=i))
    fake.llm_replies = [LETTER]
    assert "letter.pdf: " in await see(msg("Brain, check the letter", group=True, id_=12))


async def test_a_photo_without_text(fake, see):
    fake.shared_content[1, "files", 0] = picture()
    fake.llm_replies = ["NO TEXT"]
    assert "I see no text in it" in await see(msg(files=("beach.jpg",)))
    assert len(fake.llm_calls) == 1


async def test_without_an_image_model_it_says_so(fake, say):
    fake.shared_texts[1, "files", 0] = None
    reply = await say(msg(files=("letter.pdf", "photo.jpg")))
    assert reply.count("no model that can see pictures is set up") == 2
    assert fake.llm_calls == []


async def test_a_refusing_image_model_and_damaged_files(fake, see, llm, settings, store):
    fake.shared_texts[1, "files", 1] = None
    fake.shared_content |= {(1, "files", 0): b"\xff\xd8\xffbroken",
                            (1, "files", 1): b"%PDF-1.4 broken", (2, "files", 0): picture()}
    reply = await see(msg(files=("photo.jpg", "letter.pdf")))
    assert "the picture is damaged" in reply and "the PDF is damaged" in reply

    def refuse(request: httpx.Request) -> httpx.Response:
        return (httpx.Response(403, json={"detail": "model not allowed"})
                if "llm" in request.url.path else fake.handler(request))

    gw = Gateway("http://gateway", transport=httpx.MockTransport(refuse))
    llm.gateway = gw
    reply = await chat.handle(msg(files=("photo.jpg",), id_=2), gw, llm,
                              replace(settings, image_model="eyes"), store)
    assert "the model I use for pictures refused it" in reply
    await gw.close()


def test_pictures_are_redrawn_without_metadata():
    exif = Image.Exif()
    exif[0x0112] = 6  # turned by the camera
    exif[0x010F] = "SecretCam"
    data = picture(size=(4000, 2000), exif=exif, comment=b"SecretPlace")
    assert b"Secret" in data
    out = pictures.photo(data)
    image = Image.open(io.BytesIO(out))
    assert b"Secret" not in out and not image.getexif()
    assert image.size == (pictures.MAX_SIDE // 2, pictures.MAX_SIDE)  # upright, and smaller
    clear = Image.open(io.BytesIO(pictures.photo(picture("PNG", color=(0, 0, 0, 0)))))
    assert clear.getpixel((5, 5)) == (255, 255, 255)
    with pytest.raises(pictures.BadPicture):
        pictures.photo(picture("GIF"))


def test_huge_pictures_are_refused(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    with pytest.raises(pictures.BadPicture):
        pictures.photo(picture(size=(100, 100)))
