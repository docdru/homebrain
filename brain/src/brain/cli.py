"""Command line: `brain run`, `brain brief`, `brain check-isolation`."""

import argparse
import asyncio
import logging
import socket
import sys
from datetime import date, datetime

import httpx

from .brief import compose, deliver
from .gateway_client import Gateway
from .llm import Llm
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
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.cmd == "run":
        asyncio.run(_run(settings))
    elif args.cmd == "brief":
        asyncio.run(_brief(settings, args.date or datetime.now(settings.tz).date(), args.send))
    else:
        sys.exit(check_isolation(settings))


if __name__ == "__main__":
    main()
