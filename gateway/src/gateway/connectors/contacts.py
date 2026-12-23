"""Birthdays from CardDAV address books, read only.

A contact holds far more than the brain needs, so only the name and the birthday leave this
module. Each address book says who may see it: the family, or named people in their private
chat with the brain.
"""

import re
from dataclasses import dataclass
from xml.etree import ElementTree

import httpx
from homebrain_contracts import Birthday

from ..config import AccessConfig, ContactsConfig, Secrets
from ..http import authelia_headers, basic
from .caldav import ReadOnlyDavClient

# Only contacts that have a birthday; the server leaves the others out.
BIRTHDAY_QUERY = """<?xml version="1.0" encoding="utf-8"?>
<card:addressbook-query xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">
  <d:prop><card:address-data/></d:prop>
  <card:filter><card:prop-filter name="BDAY"/></card:filter>
</card:addressbook-query>"""

_ADDRESS_DATA = "{urn:ietf:params:xml:ns:carddav}address-data"
# [group.]NAME[;params]:value, where a quoted parameter value may contain ':' and ';'.
_LINE = re.compile(r'^(?:[\w-]+\.)?(?P<name>[\w-]+)(?:;(?:[^":]|"[^"]*")*)?:(?P<value>.*)$')
# 1980-02-03, 19800203, --02-03 or --0203, each with an optional time.
_DATE = re.compile(r"^(?:(?P<year>\d{4})-?|--)(?P<month>\d{2})-?(?P<day>\d{2})(?:[T ].*)?$")
_DAYS_IN_MONTH = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
# Address books without "no year" use a placeholder instead (Apple: 1604).
_FIRST_REAL_YEAR = 1800
MAX_NAME = 100


@dataclass
class Found:
    birthdays: list[Birthday]
    unreadable: int  # contacts with a birthday that has no usable date or name


def _properties(vcard: str) -> dict[str, str]:
    """The first FN, N and BDAY of a vCard, as written."""
    out: dict[str, str] = {}
    for line in re.sub(r"\r?\n[ \t]", "", vcard).splitlines():
        m = _LINE.match(line)
        if m and m["name"].upper() in {"FN", "N", "BDAY"}:
            out.setdefault(m["name"].upper(), m["value"].strip())
    return out


def _unescape(value: str) -> str:
    text = re.sub(r"\\(.)", lambda m: " " if m[1] in "nN" else m[1], value)
    return " ".join(text.split())[:MAX_NAME]


def _name(props: dict[str, str]) -> str:
    if full := _unescape(props.get("FN", "")):
        return full
    # N is family;given;additional;prefixes;suffixes.
    parts = re.split(r"(?<!\\);", props.get("N", ""))
    return _unescape(" ".join([*parts[1:2], *parts[:1]]))


def parse_birthday(vcard: str, private: bool) -> Birthday | None:
    props = _properties(vcard)
    name, m = _name(props), _DATE.match(props.get("BDAY", ""))
    if not name or not m:
        return None
    month, day = int(m["month"]), int(m["day"])
    if not 1 <= month <= 12 or not 1 <= day <= _DAYS_IN_MONTH[month - 1]:
        return None
    year = int(m["year"]) if m["year"] else None
    if year is not None and year < _FIRST_REAL_YEAR:
        year = None
    return Birthday(name=name, month=month, day=day, year=year, private=private)


class ContactsConnector:
    def __init__(self, config: AccessConfig, secrets: Secrets,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self.secrets = secrets
        self.transport = transport

    def visible(self, person: str | None) -> list[ContactsConfig]:
        """The family's address books, and with a person also the ones only they may see."""
        return [b for b in self.config.contacts
                if b.visible_to == "family" or (person is not None and person in b.visible_to)]

    async def birthdays(self, person: str | None) -> Found:
        """What this person may see (None: the family group)."""
        found: dict[tuple[str, int, int], Birthday] = {}
        unreadable = 0
        # Family books first: someone in both a shared and a private book is not private.
        for book in sorted(self.visible(person), key=lambda b: b.visible_to != "family"):
            for vcard in await self._vcards(book):
                b = parse_birthday(vcard, private=book.visible_to != "family")
                if b is None:
                    unreadable += 1
                    continue
                key = (b.name.casefold(), b.month, b.day)
                known = found.setdefault(key, b)
                if known.year is None:
                    known.year = b.year
        return Found(sorted(found.values(), key=lambda b: (b.month, b.day, b.name)), unreadable)

    async def _vcards(self, book: ContactsConfig) -> list[str]:
        user, token = self.secrets.user_and_password(book.credential)
        headers = {"Authorization": basic(user, token),
                   **authelia_headers(self.config, self.secrets, book.behind_authelia)}
        dav = ReadOnlyDavClient(headers, self.transport)
        resp = await dav.request("REPORT", book.url, BIRTHDAY_QUERY,
                                 {"Depth": "1", "Content-Type": "application/xml; charset=utf-8"})
        if resp.status_code != 207:
            raise httpx.HTTPStatusError(f"contacts {book.id}: HTTP {resp.status_code}",
                                        request=resp.request, response=resp)
        root = ElementTree.fromstring(resp.text)  # noqa: S314 - from a configured server
        return [el.text for el in root.iter(_ADDRESS_DATA) if el.text]
