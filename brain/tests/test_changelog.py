import pytest
from homebrain_contracts import InboundMessage

from brain import changelog, chat


def msg(text: str, in_group: bool = True) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=in_group)


def test_the_file_is_well_formed():
    changes = changelog.load()
    assert changes
    days = [c.on for c in changes]
    assert days == sorted(days, reverse=True)
    # Every line that looks like an entry is one, so nothing is lost to a formatting slip.
    raw = changelog.files("brain").joinpath("CHANGELOG.md").read_text(encoding="utf-8")
    body = raw[raw.index("\n## "):].splitlines()
    assert all(not line or line.startswith(("## ", "- ")) for line in body)
    assert len(changes) == sum(line.startswith("- ") for line in body)


@pytest.mark.parametrize("text,rest", [
    ("changelog", ""), ("Change log?", ""), ("Änderungsprotokoll", ""), ("changelog all", "all"),
    ("Brain, what are your new features?", ""), ("Brain, show me your changelog", ""),
    ("Brain, what’s new with you?", ""), ("Brain, what changed in your last update?", ""),
    ("Brain, what can you do now that you couldn't before?", ""),
    ("Brain, was sind deine neuen Funktionen?", ""), ("Brain, was ist neu bei dir?", ""),
    ("Brain, welche neuen Funktionen hast du?", ""), ("Brain, was kannst du Neues?", ""),
    ("Brain, was kannst du jetzt, was du vorher nicht konntest?", ""),
])
def test_clear_wording_opens_the_list(text, rest):
    assert chat.parse(text, "Brain") == chat.Command("changelog", rest)


@pytest.mark.parametrize("text", ["what changed?", "What’s new?", "what has changed recently?",
                                  "was ist neu?", "Was gibt's Neues?", "was hat sich geändert?"])
async def test_vague_wording_asks_what_is_meant(fake, gw, llm, settings, store, text):
    assert chat.parse(text, "Brain") is None  # ordinary chat in the group
    reply = await chat.handle(msg(f"Brain, {text}"), gw, llm, settings, store)
    assert reply == changelog.WHICH_CHANGES and fake.llm_calls == []


@pytest.mark.parametrize("text", ["what changed in the garden wiki?", "Änderungen",
                                  "what's new in the calendar?", "what are the new todos?"])
def test_other_questions_are_left_alone(text):
    assert chat.parse(f"Brain, {text}", "Brain") == chat.Command("question", text)


async def test_the_list_needs_no_model(fake, gw, llm, settings, store):
    changes = changelog.load()
    reply = await chat.handle(msg("Brain, what are your new features?"), gw, llm, settings, store)
    assert changes[0].text in reply and changes[-1].text not in reply
    assert f"{len(changes) - changelog.LISTED} older" in reply
    reply = await chat.handle(msg("changelog all"), gw, llm, settings, store)
    # All of them, or as many as fit in one message, and then it says how many are missing.
    shown = [c for c in changes if c.text in reply]
    assert len(shown) > changelog.LISTED and shown == changes[:len(shown)]
    assert (f"… and {len(changes) - len(shown)} older" in reply) == (len(shown) < len(changes))
    assert fake.llm_calls == []


def test_a_long_log_still_fits_one_message(monkeypatch):
    changes = [changelog.Change(changelog.date(2026, 1, 1), f"{i} " + "x" * 200)
               for i in range(50)]
    monkeypatch.setattr(changelog, "load", lambda: changes)
    reply = changelog.listing(everything=True)
    assert len(reply) <= 4000 and "0 x" in reply and reply.endswith(" older")


async def test_questions_about_the_brain_get_the_log(fake, gw, llm, settings, store):
    for q in ["do your new features include birthdays?", "what changed in the garden wiki?",
              "when is swimming?"]:
        await chat.handle(msg(f"Brain, {q}"), gw, llm, settings, store)
    own, other, none = [c["messages"][1]["content"] for c in fake.llm_calls]
    oldest = changelog.load()[-1].text
    assert oldest in own
    assert oldest not in other and "no history of what changed" in other
    assert "Changes" not in none


@pytest.mark.parametrize("asked", ["is there an update on the new car?", "neue Termine?",
                                   "which version of the recipe is best?", "change the lamp?"])
def test_words_like_new_or_update_bring_in_nothing(asked):
    assert changelog.for_question(asked) == ""
