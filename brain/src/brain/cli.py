"""Command line: `brain run`, `brain brief`, `brain check-isolation`, `brain check-model`."""

import argparse
import asyncio
import logging
import socket
import sys
import time
from datetime import date, datetime

import httpx
from pydantic import BaseModel

from .brief import compose, deliver
from .gateway_client import Gateway
from .llm import Llm, LlmError
from .runner import Runner
from .settings import Settings
from .store import Store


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
    gw = Gateway(settings.gateway_url)
    try:
        await Runner(settings, gw, Store(settings.db_path)).run_forever()
    finally:
        await gw.close()


def check_isolation(settings: Settings) -> int:
    """The brain must reach the gateway and nothing else."""
    ok = True
    try:
        httpx.get(f"{settings.gateway_url}/healthz", timeout=5).raise_for_status()
        print("ok    gateway reachable")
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


async def check_model(settings: Settings, gw: Gateway) -> int:
    """Ask the model for text and for JSON, the way the brain does, with invented content."""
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

    ok = True
    for label, ask in [("text", text), ("JSON", structured)]:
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


async def _check_model(settings: Settings) -> int:
    gw = Gateway(settings.gateway_url)
    try:
        return await check_model(settings, gw)
    finally:
        await gw.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(prog="brain")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="run the scheduler and chat loop")
    b = sub.add_parser("brief", help="print today's brief")
    b.add_argument("--send", action="store_true", help="also send it and save it to the wiki")
    b.add_argument("--date", type=date.fromisoformat, default=None)
    sub.add_parser("check-isolation", help="check the brain reaches only the gateway")
    sub.add_parser("check-model", help="ask the model two test questions, without family data")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.cmd == "run":
        asyncio.run(_run(settings))
    elif args.cmd == "brief":
        asyncio.run(_brief(settings, args.date or datetime.now(settings.tz).date(), args.send))
    elif args.cmd == "check-model":
        sys.exit(asyncio.run(_check_model(settings)))
    else:
        sys.exit(check_isolation(settings))


if __name__ == "__main__":
    main()
