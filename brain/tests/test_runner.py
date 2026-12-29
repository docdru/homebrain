import asyncio
import os
import signal

import httpx
import pytest
from brain.gateway_client import Gateway

from brain import cli, runner


@pytest.mark.parametrize("answer,alive", [(200, True), (503, False), (None, False)])
async def test_the_health_file_needs_the_gateway(settings, store, tmp_path, monkeypatch,
                                                 answer, alive):
    def handler(request):
        if answer is None:
            raise httpx.ConnectError("no")
        return httpx.Response(answer)
    monkeypatch.setattr(runner, "ALIVE", tmp_path / "alive")
    gw = Gateway("http://gateway", transport=httpx.MockTransport(handler))
    task = asyncio.create_task(runner.Runner(settings, gw, store).show_alive())
    await asyncio.sleep(0.05)
    task.cancel()
    await gw.close()
    assert (tmp_path / "alive").exists() is alive


async def test_sigterm_ends_the_run(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "ALIVE", tmp_path / "alive")
    asyncio.get_running_loop().call_later(0.1, os.kill, os.getpid(), signal.SIGTERM)
    async with asyncio.timeout(5):
        await cli._run(settings)
