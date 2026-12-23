"""What changed in the brain itself, from the CHANGELOG.md inside this package.

The file is part of the image, so the brain only tells of changes the running version has.
"""

import re
from dataclasses import dataclass
from datetime import date
from functools import cache
from importlib.resources import files
from itertools import groupby

LISTED = 8
MAX_REPLY = 3800  # one Signal message holds 4000 characters
MAX_IN_PROMPT = 40

# Whole messages that ask for the list. Only when spoken to: "what's new?" is ordinary chat.
_TAIL = (r"(?:\s+(?:with you|in you|about you|recently|lately|bei dir|an dir|in letzter zeit"
         r"|(?:in|since|with) the last (?:update|version)|(?:im|seit dem|beim) letzten update))?")
ASKS_FOR_LIST = re.compile(
    r"(?:what(?:['’]?s| is| has| have)? (?:new|changed)|what did (?:you )?change"
    r"|was(?: ist|['’]?s)? neu|was gibt(?: es|['’]?s)? neues"
    r"|was hat sich (?:geändert|verändert))" + _TAIL + r"[\s?!.]*", re.IGNORECASE)
# Other questions that may be about a change ("what changed about birthdays?").
ABOUT_CHANGES = re.compile(
    r"change ?log|\bchange[sd]?\b|\bwhat['’]?s new\b|\bnew (?:features?|in|with|since)\b"
    r"|\bupdate[sd]?\b|\bversion\b|änder|\bneu(?:e[ns]?)?\b|\bneuerung|\bfunktion", re.IGNORECASE)


@dataclass(frozen=True)
class Change:
    on: date
    text: str


def parse(text: str) -> list[Change]:
    out: list[Change] = []
    day: date | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            day = date.fromisoformat(line[3:].strip())
        elif line.startswith("- ") and day:
            out.append(Change(day, line[2:].strip()))
    return out


@cache
def load() -> list[Change]:
    return parse(files(__package__).joinpath("CHANGELOG.md").read_text(encoding="utf-8"))


def _by_day(changes: list[Change]) -> str:
    return "\n\n".join(
        day.strftime("%d %B %Y") + "\n" + "\n".join(f"• {c.text}" for c in group)
        for day, group in groupby(changes, key=lambda c: c.on))


def listing(everything: bool = False) -> str:
    """The reply to `changelog` and `changelog all`."""
    changes = load()
    shown = changes if everything else changes[:LISTED]
    while len(_by_day(shown)) > MAX_REPLY:
        shown = shown[:-1]
    reply = "What's new in me:\n\n" + _by_day(shown)
    if older := len(changes) - len(shown):
        reply += f"\n\n… and {older} older" + ("" if everything
                                               else " (changelog all shows them)")
    return reply


def for_question(asked: str) -> str:
    """The changes for the question prompt, or nothing if the question is about something else."""
    if not (ASKS_FOR_LIST.fullmatch(asked) or ABOUT_CHANGES.search(asked)):
        return ""
    changes = load()
    text = ("\n\nChanges to you, the assistant, newest first (what you learned to do; not changes "
            "to the family's calendar, todos or wikis, which you have no history of):\n"
            + "\n".join(f"- {c.on.strftime('%d %B %Y')}: {c.text}"
                        for c in changes[:MAX_IN_PROMPT]))
    if len(changes) > MAX_IN_PROMPT:
        text += f"\n- … and {len(changes) - MAX_IN_PROMPT} older (say so if asked for all)"
    return text
