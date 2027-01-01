"""The main loop: the morning brief on schedule, and chat messages as they come."""

import asyncio
import logging
import time
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from homebrain_contracts import InboundMessage, wiki_chat_address

from . import changes, chat, papers, people, reminders, wikichat
from .birthdays import Reminders as BirthdayReminders
from .brief import compose, deliver
from .dates import prune as prune_dates
from .dates import send_due as send_due_dates
from .gateway_client import Gateway, PageChanged, llm_refused, retry_after
from .llm import Llm
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)

POLL_SECONDS = 5
# The container's health check (brain/Dockerfile) looks at the age of this file.
ALIVE = Path("/tmp/brain-alive")  # noqa: S108 - a tmpfs of the container's own
ALIVE_SECONDS = 10
# The main loop asks the gateway something every few seconds. Without a finished round or an open
# request for this long, it is stuck.
STUCK_SECONDS = 60


NOT_SENT = ("There was a problem with sending my answer. If you don't see it: what you asked for "
            "may be done already, so please look before you ask again.")


def brief_due(now: datetime, settings: Settings, last: str | None) -> str | None:
    """'send', 'skip' (missed the cut-off) or None."""
    today = now.date().isoformat()
    if last == today or now.time() < settings.brief_time:
        return None
    return "send" if now.time() < settings.brief_cutoff else "skip"


def failure_reply(exc: Exception) -> str:
    """What to tell the family when a message fails. The gateway says only the kind of failure;
    the reason is in its log."""
    if isinstance(exc, PageChanged):
        return "Someone edited that wiki page just now, so I changed nothing. Please try again."
    if refused := llm_refused(exc):
        if (retry_after(refused) or 0) > 3600:
            return "I have used up my language model for today, so that did not work."
        return ("I have asked my language model too often just now, so that did not work. "
                "Please try again in a minute.")
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 502:
        try:
            detail = str(exc.response.json().get("detail", ""))
        except ValueError:
            detail = ""
        if detail.endswith(": login failed"):  # the wiki; shopping.py handles its own
            return ("I can't log in to the wiki right now, so that did not work. The gateway's "
                    "log says why (often the wiki credential in secrets/).")
    return "Sorry, that did not work. Try again later."


def answer_to(msg: InboundMessage) -> str | None:
    """An answer goes where the message came from, and nowhere else. None: the family group."""
    if msg.wiki_chat:
        return wiki_chat_address(msg.wiki_chat)
    return None if msg.in_group else (msg.sender_id or None)


class Runner:
    def __init__(self, settings: Settings, gw: Gateway, store: Store) -> None:
        self.settings = settings
        self.gw = gw
        self.store = store
        self.llm = Llm(gw, settings.model, settings.reasoning,
                   settings.think_tokens)
        self.birthdays = BirthdayReminders(gw, settings, store)
        self._last_reminder_check: datetime | None = None
        self._last_round: float | None = None

    async def tick_brief(self, now: datetime) -> None:
        decision = brief_due(now, self.settings, self.store.get("last_brief"))
        if decision is None:
            return
        today = now.date()
        if decision == "skip":
            log.info("missed the brief for %s (past the cut-off); skipping", today)
            self.store.set("last_brief", today.isoformat())
            return
        brief = await compose(self.gw, self.llm, self.settings, self.store, today)
        scheduled = datetime.combine(today, self.settings.brief_time, now.tzinfo)
        if now - scheduled > timedelta(minutes=15):
            brief.text = "(Sent late, the computer was asleep.)\n\n" + brief.text
        await deliver(self.gw, self.settings, self.store, brief)
        self.store.set("last_brief", today.isoformat())
        log.info("brief for %s sent", today)

    async def tick_reminders(self, now: datetime) -> None:
        # The wiki changes slowly; checking once a minute is plenty.
        if self._last_reminder_check and now - self._last_reminder_check < timedelta(seconds=60):
            return
        self._last_reminder_check = now
        try:
            await send_due_dates(self.gw, self.settings, self.store, now)
        except Exception as exc:  # noqa: BLE001 - the action items still get posted
            log.warning("saved dates: %s", exc)
        await reminders.send_due(self.gw, self.settings, self.store, now)

    async def tick_chat(self) -> None:
        after = int(self.store.get("inbox_after", "0") or 0)
        for msg in await self.gw.inbox(after):
            to = answer_to(msg)
            try:
                handle = wikichat.handle if msg.wiki_chat else chat.handle
                reply = await handle(msg, self.gw, self.llm, self.settings, self.store)
            except Exception as exc:  # noqa: BLE001 - one bad message must not stop the loop
                log.warning("message %s: %s", msg.id, exc)
                reply = failure_reply(exc)
            if reply:
                await self._answer(reply, to, msg.id)
            self.store.set("inbox_after", str(msg.id))
        chat.prune_history(self.store, datetime.now(self.settings.tz))
        prune_dates(self.store, datetime.now(self.settings.tz))
        papers.prune(self.store, datetime.now(self.settings.tz))
        changes.prune(self.store, datetime.now(self.settings.tz))
        wikichat.prune(self.store, datetime.now(self.settings.tz))

    async def _answer(self, reply: str, to: str | None, message_id: int) -> None:
        """The work is done by now. So no reply may be too long to send, and a reply that can't be
        sent doesn't mean that the work failed."""
        reply = people.to_display(changes.fit([reply], self.settings.people),
                                  self.settings.people)
        for text in (reply, NOT_SENT):  # not the same again: it may have arrived all the same
            try:
                await self.gw.send(text, to=to, in_reply_to=message_id)
                return
            except Exception as exc:  # noqa: BLE001 - one bad message must not stop the loop
                log.warning("could not send the answer to message %s: %s", message_id, exc)

    def working(self) -> bool:
        """The main loop has done its first full round and is not stuck since."""
        return self._last_round is not None and min(
            time.monotonic() - self._last_round, self.gw.idle_seconds()) < STUCK_SECONDS

    async def show_alive(self) -> None:
        """Beside the main loop, because one message can keep the model busy for minutes."""
        while True:
            if self.working() and await self.gw.reachable():
                with suppress(OSError):
                    ALIVE.touch()  # noqa: ASYNC240 - in memory
            await asyncio.sleep(ALIVE_SECONDS if self._last_round else 1)

    async def run_forever(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self.show_alive())
            tasks.create_task(self._loop())

    async def _loop(self) -> None:
        log.info("brain running; brief at %s %s", self.settings.brief_time, self.settings.tz)
        while True:
            now = datetime.now(self.settings.tz)
            for job in (self.tick_brief(now), self.tick_reminders(now),
                        self.birthdays.tick(now), self.tick_chat()):
                try:
                    await job
                except Exception as exc:  # noqa: BLE001 - retry on the next tick
                    log.warning("%s", exc)
            self._last_round = time.monotonic()
            await asyncio.sleep(POLL_SECONDS)
