"""Who a message in the family group is for.

Normally the brain answers in the group only when it is addressed. "answer all" changes that:
then it answers every message that is not for someone else. Code decides the clear cases (an
@mention, a reply, a family member's name, an answer to someone's question, a plain "thanks").
For the rest, the model is told to answer SKIP when the message is not for it.
"""

import json
import re
from datetime import datetime, timedelta

from homebrain_contracts import InboundMessage

from .gateway_client import Gateway
from .settings import Settings
from .store import Store

SKIP = "SKIP"
_KEY = "answer_all"
# Under "history:", so chat.prune_history deletes it after half an hour like the rest.
_HEARD = "history:heard"
HEARD_TURNS = 8
HEARD_MINUTES = 30
# An answer to a family member's question comes within this time.
ANSWER_MINUTES = 10
# An unaddressed "yes" counts as the answer to the brain's own question for this long.
YES_MINUTES = 10
# After the computer slept, older messages are no longer worth an answer; questions are, longer.
STALE_MINUTES = 15
STALE_QUESTION_MINUTES = 180

_GREETING = (r"(?:hi|hey|hello|hallo|moin|dear|liebe[rs]?|ok|okay|good morning|good evening|"
             r"guten morgen|guten abend|guten tag)")
_THANKS = r"(?:thanks|thank you|danke|yes|no|ja|nein|sorry)"

_SMALL_TALK = set("""
    ok okay okey k yes yep yeah no nope ja jap jo nein nö thanks thank thx you very much a lot
    danke dir euch schön dankeschön vielen dank bitte super top toll great cool nice perfect
    perfekt prima gut good fine alles klar sure done erledigt passt gern gerne haha hahaha lol
    bye tschüss ciao night gute nacht
""".split())

_QUESTION_WORDS = re.compile(
    r"^(?:who|what|when|where|which|why|how|is|are|do|does|did|can|could|will|has|have|"
    r"wer|was|wann|wo|wohin|woher|welche[rsnm]?|warum|wieso|wie|wieviele?|ist|sind|hat|haben|"
    r"gibt|kann|können|kommt|muss|müssen)\b", re.IGNORECASE)


# --- the switch -------------------------------------------------------------------------


def answers_all(store: Store) -> bool:
    return store.get(_KEY) == "1"


def set_answers_all(store: Store, on: bool) -> None:
    if on:
        store.set(_KEY, "1")
    else:
        store.delete(_KEY)
        store.delete(_HEARD)


# --- the brain's own name ---------------------------------------------------------------


def _one_typo(a: str, b: str) -> bool:
    """True if one letter is wrong, missing, extra or swapped with its neighbour."""
    if a == b or abs(len(a) - len(b)) > 1:
        return a == b
    i = next((n for n, (x, y) in enumerate(zip(a, b, strict=False)) if x != y),
             min(len(a), len(b)))
    return (a[i + 1:] == b[i + 1:] or a[i + 1:] == b[i:] or a[i:] == b[i + 1:]
            or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:]))


def after_name(text: str, name: str) -> str | None:
    """The message without the brain's name, or None if it isn't addressed by name.
    It may follow a greeting, or close the message after a comma. In a name of six letters or
    more one typo is fine; shorter ones are too close to other words ("Brain", "Brian")."""
    m = re.match(rf"^(?:{_GREETING}[\s,]+)?@?{re.escape(name)}\b[\s,:]*", text, re.IGNORECASE)
    if m:
        return text[m.end():].strip()
    if len(name) >= 6 and " " not in name:
        m = re.match(rf"^(?:{_GREETING}[\s,]+)?@?(\w+)\b[\s,:]*", text, re.IGNORECASE)
        if m and _one_typo(m[1].lower(), name.lower()):
            return text[m.end():].strip()
    m = re.search(rf",\s*@?{re.escape(name)}\s*(?P<end>[?!.]*)$", text, re.IGNORECASE)
    if m:
        return (text[:m.start()] + m["end"]).strip()
    return None


# --- everyone else ----------------------------------------------------------------------


def named_member(text: str, members: list[str], logins: dict[str, str]) -> str | None:
    """The family member a message is written to: "Sam, can you …", "Sam kannst du …",
    "… , Sam?" or "@sam" anywhere. A name inside a question ("when is Sam's …") is not that."""
    names = {n.lower(): n for n in members}
    for n in members:  # "Alex Example" is also called Alex
        names.setdefault(n.split()[0].lower(), n)
    if not names:
        return None
    any_name = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    ats = names | {login.lower(): name for name, login in logins.items()}
    any_at = "|".join(re.escape(n) for n in sorted(ats, key=len, reverse=True))
    if m := re.search(rf"(?<![\w.@-])@({any_at})(?![\w-])", text, re.IGNORECASE):
        return ats[m[1].lower()]
    start = rf"^(?:(?:{_GREETING}|{_THANKS})[\s,]+)?({any_name})"
    for pattern in (rf"{start}\s*(?:[,:!?]|$)",
                    # Not "Sam told you …": that is about Sam.
                    rf"{start}\s+(?:(?:can|could|will|would|do|did|are|have|should)\s+you|"
                    rf"\w+st\s+du|please|bitte)\b",
                    rf",\s*({any_name})\s*[?!.]*$"):
        if m := re.search(pattern, text.strip(), re.IGNORECASE):
            return names[m[1].lower()]
    return None


def is_question(text: str) -> bool:
    return "?" in text or bool(_QUESTION_WORDS.match(text.strip()))


def is_small_talk(text: str) -> bool:
    """ "ok", "thanks!", an emoji: nothing to answer."""
    return "?" not in text and all(w in _SMALL_TALK for w in re.findall(r"\w+", text.lower()))


def skipped(reply: str) -> bool:
    return re.match(rf"\W*{SKIP}\b", reply) is not None


def _heard(store: Store, now: datetime) -> list[dict]:
    cutoff = (now - timedelta(minutes=HEARD_MINUTES)).timestamp()
    return [h for h in json.loads(store.get(_HEARD, "[]") or "[]") if h["t"] >= cutoff]


def note(store: Store, msg: InboundMessage, to: list[str], now: datetime) -> None:
    """Remember a message between family members for a while, to follow who talks to whom."""
    turns = [*_heard(store, now), {"t": now.timestamp(), "who": msg.sender, "to": to,
                                   "text": msg.text[:200]}]
    store.set(_HEARD, json.dumps(turns[-HEARD_TURNS:]))


def forget_heard(store: Store) -> None:
    store.delete(_HEARD)


def recent(store: Store, now: datetime) -> list[str]:
    return [f"{h['who']}{' to ' + ', '.join(h['to']) if h['to'] else ''}: {h['text']}"
            for h in _heard(store, now)]


def _answering(msg: InboundMessage, heard: list[dict], now: datetime) -> str | None:
    """Who the sender is answering: someone wrote to them and they have not written since."""
    if is_question(msg.text):
        return None
    for h in reversed(heard):
        if h["who"] == msg.sender or now.timestamp() - h["t"] > ANSWER_MINUTES * 60:
            return None
        if msg.sender in h["to"]:
            return h["who"]
    return None


async def others(msg: InboundMessage, gw: Gateway, settings: Settings, store: Store,
                 now: datetime) -> list[str] | None:
    """Who a group message is for if not the brain (empty if it just needs no answer), or None
    if the brain should look at it."""
    if msg.to_members and msg.to_brain is None:
        return msg.to_members
    members = sorted({*(await gw.capabilities()).members, *settings.people})
    members = [m for m in members if m.strip() and m.lower() != settings.name.lower()]
    if who := named_member(msg.text, members, settings.people):
        return [who]
    if is_small_talk(msg.text):
        return []
    if msg.to_brain is None:
        limit = STALE_QUESTION_MINUTES if is_question(msg.text) else STALE_MINUTES
        if now.timestamp() - msg.timestamp / 1000 > limit * 60:
            return []
        if who := _answering(msg, _heard(store, now), now):
            return [who]
    return None
