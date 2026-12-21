from datetime import time
from zoneinfo import ZoneInfo

import httpx
import pytest
from brain.gateway_client import Gateway
from brain.llm import Llm
from brain.settings import Settings
from brain.store import Store
from brain_fakes import FakeGateway


@pytest.fixture
def fake() -> FakeGateway:
    return FakeGateway(pages={"Todos/Family.md": "# Todos\n- [ ] Buy stamps\n- [x] Old\n"})


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(gateway_url="http://gateway", db_path=tmp_path / "brain.sqlite",
                    tz=ZoneInfo("Europe/Berlin"), brief_time=time(7, 0),
                    brief_cutoff=time(12, 0), model="test-model")


@pytest.fixture
async def gw(fake):
    g = Gateway("http://gateway", transport=httpx.MockTransport(fake.handler))
    yield g
    await g.close()


@pytest.fixture
def llm(gw, settings) -> Llm:
    return Llm(gw, settings.model, settings.reasoning, settings.think_tokens)


@pytest.fixture
def store(settings) -> Store:
    return Store(settings.db_path)
