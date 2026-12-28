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

_FEATURES = r"(?:features?|functions?|abilities|skills)"
_NEUE = r"neue[nrs]?"
_FUNKTIONEN = r"(?:funktion(?:en)?|features?|fähigkeiten)"
_END = r"[\s?!.]*"

# The list without being spoken to: only words nobody uses for anything else.
COMMAND = re.compile(r"(?:change ?log|änderungsprotokoll)(?P<all>\s+(?:all|alle))?" + _END,
                     re.IGNORECASE)
# Questions about the brain's own changes ("do your new features include birthdays?").
ABOUT_BRAIN = re.compile(
    rf"\bchange ?log|\bänderungsprotokoll|\bnew {_FEATURES}\b|\b{_NEUE} {_FUNKTIONEN}\b"
    r"|\b(?:new|changed) (?:with|in|about) you\b|\bneu (?:bei|an) dir\b"
    r"|\bsich (?:bei|an) dir\b|\b(?:your|dein\w*) (?:last|latest|new|letzte\w*|neue\w*) "
    r"(?:update|version)\b|\bsince when can you\b|\bseit wann kannst du\b", re.IGNORECASE)
# Other questions about a change: the brain sees only how things are now.
ABOUT_CHANGE = re.compile(r"\bchanged\b|\bwhat(?:['’]?s| is) new\b|\bgeändert\b|\bverändert\b"
                          r"|\bwas ist neu\b|\bwas gibt(?: es|['’]?s) neues\b", re.IGNORECASE)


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


def for_question(asked: str, about: bool = False) -> str:
    """What the question prompt says about changes; nothing if the question isn't about any.
    `about`: the model found that it is about the brain's own changes."""
    if not (about or ABOUT_BRAIN.search(asked)):
        if not ABOUT_CHANGE.search(asked):
            return ""
        return ("\n\nChanges: you have no history of what changed in the calendar, todos, notes or "
                "wikis, only how they are now. If asked what changed, say so and don't guess; for "
                "your own new features, they can write \"changelog\".")
    changes = load()
    text = ("\n\nChanges to you, the assistant, newest first (what you learned to do; not changes "
            "to the family's calendar, todos or wikis, which you have no history of):\n"
            + "\n".join(f"- {c.on.strftime('%d %B %Y')}: {c.text}"
                        for c in changes[:MAX_IN_PROMPT]))
    if len(changes) > MAX_IN_PROMPT:
        text += f"\n- … and {len(changes) - MAX_IN_PROMPT} older (say so if asked for all)"
    return text
