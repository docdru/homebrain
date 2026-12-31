"""Command line: `brain run`, `brain brief`, `brain check-isolation`, `brain check-model`."""

import argparse
import asyncio
import io
import logging
import re
import signal
import socket
import sys
import time
from datetime import date, datetime

import httpx
from homebrain_contracts import logs
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel

from . import assistant_check, ocr, understanding_check
from .brief import compose, deliver
from .gateway_client import Gateway
from .llm import Llm, LlmError
from .runner import Runner
from .settings import Settings
from .store import Store

log = logging.getLogger(__name__)


async def _brief(settings: Settings, day: date, send: bool) -> None:
    gw = Gateway(settings.gateway_url)
    try:
        store = Store(settings.db_path)
        brief = await compose(gw, Llm(gw, settings.model, settings.reasoning,
                   settings.think_tokens), settings, store, day)
        print(brief.text)
        if send:
            await deliver(gw, settings, store, brief)
            print("\n(sent and saved)")
    finally:
        await gw.close()


async def _run(settings: Settings) -> None:
    # Docker stops the container with SIGTERM, which the first process of a container ignores unless
    # it asks for it. Cancelling stops between two steps, so never halfway through a database write.
    main_task = asyncio.current_task()
    assert main_task
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, main_task.cancel)
    gw = Gateway(settings.gateway_url)
    try:
        await Runner(settings, gw, Store(settings.db_path)).run_forever()
    except asyncio.CancelledError:
        log.info("stopped")
    finally:
        await gw.close()


async def _token_works(settings: Settings) -> bool:
    gw = Gateway(settings.gateway_url)
    try:
        await gw.capabilities()
        return True
    except httpx.HTTPError:
        return False
    finally:
        await gw.close()


def check_isolation(settings: Settings) -> int:
    """The brain must reach the gateway and nothing else, and nobody else may use the gateway."""
    ok = True
    try:
        httpx.get(f"{settings.gateway_url}/healthz", timeout=5).raise_for_status()
        print("ok    gateway reachable")
        open_to_all = httpx.get(f"{settings.gateway_url}/v1/capabilities", timeout=5
                                ).status_code != 401
        for good, text in ((asyncio.run(_token_works(settings)), "the gateway accepts the brain"),
                           (not open_to_all, "the gateway refuses callers without the token")):
            print(f"{'ok   ' if good else 'FAIL '} {text}")
            ok = ok and good
    except httpx.HTTPError as exc:
        print(f"FAIL  gateway not reachable: {exc}")
        ok = False
    for host, port in [("1.1.1.1", 443), ("example.com", 443), ("host.docker.internal", 11434),
                       ("signal", 8080)]:
        try:
            with socket.create_connection((host, port), timeout=3):
                print(f"FAIL  reached {host}:{port}")
                ok = False
        except OSError:
            print(f"ok    {host}:{port} not reachable")
    return 0 if ok else 1


class _Appointment(BaseModel):
    title: str
    date: date


def _test_page(text: str) -> bytes:
    image = Image.new("RGB", (900, 300), "white")
    ImageDraw.Draw(image).text((40, 100), text, "black", ImageFont.load_default(size=60))
    out = io.BytesIO()
    image.save(out, "JPEG")
    return out.getvalue()


async def check_model(settings: Settings, gw: Gateway) -> int:
    """Ask the model for text and for JSON, and the image model to read a picture, the way the brain
    does, with invented content."""
    llm = Llm(gw, settings.model, settings.reasoning, settings.think_tokens)
    print(f"model {settings.model}, BRAIN_REASONING={settings.reasoning or '(empty)'}")

    async def text() -> str:
        return await llm.text("Answer in one short English sentence.",
                              "Was ist ein Hausgeist?", max_tokens=100)

    async def structured() -> str:
        got = await llm.structured(
            "Read the title and the date (YYYY-MM-DD) from the note. Answer as JSON with the "
            "fields title and date.",
            "Elternabend am 14. Januar 2027 um 19 Uhr", _Appointment, max_tokens=100)
        if got.date != date(2027, 1, 14):
            raise LlmError(f"read the wrong date: {got.date}")
        return f"{got.title}, {got.date}"

    async def seeing() -> str:
        # The date is only in the picture, so a model that can't see can't get it right.
        got = " ".join((await ocr.read([_test_page("Zahnarzt 23. Juni 2028")], llm, settings)
                        ).split())
        # Only the words count: models set their own line breaks and separators.
        if "23 Juni 2028" not in " ".join(re.findall(r"\w+", got)):
            raise LlmError(f"read the wrong text: {got[:100]!r}. Can this model see pictures?")
        return got[:100]

    checks = [("text", text), ("JSON", structured)]
    if settings.image_model:
        print(f"model for pictures {settings.image_model}")
        checks.append(("pictures", seeing))
    else:
        print("skip  pictures: BRAIN_IMAGE_MODEL is not set, so photos and scans are not read")
    ok = True
    for label, ask in checks:
        start = time.monotonic()
        try:
            answer = await ask()
            print(f"ok    {label} in {time.monotonic() - start:.1f} s: {answer}")
        except httpx.HTTPStatusError as exc:
            print(f"FAIL  {label}: {exc.response.text}")
            ok = False
        except (httpx.HTTPError, LlmError) as exc:
            print(f"FAIL  {label}: {exc or type(exc).__name__}")
            ok = False
    return 0 if ok else 1


async def check_understanding(settings: Settings, gw: Gateway, own: str = "",
                              only_own: bool = False,
                              times: int = understanding_check.TIMES,
                              per_minute: int | None = None) -> int:
    """Ask the model what the family wants in many invented messages, and compare. `own`: more
    messages in the same form, from the person who runs it."""
    llm = Llm(gw, settings.model, settings.reasoning, settings.think_tokens, waits=())
    cases = [] if only_own else understanding_check.built_in()
    cases += understanding_check.parse(own, own=True)
    if not cases:
        print("no messages to test")
        return 1
    print(f"model {settings.model}, BRAIN_REASONING={settings.reasoning or '(empty)'}, "
          f"{len(cases)} messages, {times} times each")
    ran = await understanding_check.run(
        cases, llm, times, per_minute, lambda line: print(line, file=sys.stderr, flush=True))
    text, passed = understanding_check.report(ran)
    print(text)
    print("\npassed" if passed else "\nnot passed")
    return 0 if passed else 1


async def _check_assistant(settings: Settings, times: int, per_minute: int | None) -> int:
    gw = Gateway(settings.gateway_url)
    try:
        llm = Llm(gw, settings.model, settings.reasoning, settings.think_tokens)
        print(f"model {settings.model}, {len(assistant_check.CASES)} requests, {times} times each")
        results = await assistant_check.run(
            llm, settings, times, per_minute,
            lambda line: print(line, file=sys.stderr, flush=True))
    finally:
        await gw.close()
    text, passed = assistant_check.summary(results)
    print(f"{text}\n\n{'passed' if passed else 'not passed'}")
    return 0 if passed else 1


async def _check_understanding(settings: Settings, own: str, only_own: bool, times: int,
                               per_minute: int | None) -> int:
    gw = Gateway(settings.gateway_url)
    try:
        return await check_understanding(settings, gw, own, only_own, times, per_minute)
    finally:
        await gw.close()


async def _check_model(settings: Settings) -> int:
    gw = Gateway(settings.gateway_url)
    try:
        return await check_model(settings, gw)
    finally:
        await gw.close()


def _count(text: str) -> int:
    if (n := int(text)) < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def main() -> None:
    logs.setup()
    parser = argparse.ArgumentParser(prog="brain")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="run the scheduler and chat loop")
    b = sub.add_parser("brief", help="print today's brief")
    b.add_argument("--send", action="store_true", help="also send it and save it to the wiki")
    b.add_argument("--date", type=date.fromisoformat, default=None)
    sub.add_parser("check-isolation", help="check the brain reaches only the gateway")
    sub.add_parser("check-model", help="ask the models a few test questions, without family data")
    u = sub.add_parser("check-understanding",
                       help="test how well the model understands invented messages")
    u.add_argument("--own", action="store_true",
                   help="also read your own messages from the standard input")
    u.add_argument("--only-own", action="store_true", help="read and test only your own messages")
    u.add_argument("--times", type=_count, default=understanding_check.TIMES,
                   help="how often to ask each message (default: %(default)s)")
    u.add_argument("--per-minute", type=_count, default=None,
                   help="calls a minute (default: half of what the model server allows, or "
                        f"{understanding_check.PER_MINUTE} if it doesn't say)")
    a = sub.add_parser("check-assistant",
                       help="test what the model does with requests about invented pages")
    a.add_argument("--times", type=_count, default=1, help="how often (default: %(default)s)")
    a.add_argument("--per-minute", type=_count, default=None, help="calls a minute")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.cmd == "run":
        asyncio.run(_run(settings))
    elif args.cmd == "brief":
        asyncio.run(_brief(settings, args.date or datetime.now(settings.tz).date(), args.send))
    elif args.cmd == "check-assistant":
        sys.exit(asyncio.run(_check_assistant(settings, args.times, args.per_minute)))
    elif args.cmd == "check-understanding":
        own = sys.stdin.read() if args.own or args.only_own else ""
        sys.exit(asyncio.run(_check_understanding(
            settings, own, args.only_own, args.times, args.per_minute)))
    elif args.cmd == "check-model":
        sys.exit(asyncio.run(_check_model(settings)))
    else:
        sys.exit(check_isolation(settings))


if __name__ == "__main__":
    main()
