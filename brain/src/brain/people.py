"""Family members' names (as in access.yaml and Signal) and their GitQuire/Forgejo logins.

GitQuire action items use @login mentions ("@alex"), Signal messages use names
("Alex"). BRAIN_PEOPLE maps one to the other: "Alex=alex,Sam=sam".
"""

import re

# A mention starts at a word boundary (not the "@" in "sam@example.com") and doesn't take a
# trailing dot ("ask @Alex.").
MENTION = re.compile(r"(?<![\w.@-])@([\w-]+(?:\.[\w-]+)*)")


def parse(value: str) -> dict[str, str]:
    """'Alex=alex, Sam=sam' -> {'Alex': 'alex', 'Sam': 'sam'}."""
    out: dict[str, str] = {}
    for part in value.split(","):
        name, sep, login = part.partition("=")
        name, login = name.strip(), login.strip().lstrip("@")
        if not part.strip():
            continue
        if not sep or not name or not re.fullmatch(r"[\w.-]+", login):
            raise ValueError(f"BRAIN_PEOPLE entry must be Name=login: {part.strip()!r}")
        if name in out or login.lower() in {v.lower() for v in out.values()}:
            raise ValueError(f"BRAIN_PEOPLE lists {name!r} or @{login} twice")
        out[name] = login
    return out


def _full_names(text: str, people: dict[str, str]) -> str:
    """'@Parent A' -> '@parent-a' for names with spaces, longest names first."""
    for name in sorted(people, key=len, reverse=True):
        if " " in name:
            text = re.sub(rf"(?<![\w.@-])@{re.escape(name)}(?!\w)", f"@{people[name]}", text,
                          flags=re.IGNORECASE)
    return text


def to_display(text: str, people: dict[str, str]) -> str:
    """'@alex call Oma' -> 'Alex call Oma' for Signal. Unknown mentions stay."""
    by_login = {login.lower(): name for name, login in people.items()}
    return MENTION.sub(lambda m: by_login.get(m[1].lower(), m[0]), text)


def to_wiki(text: str, people: dict[str, str]) -> str:
    """'@Alex' or '@alex' -> '@alex' for the wiki, so GitQuire assigns and notifies.
    Any other '@' is dropped: the brain never mentions a login it doesn't know."""
    by_any = {k.lower(): login for name, login in people.items() for k in (name, login)}
    text = _full_names(text, people)

    def repl(m: re.Match[str]) -> str:
        login = by_any.get(m[1].lower())
        return f"@{login}" if login else m[1]

    return MENTION.sub(repl, text)


def describe(people: dict[str, str]) -> str:
    return ", ".join(f"{name} = @{login}" for name, login in people.items()) or "none set"
