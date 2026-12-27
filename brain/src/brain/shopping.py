"""The family's shopping list and what is left at home, from their shopping app. Read only."""

import logging
import re

from homebrain_contracts import KnownItem, KnownItems, ShoppingEntry

from .gateway_client import Gateway
from .wikisearch import STOPWORDS, terms

log = logging.getLogger(__name__)

COMMANDS = {"shopping list", "shopping", "einkaufsliste", "einkaufszettel"}
MAX_REPLY = 3800  # one Signal message holds 4000 characters
MAX_OPEN = 60
MAX_CART = 30
MAX_ITEMS = 12
MAX_TRACKED = 100
MAX_PRODUCTS = 6

# Then the model sees the stock of everything the family tracks. A question names things in
# either language, and the app may know them only in the other one.
ABOUT_SHOPPING = re.compile(
    r"\b(?:shop\w*|grocer\w*|supermarket\w*|buy\w*|bought|stock\w*|pantry|fridge|"
    r"run(?:ning)? (?:out|low)|(?:still|at home|left|enough|need)\b.*\b(?:have|any|got|need)|"
    r"(?:have|any|got|need)\b.*\b(?:still|at home|left|enough|need)|"
    r"einkauf\w*|eingekauft|kaufen|kauft?|gekauft|vorr[aä]t\w*|vorrätig|kühlschrank|"
    r"zu ?hause|daheim|leer|(?:haben|hat|gibt|ist|sind)\b.*\b(?:noch|genug)|"
    r"brauch\w*|fehl(?:t|en))\b", re.IGNORECASE)


def _amount(entry: ShoppingEntry) -> str:
    unit = "" if entry.unit == "piece" else entry.unit
    if not entry.quantity or (entry.quantity == 1 and not unit):
        return unit
    return f"{entry.quantity:g} {unit}".strip()


def _where(buy_at: list[str]) -> str:
    return f" [{', '.join(buy_at)}]" if buy_at else ""


def _line(entry: ShoppingEntry) -> str:
    amount = _amount(entry)
    return (entry.name + (f", {amount}" if amount else "") + _where(entry.buy_at)
            + (f" ({entry.note})" if entry.note else ""))


async def listing(gw: Gateway) -> str:
    try:
        found = await gw.shopping_list()
    except Exception as exc:  # noqa: BLE001
        log.warning("shopping list: %s", exc)
        return "I can't read the shopping app right now. The gateway's log says why."
    if found is None:
        return "I can't read a shopping list, because no shopping app is set up for me."
    cart = f"{len(found.in_cart)} already in the cart." if found.in_cart else ""
    if not found.open:
        return f"Nothing left to buy. {cart}".strip()
    lines = [f"Shopping list ({len(found.open)}):"]
    room = MAX_REPLY - 100  # for the last two lines
    for n, entry in enumerate(found.open):
        line = f"• {_line(entry)}"
        room -= len(line) + 1
        if room < 0:
            lines.append(f"… and {len(found.open) - n} more")
            break
        lines.append(line)
    return "\n".join([*lines, *([cart] if cart else [])])


# --- for questions ----------------------------------------------------------------------


def _avoid(what: ShoppingEntry | KnownItem) -> str:
    return "; ".join(f"not at {a.store}" + (f": {a.reason}" if a.reason else "")
                     for a in what.not_at)


def _entry_fact(entry: ShoppingEntry) -> str:
    more = [f"a kind of {entry.item}" if entry.item else "", entry.category, _avoid(entry)]
    return _line(entry) + "".join(f"; {m}" for m in more if m)


STOCK = {"ok": "enough at home", "low": "running low at home", "out": "none left at home"}


def _item_fact(item: KnownItem) -> str:
    parts = [STOCK.get(item.stock, "stock at home not tracked, so unknown"),
             "on the shopping list" if item.on_list else "not on the shopping list",
             f"bought at {', '.join(item.buy_at)}" if item.buy_at else "", _avoid(item)]
    for p in item.products[:MAX_PRODUCTS]:
        text = f"product {p.name}" + (f" ({p.pack})" if p.pack else "")
        if p.verdict == "dont_buy":
            text += " – don't buy"
        elif p.verdict == "preferred":
            text += " – preferred"
        if p.reason:
            text += f" ({p.reason})"
        for price in p.prices:
            text += f", {price.price:.2f} € at {price.store}"
            text += f" (seen {price.seen})" if price.seen else ""
        parts.append(text)
    alias = f" (also: {item.aliases})" if item.aliases else ""
    return f"{item.name}{alias}: " + "; ".join(p for p in parts if p)


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w{2,}", text.lower()) if w not in STOPWORDS}


def _fits(asked: str, known: str) -> bool:
    """ "eggs" fits "egg" and "milch" fits "hafermilch", but "tee" not "steering"."""
    short, long = sorted((asked, known), key=len)
    if len(short) >= 4 and short in long:
        return True
    return long == short or (len(short) >= 2 and long.startswith(short)
                             and long[len(short):] in {"s", "es", "n", "en", "er", "e"})


def named(items: list[KnownItem], asked: str) -> list[KnownItem]:
    """The items a question names, by name, alias or product."""
    words = _words(asked)
    return [i for i in items
            if any(_fits(w, k) for w in words for k in
                   _words(" ".join([i.name, i.aliases, *(p.name for p in i.products)])))]


async def _known(gw: Gateway, asked: str) -> list[KnownItem]:
    found: KnownItems = await gw.shopping_items()
    items = {i.name: i for i in found.items}
    if found.total > len(items):  # the app sends no more at once: search for the rest
        for term in terms(asked):
            items |= {i.name: i for i in (await gw.shopping_items(term)).items}
    return list(items.values())


async def for_question(gw: Gateway, question: str, asked: str) -> str:
    """The list, and what is known about the items asked for. `asked` is the question with the
    ones before it, so "and eggs?" works. Nothing without a shopping app."""
    try:
        found = await gw.shopping_list()
    except Exception as exc:  # noqa: BLE001 - the other facts still help
        log.warning("shopping list: %s", exc)
        return ("\n\nShopping list: the shopping app can't be read right now. If the question "
                "is about it, say so.")
    if found is None:
        return ""
    lines = [f"- {_entry_fact(e)}" for e in found.open[:MAX_OPEN]]
    if len(found.open) > MAX_OPEN:
        lines.append(f"- … and {len(found.open) - MAX_OPEN} more (say so)")
    text = (f"\n\nThe family's shopping list from their shopping app ({len(found.open)} still to "
            "buy; [stores] say where they buy it; you can only read the list, to change it they "
            "use the app):\n" + ("\n".join(lines) or "- nothing to buy"))
    if found.in_cart:
        text += ("\nIn the cart (bought just now): "
                 + ", ".join(e.name for e in found.in_cart[:MAX_CART]))
    try:
        items = await _known(gw, asked)
    except Exception as exc:  # noqa: BLE001
        log.warning("shopping items: %s", exc)
        return text + "\nWhat is left at home can't be read right now."
    if match := named(items, asked):
        text += ("\n\nItems from the shopping app that the question may mean:\n"
                 + "\n".join(f"- {_item_fact(i)}" for i in match[:MAX_ITEMS]))
    if ABOUT_SHOPPING.search(question):
        tracked = [i for i in items if i.stock]
        # What is missing first, in case there are too many.
        tracked.sort(key=lambda i: {"out": 0, "low": 1}.get(i.stock, 2))
        text += ("\n\nStock at home (only these are tracked; for anything else you don't know):\n"
                 + ("\n".join(f"- {i.name}: {STOCK.get(i.stock, i.stock)}"
                              for i in tracked[:MAX_TRACKED]) or "- nothing is tracked"))
    return text
