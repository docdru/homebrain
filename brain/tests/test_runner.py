import asyncio
import os
import signal
import time

import httpx
import pytest
from brain.gateway_client import Gateway

from brain import cli, runner


@pytest.fixture
def make(settings, store, tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ALIVE", tmp_path / "alive")
    return lambda handler: runner.Runner(settings, Gateway(
        "http://gateway", transport=httpx.MockTransport(handler)), store)


async def alive(r: runner.Runner) -> bool:
    runner.ALIVE.unlink(missing_ok=True)
    task = asyncio.create_task(r.show_alive())
    await asyncio.sleep(0.05)
    task.cancel()
    return runner.ALIVE.exists()


async def test_the_health_file_needs_the_gateway(make):
    def down(request):
        raise httpx.ConnectError("no")
    for handler, expected in ((lambda _: httpx.Response(200), True),
                              (lambda _: httpx.Response(503), False), (down, False)):
        r = make(handler)
        r._last_round = time.monotonic()
        assert await alive(r) is expected


async def test_the_health_file_needs_a_first_round_and_progress(make, monkeypatch):
    r = make(lambda _: httpx.Response(200))
    assert not await alive(r)  # no main loop
    r._last_round = time.monotonic() - runner.STUCK_SECONDS - 1
    assert not await alive(r)  # stuck, although the check itself reached the gateway
    assert not await alive(r)
    await r.gw.http.get("/v1/messages")
    assert await alive(r)


async def test_a_slow_model_is_not_stuck(make):
    answer = asyncio.Event()

    async def handler(request):
        if "llm" in request.url.path:
            await answer.wait()
        return httpx.Response(200, json={})
    r = make(handler)
    r._last_round = time.monotonic() - 900
    asked = asyncio.create_task(r.gw.chat({}))
    await asyncio.sleep(0.01)
    assert await alive(r)
    answer.set()
    await asked


async def test_the_loop_counts_its_rounds(make):
    r = make(lambda request: httpx.Response(200 if request.url.path == "/healthz" else 404))
    task = asyncio.create_task(r.run_forever())
    await asyncio.sleep(1.5)  # a round that fails fast, then the next look
    task.cancel()
    assert runner.ALIVE.exists()


async def test_sigterm_ends_the_run(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "ALIVE", tmp_path / "alive")
    asyncio.get_running_loop().call_later(0.1, os.kill, os.getpid(), signal.SIGTERM)
    async with asyncio.timeout(5):
        await cli._run(settings)
