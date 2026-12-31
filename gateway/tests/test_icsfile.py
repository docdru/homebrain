import time
from datetime import UTC, date, datetime, timedelta

import pytest
from gateway.connectors import icsfile
from gateway.connectors.icsfile import NotACalendar, parse

TODAY = date(2026, 12, 23)


def ics(*events: str, head: str = "") -> bytes:
    body = "".join(f"BEGIN:VEVENT\n{e.strip()}\nEND:VEVENT\n" for e in events)
    return f"BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:x\n{head}{body}END:VCALENDAR\n".encode()


ALARM = "BEGIN:VALARM\nACTION:DISPLAY\nTRIGGER:-PT5H\nEND:VALARM"


def test_repeats_are_written_out_with_exceptions_and_moved_dates():
    found = parse(ics(
        "UID:a\nDTSTART;VALUE=DATE:20270107\nRRULE:FREQ=WEEKLY;COUNT=4\n"
        "EXDATE;VALUE=DATE:20270114\nSUMMARY:Paper\n" + ALARM,
        "UID:a\nRECURRENCE-ID;VALUE=DATE:20270121\nDTSTART;VALUE=DATE:20270122\nSUMMARY:Paper",
        head="X-WR-CALNAME:Waste\n"), TODAY)
    assert found.name == "Waste"
    assert [d.start for d in found.dates] == [date(2027, 1, 7), date(2027, 1, 22),
                                              date(2027, 1, 28)]
    assert found.dates[0].reminders == [datetime(2027, 1, 6, 19, 0)]
    assert (found.first, found.until, found.unreadable) == (date(2027, 1, 7), None, 0)


def test_times_keep_their_zone_and_absolute_alarms_work():
    found = parse(ics(
        "UID:a\nDTSTART;TZID=Europe/Berlin:20270302T143000\nDURATION:PT1H\nSUMMARY:Dentist\n"
        "LOCATION:Main Street 1\nBEGIN:VALARM\nACTION:DISPLAY\n"
        "TRIGGER;VALUE=DATE-TIME:20270301T180000Z\nEND:VALARM\n"
        "BEGIN:VALARM\nACTION:EMAIL\nTRIGGER:-PT1H\nEND:VALARM"), TODAY)
    [d] = found.dates
    assert d.start.isoformat() == "2027-03-02T14:30:00+01:00"
    assert d.end - d.start == timedelta(hours=1)
    assert d.location == "Main Street 1"
    assert d.reminders == [datetime(2027, 3, 1, 18, 0, tzinfo=UTC)]


def test_past_cancelled_and_broken_entries_do_not_lose_the_rest():
    found = parse(ics(
        "UID:old\nDTSTART;VALUE=DATE:20260105\nSUMMARY:Old",
        "UID:off\nDTSTART;VALUE=DATE:20270105\nSTATUS:CANCELLED\nSUMMARY:Off",
        "UID:bad\nDTSTART:garbage\nSUMMARY:Bad",
        "DTSTART;VALUE=DATE:20270106\nSUMMARY:No id",
        "DTSTART;VALUE=DATE:20270107\nSUMMARY:No id either"), TODAY)
    assert [d.title for d in found.dates] == ["No id", "No id either"]
    assert found.unreadable == 1 and found.first == date(2026, 1, 5)


def test_endless_series_stop_and_say_so():
    found = parse(ics("UID:a\nDTSTART;VALUE=DATE:20200101\nRRULE:FREQ=YEARLY\nSUMMARY:Year"),
                  TODAY)
    assert [d.start for d in found.dates] == [date(2027, 1, 1), date(2028, 1, 1)]
    assert found.until == TODAY + icsfile.AHEAD - timedelta(days=1)
    daily = parse(ics(*[f"UID:{i}\nDTSTART;VALUE=DATE:20270101\nRRULE:FREQ=DAILY\nSUMMARY:{i}"
                        for i in range(2)]), TODAY)
    assert len(daily.dates) == icsfile.MAX_DATES
    assert daily.until == daily.dates[-1].start


@pytest.mark.parametrize("rule", ["FREQ=SECONDLY", "FREQ=HOURLY", "FREQ=DAILY;BYSECOND=1,2,3",
                                  "FREQ=DAILY;BYHOUR=1,2,3;BYMINUTE=1,2",
                                  "FREQ=DAILY;INTERVAL=0"])
def test_rules_that_would_explode_are_refused_quickly(rule):
    began = time.monotonic()
    found = parse(ics(f"UID:a\nDTSTART:20270101T000000Z\nRRULE:{rule}\nSUMMARY:x"), TODAY)
    assert found.dates == [] and found.unreadable == 1
    assert time.monotonic() - began < 2


@pytest.mark.parametrize("data", [
    b"", b"%PDF-1.7 not a calendar", b"\xff\xfe\x00", b"BEGIN:VCALENDAR",
    b"x" * (icsfile.MAX_BYTES + 1),
    ics(*["DTSTART;VALUE=DATE:20270101"] * (icsfile.MAX_ENTRIES + 1))])
def test_other_files_are_refused(data):
    with pytest.raises(NotACalendar):
        parse(data, TODAY)


def test_windows_encoding():
    [d] = parse(ics("UID:a\nDTSTART;VALUE=DATE:20270101\nSUMMARY:Grünabfuhr").decode()
                .encode("cp1252"), TODAY).dates
    assert d.title == "Grünabfuhr"
