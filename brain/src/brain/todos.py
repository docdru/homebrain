"""Todos are plain Markdown task lists on wiki pages."""

import re
from dataclasses import dataclass

TASK = re.compile(r"^\s*[-*]\s+\[(?P<done>[ xX])\]\s+(?P<text>.+?)\s*$")


@dataclass(frozen=True)
class Todo:
    page: str
    text: str
    done: bool


def parse(page: str, markdown: str) -> list[Todo]:
    todos = []
    in_fence = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = TASK.match(line)
        if m:
            todos.append(Todo(page=page, text=m["text"], done=m["done"] != " "))
    return todos


def one_line(text: str, limit: int = 500) -> str:
    """User text made safe to put on one Markdown line."""
    flat = " ".join(text.split())
    return flat[:limit]
