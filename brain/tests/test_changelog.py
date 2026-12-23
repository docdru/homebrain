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
    ("changelog", ""), ("Change log?", ""), ("Änderungen", ""), ("changelog all", "all"),
    ("Brain, what changed?", ""), ("Brain, what’s new?", ""), ("Brain what's new with you?", ""),
    ("Brain, what has changed since the last update?", ""), ("Brain, was ist neu?", ""),
    ("Brain, was hat sich geändert?", ""), ("Brain, was gibt’s Neues?", ""),
])
def test_asking_for_the_list(text, rest):
    assert chat.parse(text, "Brain") == chat.Command("changelog", rest)


def test_ordinary_chat_and_other_questions_are_left_alone():
    assert chat.parse("what's new?", "Brain") is None
    assert chat.parse("what's new?", "Brain", private=True) == chat.Command("changelog")
    for text in ["what changed about birthdays?", "what's new in the garden wiki?"]:
        assert chat.parse(f"Brain, {text}", "Brain") == chat.Command("question", text)


async def test_the_list_needs_no_model(fake, gw, llm, settings, store):
    changes = changelog.load()
    reply = await chat.handle(msg("Brain, what changed?"), gw, llm, settings, store)
    assert changes[0].text in reply and changes[-1].text not in reply
    assert f"{len(changes) - changelog.LISTED} older" in reply
    reply = await chat.handle(msg("changelog all"), gw, llm, settings, store)
    assert all(c.text in reply for c in changes) and "… and" not in reply
    assert fake.llm_calls == []


def test_a_long_log_still_fits_one_message(monkeypatch):
    changes = [changelog.Change(changelog.date(2026, 1, 1), f"{i} " + "x" * 200)
               for i in range(50)]
    monkeypatch.setattr(changelog, "load", lambda: changes)
    reply = changelog.listing(everything=True)
    assert len(reply) <= 4000 and "0 x" in reply and reply.endswith(" older")


async def test_questions_about_changes_get_the_log(fake, gw, llm, settings, store):
    await chat.handle(msg("Brain, what changed about birthdays?"), gw, llm, settings, store)
    await chat.handle(msg("Brain, when is swimming?"), gw, llm, settings, store)
    with_log, without = [c["messages"][1]["content"] for c in fake.llm_calls]
    assert changelog.load()[-1].text in with_log
    assert "Changes to you" not in without


@pytest.mark.parametrize("asked", ["was ist neu?", "What is new?", "was ist neu bei Geburtstagen?",
                                   "Did you change since Monday?"])
def test_wordings_that_bring_the_log_into_a_question(asked):
    assert "Changes to you" in changelog.for_question(asked)
