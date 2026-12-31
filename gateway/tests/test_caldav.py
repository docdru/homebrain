import time
from datetime import UTC, datetime

import pytest
from gateway.config import CalendarConfig
from gateway.connectors import caldav
from gateway.connectors.caldav import ReadOnlyDavClient, WriteRefused


@pytest.mark.parametrize("method", ["PUT", "DELETE", "POST", "PROPPATCH", "MKCOL", "MOVE",
                                    "COPY", "LOCK", "patch"])
async def test_dav_client_cannot_write(method):
    with pytest.raises(WriteRefused):
        await ReadOnlyDavClient({}).request(method, "https://dav.example.org/x")


def event(rule: str, start: str = "20261201T080000Z") -> str:
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nBEGIN:VEVENT\r\nUID:a\r\n"
            f"DTSTART:{start}\r\nSUMMARY:Drops\r\nRRULE:{rule}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def on(*items: str) -> list:
    cal = CalendarConfig(id="family", url="https://dav.example.org/", credential="x")
    return caldav.expand(cal, list(items), datetime(2026, 12, 1, tzinfo=UTC),
                         datetime(2026, 12, 3, tzinfo=UTC))


@pytest.mark.parametrize("rule", ["FREQ=SECONDLY", "FREQ=MINUTELY", "FREQ=DAILY;INTERVAL=0",
                                  "FREQ=HOURLY;BYMONTH=2;BYMONTHDAY=30",
                                  "FREQ=DAILY;BYHOUR=1,2,3,4,5;BYMINUTE=1,2,3,4,5"])
def test_an_entry_that_repeats_too_often_counts_once(rule):
    began = time.monotonic()
    assert [e.title for e in on(event(rule), event("FREQ=DAILY;COUNT=1"))] == ["Drops", "Drops"]
    assert time.monotonic() - began < 2


def test_every_few_hours_is_fine():
    assert len(on(event("FREQ=HOURLY;INTERVAL=8"))) == 5
    assert len(on(event("FREQ=DAILY;BYHOUR=8,20"))) == 4


def test_too_many_entries_are_refused(monkeypatch):
    monkeypatch.setattr(caldav, "MAX_EVENTS", 3)
    with pytest.raises(caldav.CalendarTooLarge):
        on(event("FREQ=HOURLY"))
    monkeypatch.setattr(caldav, "EXPAND_SECONDS", -1)
    with pytest.raises(caldav.CalendarTooLarge):
        on(event("FREQ=DAILY"))
