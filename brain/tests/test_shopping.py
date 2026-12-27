import pytest
from homebrain_contracts import InboundMessage, KnownItem

from brain import chat, shopping


def msg(text: str) -> InboundMessage:
    return InboundMessage(id=1, sender="Alex", text=text, timestamp=0, in_group=True)


LIST = {"open": [
    {"name": "Bread", "quantity": 1, "unit": "piece"},
    {"name": "Farm Milk", "item": "Milk", "quantity": 2, "unit": "l", "note": "the fresh one",
     "category": "Dairy", "buy_at": ["Corner Shop"],
     "not_at": [{"store": "Big Market", "reason": "too expensive"}]}],
    "in_cart": [{"name": "Apples"}]}
ITEMS = [
    {"name": "Milk", "aliases": "Milch", "stock": "out", "on_list": True, "products": [
        {"name": "Farm Milk", "pack": "1 l", "verdict": "preferred",
         "prices": [{"store": "Corner Shop", "price": 1.4, "seen": "2026-12-01"}]}]},
    {"name": "Eggs", "stock": "ok", "buy_at": ["Corner Shop"]},
    {"name": "Napkins"}]


@pytest.mark.parametrize("text", ["shopping list", "Einkaufsliste", "Brain, shopping list?"])
def test_the_command(text):
    assert chat.parse(text, "Brain") == chat.Command("shopping")


async def test_the_list_comes_without_the_model(fake, gw, llm, settings, store):
    fake.shopping = LIST
    assert await chat.handle(msg("shopping list"), gw, llm, settings, store) == (
        "Shopping list (2):\n• Bread\n• Farm Milk, 2 l [Corner Shop] (the fresh one)\n"
        "1 already in the cart.")
    assert fake.llm_calls == []


async def test_empty_long_and_missing_lists(fake, gw):
    assert "no shopping app" in await shopping.listing(gw)
    fake.shopping = {"open": [], "in_cart": []}
    assert await shopping.listing(gw) == "Nothing left to buy."
    fake.shopping = {"open": [{"name": f"Thing {i}", "note": "n" * 200} for i in range(50)]}
    reply = await shopping.listing(gw)
    shown = reply.count("•")
    assert len(reply) <= 4000 and reply.endswith(f"… and {50 - shown} more")


async def ask(fake, gw, llm, settings, store, text: str) -> str:
    await chat.handle(msg(text), gw, llm, settings, store)
    return fake.llm_calls[-1]["messages"][1]["content"]


async def test_a_question_gets_the_list_and_the_items_it_names(fake, gw, llm, settings, store):
    fake.shopping, fake.items = LIST, ITEMS
    prompt = await ask(fake, gw, llm, settings, store, "Brain, what does the milk cost?")
    assert ("- Farm Milk, 2 l [Corner Shop] (the fresh one); a kind of Milk; Dairy; "
            "not at Big Market: too expensive") in prompt
    assert ("- Milk (also: Milch): none left at home; on the shopping list; product Farm Milk "
            "(1 l) – preferred, 1.40 € at Corner Shop (seen 2026-12-01)") in prompt
    assert "Eggs" not in prompt


async def test_stock_questions_in_the_other_language(fake, gw, llm, settings, store):
    fake.shopping, fake.items = LIST, ITEMS
    prompt = await ask(fake, gw, llm, settings, store, "Brain, haben wir noch Eier?")
    stock = prompt.split("Stock at home")[1]
    assert stock.index("Milk: none left") < stock.index("Eggs: enough at home")
    assert "Napkins" not in prompt


async def test_a_follow_up_finds_the_item(fake, gw, llm, settings, store):
    fake.shopping, fake.items = LIST, ITEMS
    await ask(fake, gw, llm, settings, store, "Brain, where are napkins sold?")
    prompt = await ask(fake, gw, llm, settings, store, "Brain, are you sure?")
    assert "- Napkins: stock at home not tracked, so unknown; not on the shopping list" in prompt


async def test_more_items_than_the_app_sends_at_once(fake, gw, llm, settings, store):
    fake.shopping = LIST
    fake.items = [{"name": f"Thing {i}"} for i in range(100)] + [{"name": "Zucchini"}]
    prompt = await ask(fake, gw, llm, settings, store, "Brain, where is zucchini sold?")
    assert "- Zucchini: " in prompt and "zucchini" in fake.item_searches


async def test_other_answers_survive_a_broken_shopping_app(fake, gw, llm, settings, store):
    fake.shopping, fake.shopping_fails = LIST, True
    assert "can't read the shopping app" in await shopping.listing(gw)
    prompt = await ask(fake, gw, llm, settings, store, "Brain, what's on tomorrow?")
    assert "can't be read right now" in prompt and "Buy stamps" in prompt


async def test_without_a_shopping_app_the_prompt_says_nothing(fake, gw, llm, settings, store):
    prompt = await ask(fake, gw, llm, settings, store, "Brain, what's on tomorrow?")
    assert "shopping" not in prompt.lower()


@pytest.mark.parametrize("asked,known,fits", [
    ("Is there milk left?", "Hafermilch", False), ("Haben wir Milch?", "Hafermilch", True),
    ("any egg?", "Eggs", True), ("Sind Eier da?", "Ei", True), ("the steering", "Tee", False),
    ("What is there with it?", "Whatever", False),
])
def test_which_items_a_question_names(asked, known, fits):
    assert bool(shopping.named([KnownItem(name=known)], asked)) is fits
