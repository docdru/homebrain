"""Signal through signal-cli-rest-api in json-rpc mode.

Sending goes to the family group, or privately to one allowlisted family member, with a daily
cap; one answer to each message received is not counted. A received message can also get a 👀
reaction, and no other. Receiving keeps only messages from allowlisted family members, posted in
that group or (with direct_messages) sent to the brain 1:1; everything else is dropped. Of
attached files the brain learns the name; only calendar files, PDFs and pictures are ever fetched,
when it asks for one.
"""

import asyncio
import base64
import hashlib
import json
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx
import websockets
from homebrain_contracts import InboundMessage, SharedFile, SharedText

from ..audit import AuditLog
from ..config import SignalConfig, normalize_group_id
from ..http import client
from .seafile import MAX_TEXT_CHARS, extract_text
from .weblink import LinkReader, LinkRefused, find_links, is_readable, page_text

log = logging.getLogger(__name__)


class SendRefused(Exception):
    pass


class RecipientRefused(SendRefused):
    pass


class FileUnavailable(Exception):
    pass


class FileTooLarge(Exception):
    pass


class NoText(Exception):
    """Why a PDF or page has no text to read. The message is for the family."""


MAX_FILES = 10
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
PDF_SECONDS = 30
# Signal can be slow to answer, and often still sends the message after that.
SEND_TIMEOUT = httpx.Timeout(30, read=120)
# Fewer letters than this is a scan with a stamp on it, or a page that needs JavaScript.
MIN_LETTERS = 20
CALENDAR_NAME = re.compile(r"\.(ics|ical|ifb|icalendar)$", re.IGNORECASE)
# signal-cli's own name for a stored attachment: one plain file name, never a path.
ATTACHMENT_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,199}")


def attachments(data: dict[str, object]) -> list[tuple[str, SharedFile]]:
    """(attachment id, what the brain is told) for each usable attachment of a message."""
    out: list[tuple[str, SharedFile]] = []
    raw = data.get("attachments")
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        key = item.get("id")
        if not isinstance(key, str) or not ATTACHMENT_ID.fullmatch(key):
            continue
        name = " ".join(str(item.get("filename") or "").split())[-120:]
        # Phones often send .ics as application/octet-stream, so the name counts too.
        kind = str(item.get("contentType") or "").split(";")[0].strip().lower()
        calendar = kind == "text/calendar" or bool(CALENDAR_NAME.search(name or key))
        pdf = not calendar and (kind == "application/pdf"
                                or (name or key).lower().endswith(".pdf"))
        image = not calendar and not pdf and kind.startswith("image/")
        out.append((key, SharedFile(name=name or "file", calendar=calendar, pdf=pdf,
                                    image=image)))
    return out[:MAX_FILES]


def is_picture(data: bytes) -> bool:
    return data.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")) or (
        data[:4] == b"RIFF" and data[8:12] == b"WEBP")


async def pdf_text(data: bytes) -> SharedText:
    try:
        text, readable = await asyncio.wait_for(
            asyncio.to_thread(extract_text, "shared.pdf", data), PDF_SECONDS)
    except TimeoutError as exc:
        raise NoText("it takes too long to read") from exc
    if not readable:
        raise NoText("it is damaged, protected with a password or not a PDF")
    if sum(c.isalpha() for c in text) < MIN_LETTERS:
        return SharedText(text="", scan=True)
    return SharedText(text=text[:MAX_TEXT_CHARS], truncated=len(text) > MAX_TEXT_CHARS)


SEEN = "👀"


@dataclass
class Origin:
    """Where an accepted message came from. The brain never sees this."""

    sender: str  # the allowlist key
    timestamp: int
    in_group: bool
    answered: bool = False
    seen: bool = False
    unseen: bool = False


def replace_mentions(text: str, found: list[tuple[int, int, str]]) -> str:
    """Put names where Signal has placeholders. Positions count UTF-16 units."""
    raw = text.encode("utf-16-le", "surrogatepass")
    for start, length, name in sorted(found, reverse=True):
        if 0 <= start and 0 < length and (start + length) * 2 <= len(raw):
            raw = (raw[:start * 2] + name.encode("utf-16-le") + raw[(start + length) * 2:])
    return raw.decode("utf-16-le", "replace")


def internal_group_id(group_id: str) -> str:
    """signal-cli-rest-api ids are 'group.' + base64 of the internal id that envelopes carry."""
    return base64.b64decode(normalize_group_id(group_id).removeprefix("group.")).decode()


class SignalConnector:
    def __init__(self, config: SignalConfig, state_dir: Path, audit: AuditLog,
                 transport: httpx.AsyncBaseTransport | None = None,
                 links: LinkReader | None = None) -> None:
        self.config = config
        self.links = links if config.read_links else None
        self.audit = audit
        self.transport = transport
        self.base = config.url.rstrip("/")
        self.group_internal = internal_group_id(config.group_id)
        self.state_file = state_dir / "signal-sent.json"
        state_dir.mkdir(parents=True, exist_ok=True)
        self.inbox: deque[InboundMessage] = deque(maxlen=500)
        # Message id -> attachment ids, for the messages in the inbox. They stay in here.
        self._attachments: dict[int, list[str]] = {}
        self._origins: dict[int, Origin] = {}
        # Ids grow across restarts, so the brain's 'after' cursor never skips new messages.
        self._next_id = int(time.time() * 1000)
        self._task: asyncio.Task[None] | None = None

    # --- sending ------------------------------------------------------------------------

    def _sent_today(self) -> int:
        try:
            data = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return 0
        return int(data.get("count", 0)) if data.get("date") == date.today().isoformat() else 0

    def _bump(self, count: int) -> None:
        self.state_file.write_text(json.dumps({"date": date.today().isoformat(),
                                               "count": count}))

    @staticmethod
    def sender_id(key: str) -> str:
        """Opaque id the brain gets for a sender and can reply to; it is not the number."""
        return "s-" + hashlib.sha256(key.encode()).hexdigest()[:16]

    def recipient(self, to: str | None) -> str:
        """The group, or the one allowlisted sender whose sender_id this is."""
        if to is None:
            return self.config.group_id
        if not self.config.direct_messages:
            raise RecipientRefused("direct messages are off")
        for key in self.config.senders:
            if self.sender_id(key) == to:
                return key
        raise RecipientRefused("not an allowed recipient")

    def person(self, to: str) -> str:
        """The display name of the allowlisted sender whose sender_id this is."""
        return self.config.senders[self.recipient(to)]

    def id_of(self, person: str) -> str:
        """The sender_id to reach a person at. Their UUID comes before their number."""
        keys = [k for k, name in self.config.senders.items() if name == person]
        return self.sender_id(min(keys, key=lambda k: k.startswith("+")))

    def _answers(self, message_id: int | None, recipient: str) -> Origin | None:
        """The unanswered message this is an answer to, in the chat it came from."""
        origin = self._origins.get(message_id) if message_id is not None else None
        if origin is None or origin.answered:
            return None
        chat = self.config.group_id if origin.in_group else origin.sender
        return origin if recipient == chat else None

    async def send(self, text: str, recipient: str, in_reply_to: int | None = None) -> None:
        """Send to a recipient from recipient()."""
        if origin := self._answers(in_reply_to, recipient):
            origin.answered = True
            try:
                await self._post(text, recipient)
            except Exception:
                origin.answered = False
                raise
            return
        sent = self._sent_today()
        if sent >= self.config.max_per_day:
            raise SendRefused("daily message limit reached")
        await self._post(text, recipient)
        self._bump(sent + 1)

    async def _post(self, text: str, recipient: str) -> None:
        async with client(timeout=SEND_TIMEOUT, transport=self.transport) as http:
            resp = await http.post(f"{self.base}/v2/send", json={
                "message": text,
                "number": self.config.number,
                "recipients": [recipient],
            })
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(f"signal send: HTTP {resp.status_code}",
                                        request=resp.request, response=resp)

    async def mark_seen(self, message_id: int, remove: bool = False) -> None:
        """React to an accepted message with SEEN, or take that back; once each."""
        origin = self._origins.get(message_id)
        if origin is None:
            raise SendRefused("no such message")
        if (origin.unseen or not origin.seen) if remove else origin.seen:
            return
        async with client(transport=self.transport) as http:
            resp = await http.request(
                "DELETE" if remove else "POST",
                f"{self.base}/v1/reactions/{quote(self.config.number)}", json={
                    "reaction": SEEN,
                    "recipient": self.config.group_id if origin.in_group else origin.sender,
                    "target_author": origin.sender,
                    "timestamp": origin.timestamp,
                })
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(f"signal reaction: HTTP {resp.status_code}",
                                        request=resp.request, response=resp)
        if remove:
            origin.unseen = True
        else:
            origin.seen = True

    # --- receiving ----------------------------------------------------------------------

    def _known_sender(self, env: dict[str, object]) -> str | None:
        """The allowlist key for the sender. The UUID comes first: with Signal's phone number
        privacy, incoming messages often carry no number."""
        for field in ("sourceUuid", "sourceNumber", "source"):
            value = env.get(field)
            if not isinstance(value, str) or not value:
                continue
            key = value if value.startswith("+") else value.lower()
            if key in self.config.senders:
                return key
        return None

    def _who(self, uuid: object, number: object) -> str | None:
        """A person's display name, None for the brain itself, "someone" if not listed."""
        if number == self.config.number:
            return None
        for key in (uuid, number):
            if isinstance(key, str) and (name := self.config.senders.get(key.lower())):
                return name
        return "someone"

    def _addressees(self, env: dict[str, object], data: dict[str, object], text: str,
                    ) -> tuple[str, Literal["mention", "reply"] | None, list[str]]:
        """(text with names for mentions, how it addresses the brain, who else it is for)"""
        to_brain: Literal["mention", "reply"] | None = None
        others: list[str] = []
        found: list[tuple[int, int, str]] = []
        raw = data.get("mentions")
        for m in raw if isinstance(raw, list) else []:
            if not isinstance(m, dict):
                continue
            who = self._who(m.get("uuid"), m.get("number"))
            if who is None:
                to_brain = "mention"
            else:
                others.append(who)
            start, length = m.get("start"), m.get("length")
            if isinstance(start, int) and isinstance(length, int):
                found.append((start, length, f"@{who}" if who else ""))
        quoted = data.get("quote")
        if isinstance(quoted, dict):
            author = (quoted.get("authorUuid"), quoted.get("authorNumber"))
            own = {env.get("sourceUuid"), env.get("sourceNumber")} - {None}
            if not own & set(author):  # quoting yourself is for nobody in particular
                who = self._who(*author)
                if who is None:
                    to_brain = to_brain or "reply"
                else:
                    others.append(who)
        return replace_mentions(text, found), to_brain, list(dict.fromkeys(others))

    def accept(self, payload: dict[str, object]) -> InboundMessage | None:
        """Turn one envelope into a message, or None when it must be dropped."""
        env = payload.get("envelope")
        if not isinstance(env, dict):
            return None
        data = env.get("dataMessage")
        if not isinstance(data, dict):
            return None
        text = data.get("message")
        text = text if isinstance(text, str) else ""
        text, to_brain, to_members = self._addressees(env, data, text)
        text = text.strip()
        files = attachments(data)
        if not text and not files:
            return None
        sender = self._known_sender(env)
        group = data.get("groupInfo")
        group_id = group.get("groupId") if isinstance(group, dict) else None
        if sender is None:
            self.audit.record("signal.receive", False, reason="unknown sender")
            return None
        if group_id is None and not self.config.direct_messages:
            self.audit.record("signal.receive", False, reason="direct messages are off")
            return None
        if group_id is not None and group_id != self.group_internal:
            self.audit.record("signal.receive", False, reason="not the family group")
            return None
        msg = InboundMessage(id=self._next_id, sender=self.config.senders[sender],
                             text=text[:MAX_TEXT_CHARS], truncated=len(text) > MAX_TEXT_CHARS,
                             timestamp=int(env.get("timestamp") or time.time() * 1000),
                             in_group=group_id is not None, sender_id=self.sender_id(sender),
                             files=[f for _, f in files],
                             links=(find_links(text[:MAX_TEXT_CHARS], self.links.own)
                                    if self.links else []),
                             to_brain=to_brain, to_members=to_members)
        self._next_id += 1
        self.inbox.append(msg)
        if files:
            self._attachments[msg.id] = [key for key, _ in files]
        self._origins[msg.id] = Origin(sender, msg.timestamp, msg.in_group)
        oldest = self.inbox[0].id
        self._origins = {i: o for i, o in self._origins.items() if i >= oldest}
        self._attachments = {i: k for i, k in self._attachments.items() if i >= oldest}
        self.audit.record("signal.receive", True, id=msg.id)
        return msg

    def messages_after(self, after: int) -> list[InboundMessage]:
        return [m for m in self.inbox if m.id > after]

    def _message(self, message_id: int) -> InboundMessage | None:
        return next((m for m in self.inbox if m.id == message_id), None)

    async def calendar_file(self, message_id: int, index: int, max_bytes: int) -> bytes:
        """The content of a calendar file in an accepted message."""
        msg = self._message(message_id)
        if msg is None or not 0 <= index < len(msg.files) or not msg.files[index].calendar:
            raise FileUnavailable("no such calendar file")
        return await self._attachment(message_id, index, max_bytes)

    async def file_text(self, message_id: int, index: int) -> SharedText:
        """The text of a PDF in an accepted message."""
        msg = self._message(message_id)
        if msg is None or not 0 <= index < len(msg.files) or not msg.files[index].pdf:
            raise FileUnavailable("no such PDF")
        return await pdf_text(await self._attachment(message_id, index, MAX_DOCUMENT_BYTES))

    async def file_content(self, message_id: int, index: int) -> bytes:
        """A picture or PDF in an accepted message, as it is. The gateway doesn't open it: that
        is for the brain, which has no secrets to lose."""
        msg = self._message(message_id)
        if msg is None or not 0 <= index < len(msg.files) or not (
                msg.files[index].pdf or msg.files[index].image):
            raise FileUnavailable("no such picture or PDF")
        data = await self._attachment(message_id, index, MAX_DOCUMENT_BYTES)
        if not is_picture(data) and not data.startswith(b"%PDF-"):
            raise NoText("I can only open JPEG, PNG and WebP pictures")
        return data

    async def link_content(self, message_id: int, index: int) -> bytes:
        """A PDF linked in an accepted message, as it is."""
        data, _ = await self._linked(message_id, index)
        if not data.startswith(b"%PDF-"):
            raise LinkRefused("it is not a PDF")
        return data

    async def _linked(self, message_id: int, index: int) -> tuple[bytes, str]:
        """What a link in an accepted message leads to. The brain can't name an address itself."""
        msg = self._message(message_id)
        if self.links is None or msg is None or not 0 <= index < len(msg.links):
            raise FileUnavailable("no such link")
        return await self.links.fetch(msg.links[index])

    async def link_text(self, message_id: int, index: int) -> SharedText:
        """The text of a web page (or PDF) linked in an accepted message."""
        data, kind = await self._linked(message_id, index)
        if data.startswith(b"%PDF-"):
            return await pdf_text(data)
        if not is_readable(kind):
            raise LinkRefused("it is not a web page or a PDF")
        title, text = await asyncio.to_thread(page_text, data, kind)
        if sum(c.isalpha() for c in text) < MIN_LETTERS:
            raise NoText("the page has no text I can see (it may need a login or a browser)")
        return SharedText(title=title, text=text[:MAX_TEXT_CHARS],
                          truncated=len(text) > MAX_TEXT_CHARS)

    async def _attachment(self, message_id: int, index: int, max_bytes: int) -> bytes:
        key = self._attachments[message_id][index]
        data = bytearray()
        async with client(transport=self.transport) as http, http.stream(
                "GET", f"{self.base}/v1/attachments/{quote(key, safe='')}") as resp:
            if resp.status_code >= 400:
                raise httpx.HTTPStatusError(f"signal attachment: HTTP {resp.status_code}",
                                            request=resp.request, response=resp)
            async for chunk in resp.aiter_bytes():
                data += chunk
                if len(data) > max_bytes:
                    raise FileTooLarge("the file is too large")
        return bytes(data)

    async def _listen(self) -> None:
        ws_base = self.base.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        url = f"{ws_base}/v1/receive/{quote(self.config.number)}"
        delay = 1.0
        while True:
            try:
                async with websockets.connect(url, max_size=2**20) as ws:
                    delay = 1.0
                    async for raw in ws:
                        try:
                            payload = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(payload, dict):
                            self.accept(payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep listening whatever happens
                log.warning("signal receive: %s; retrying in %.0fs", type(exc).__name__, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
