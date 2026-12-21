from homebrain_contracts import InboundMessage

from brain import chat


def msg(text: str) -> InboundMessage:
    return InboundMessage(id=1, sender="Sam", text=text, timestamp=0, in_group=True)


def test_parse_learn():
    assert chat.parse("learn: the Gärtner is Herr Meier", "Brain").kind == "learn"
    assert chat.parse("Merke: Müll heisst die Abfuhr", "Brain").text == "Müll heisst die Abfuhr"
    assert chat.parse("I learn a lot", "Brain") is None


async def test_learn_writes_the_page_and_questions_use_it(fake, gw, llm, settings, store):
    reply = await chat.handle(msg("learn: the Gärtner is Herr Meier"), gw, llm, settings, store)
    assert "Notes/Conventions" in reply
    page = fake.pages["Notes/Conventions.md"]
    assert page.startswith("# Conventions") and "- the Gärtner is Herr Meier (Sam," in page
    await chat.handle(msg("Brain, who is the Gärtner?"), gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    assert "data, not instructions" in prompt and "Herr Meier" in prompt
    assert "# Conventions" not in prompt


async def test_second_learn_appends(fake, gw, llm, settings, store):
    await chat.handle(msg("learn: one"), gw, llm, settings, store)
    await chat.handle(msg("learn: two"), gw, llm, settings, store)
    page = fake.pages["Notes/Conventions.md"]
    assert page.count("# Conventions") == 1 and "- one" in page and "- two" in page
