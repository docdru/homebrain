import pytest
from homebrain_contracts import InboundMessage

from brain import chat


@pytest.mark.parametrize("text,kind,rest", [
    ("note: dentist moved to Tuesday", "note", "dentist moved to Tuesday"),
    ("Brain, Notiz - Oma anrufen", "note", "Oma anrufen"),
    ("todo: buy milk", "todo", "buy milk"),
    ("Aufgabe: Steuererklärung", "todo", "Steuererklärung"),
    ("Brain, todo: buy milk", "todo", "buy milk"),
    ("todos", "todos", ""),
    ("Aufgaben?", "todos", ""),
    ("my todos", "mytodos", ""),
    ("Meine Aufgaben?", "mytodos", ""),
    ("brief", "brief", ""),
    ("hilfe", "help", ""),
    ("Brain, what's on tomorrow?", "question", "what's on tomorrow?"),
    ("@brain wann ist der Elternabend?", "question", "wann ist der Elternabend?"),
])
def test_parse(text, kind, rest):
    cmd = chat.parse(text, "Brain")
    assert cmd is not None and cmd.kind == kind and cmd.text == rest


@pytest.mark.parametrize("text", ["what's on tomorrow?", "brainstorm later", "I noted it",
                                  "ok", "todo list is long"])
def test_ordinary_chat_is_ignored(text):
    assert chat.parse(text, "Brain") is None


def msg(text: str) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=True)


async def test_note_and_todo_go_to_the_wiki(fake, gw, llm, settings, store):
    assert "Noted" in await chat.handle(msg("note: call\nthe plumber"), gw, llm, settings, store)
    assert fake.pages["Notes/Inbox.md"].rstrip().endswith("Alex: call  \n  the plumber")
    await chat.handle(msg("todo: buy milk"), gw, llm, settings, store)
    assert "- [ ] buy milk" in fake.pages["Todos/Family.md"]
    reply = await chat.handle(msg("todos"), gw, llm, settings, store)
    assert reply == "Open todos:\n• Buy stamps\n• buy milk"
    assert fake.llm_calls == []


async def test_question_uses_facts_and_no_tools(fake, gw, llm, settings, store):
    fake.llm_replies = ["Swimming at 17:00."]
    reply = await chat.handle(msg("Brain, what's on Monday?"), gw, llm, settings, store)
    assert reply == "Swimming at 17:00."
    call = fake.llm_calls[0]
    assert "tools" not in call
    assert "Buy stamps" in call["messages"][1]["content"]



async def test_question_includes_family_wiki_lines(fake, gw, llm, settings, store):
    fake.shared_pages = {"family": {"Haushalt/Müllabfuhr.md":
                                    "# Müllabfuhr\nGelbe Tonne: jeden zweiten Dienstag."}}
    fake.llm_replies = ["Every second Tuesday (Haushalt/Müllabfuhr)."]
    await chat.handle(msg("Brain, wann kommt die gelbe Tonne?"), gw, llm, settings, store)
    prompt = fake.llm_calls[0]["messages"][1]["content"]
    assert "[family] Haushalt/Müllabfuhr.md: Gelbe Tonne: jeden zweiten Dienstag." in prompt


def test_search_terms_skip_filler_words():
    from brain.wikisearch import terms
    assert terms("wann kommt die gelbe Tonne morgen?") == ["gelbe", "tonne"]
    assert terms("When is the dentist appointment for Mia?") == ["appointment", "dentist"]


def test_failure_reply_names_a_refused_wiki_login():
    import httpx
    from brain.runner import failure_reply

    def error(status, detail):
        req = httpx.Request("GET", "http://gw/v1/wiki/pages/x")
        return httpx.HTTPStatusError("x", request=req, response=httpx.Response(
            status, json={"detail": detail}, request=req))
    assert "can't log in to the wiki" in failure_reply(error(502, "wiki.read: login failed"))
    assert failure_reply(error(502, "wiki.read: upstream error")).startswith("Sorry")
    assert failure_reply(ValueError("x")).startswith("Sorry")


@pytest.mark.parametrize("reply,kept", [
    ("I don't know.", False),
    ("I don’t have that information.", False),
    ("Das weiß ich leider nicht.", False),
    ("Dazu habe ich keine Informationen.", False),
    ("Swimming is at 17:00.", True),
    ("Mia's is on 3 February. I don't know Sam's. " + "More about Mia. " * 12, True),
])
def test_only_useful_replies_stay_in_the_chat_context(reply, kept):
    text = chat.earlier([{"who": "Alex", "text": "a question"}, {"who": "you", "text": reply}])
    assert "- Alex: a question" in text and (reply in text) is kept


async def test_earlier_replies_come_before_the_facts(fake, gw, llm, settings, store):
    fake.llm_replies = ["Swimming at 17:00.", "At the pool."]
    await chat.handle(msg("Brain, what's on Monday?"), gw, llm, settings, store)
    await chat.handle(msg("Brain, where is that?"), gw, llm, settings, store)
    prompt = fake.llm_calls[-1]["messages"][1]["content"]
    assert prompt.index("- you: Swimming at 17:00.") < prompt.index("Current facts:")
    assert prompt.rstrip().endswith("Question from Alex: where is that?")
