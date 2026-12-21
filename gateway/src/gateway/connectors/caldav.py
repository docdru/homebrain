"""CalDAV: read-only for the family's calendars, writable only for the brain's own.

ReadOnlyDavClient can send only PROPFIND, REPORT and GET. RustiCal has no documented
read-only sharing, so this is what makes the family's calendars read-only, by construction.
OwnCalendarWriter is a separate client bound to the brain's own calendar collection: it can
only put or delete single events there, with ids the brain created.
"""

import json
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from xml.etree import ElementTree

import httpx
import icalendar
import recurring_ical_events
from homebrain_contracts import Event, OwnEventCreate

from ..config import AccessConfig, CalendarConfig, OwnCalendarConfig, Secrets
from ..http import authelia_headers, basic, client

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}

READ_METHODS = frozenset({"PROPFIND", "REPORT", "GET"})


class WriteRefused(Exception):
    pass


OWN_UID = re.compile(r"^homebrain-[0-9a-f]{32}$")


class ReadOnlyDavClient:
    def __init__(self, headers: dict[str, str],
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._headers = headers
        self._transport = transport

    async def request(self, method: str, url: str, body: str | None = None,
                      headers: dict[str, str] | None = None) -> httpx.Response:
        if method.upper() not in READ_METHODS:
            raise WriteRefused(f"{method} is not a read method")
        async with client(transport=self._transport) as http:
            return await http.request(method.upper(), url, content=body,
                                      headers={**self._headers, **(headers or {})})


def _fmt(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def calendar_query(start: datetime, end: datetime) -> str:
    return f"""<?xml version="1.0" encoding="utf-8"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><c:calendar-data/></d:prop>
  <c:filter>
    <c:comp-filter name="VCALENDAR">
      <c:comp-filter name="VEVENT">
        <c:time-range start="{_fmt(start)}" end="{_fmt(end)}"/>
      </c:comp-filter>
    </c:comp-filter>
  </c:filter>
</c:calendar-query>"""


def parse_multistatus(xml_text: str) -> list[str]:
    root = ElementTree.fromstring(xml_text)  # noqa: S314 - response from a configured server
    return [el.text for el in root.iterfind(".//c:calendar-data", NS) if el.text]


def expand(cal: CalendarConfig, ics_items: list[str], start: datetime,
           end: datetime) -> list[Event]:
    events: list[Event] = []
    for item in ics_items:
        parsed = icalendar.Calendar.from_ical(item)
        for comp in recurring_ical_events.of(parsed).between(start, end):
            if comp.name != "VEVENT":
                continue
            if str(comp.get("STATUS", "")).upper() == "CANCELLED":
                continue
            dtstart = comp.decoded("DTSTART")
            dtend = comp.decoded("DTEND") if comp.get("DTEND") else None
            all_day = isinstance(dtstart, date) and not isinstance(dtstart, datetime)
            if all_day and dtend is None:
                dtend = dtstart + timedelta(days=1)
            events.append(Event(
                calendar=cal.id,
                uid=str(comp.get("UID", "")),
                title=str(comp.get("SUMMARY", "(no title)")),
                start=dtstart,
                end=dtend,
                all_day=all_day,
                location=None if "location" in cal.hide_fields else _opt(comp.get("LOCATION")),
                description=(None if "description" in cal.hide_fields
                             else _opt(comp.get("DESCRIPTION"))),
            ))
    return events


def _opt(value: object) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text[:2000] or None


def _sort_key(e: Event) -> datetime:
    s = e.start
    if isinstance(s, datetime):
        return s if s.tzinfo else s.replace(tzinfo=UTC)
    return datetime(s.year, s.month, s.day, tzinfo=UTC)


class CalendarConnector:
    def __init__(self, config: AccessConfig, secrets: Secrets,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self.secrets = secrets
        self.transport = transport
        self.calendars = {c.id: c for c in config.calendars}
        own = config.own_calendar
        if own:
            # Read like any other calendar; writes go through OwnCalendarWriter only.
            self.calendars[own.id] = CalendarConfig(id=own.id, url=own.url,
                                                    credential=own.credential,
                                                    behind_authelia=own.behind_authelia)

    async def events(self, ids: list[str], start: datetime, end: datetime) -> list[Event]:
        out: list[Event] = []
        for cal_id in ids:
            cal = self.calendars[cal_id]
            user, token = self.secrets.user_and_password(cal.credential)
            headers = {"Authorization": basic(user, token),
                       **authelia_headers(self.config, self.secrets, cal.behind_authelia)}
            dav = ReadOnlyDavClient(headers, self.transport)
            resp = await dav.request("REPORT", cal.url, calendar_query(start, end),
                                     {"Depth": "1",
                                      "Content-Type": "application/xml; charset=utf-8"})
            if resp.status_code != 207:
                raise httpx.HTTPStatusError(f"calendar {cal_id}: HTTP {resp.status_code}",
                                            request=resp.request, response=resp)
            out.extend(expand(cal, parse_multistatus(resp.text), start, end))
        out.sort(key=_sort_key)
        return out


def build_event(uid: str, event: OwnEventCreate, now: datetime) -> bytes:
    """One VEVENT, times in UTC, with an optional display alarm."""
    cal = icalendar.Calendar()
    cal.add("prodid", "-//homebrain//gateway//EN")
    cal.add("version", "2.0")
    ev = icalendar.Event()
    ev.add("uid", uid)
    ev.add("dtstamp", now.astimezone(UTC))
    ev.add("summary", event.title)
    start, end = event.start, event.end
    if isinstance(start, datetime):
        if start.tzinfo is None:
            raise ValueError("start needs a time zone")
        start = start.astimezone(UTC)
        if end is None:
            end = start + timedelta(minutes=30)
        if not isinstance(end, datetime) or end.tzinfo is None:
            raise ValueError("end must be a time with a time zone, like start")
        end = end.astimezone(UTC)
    else:
        if end is None:
            end = start + timedelta(days=1)
        if isinstance(end, datetime):
            raise ValueError("an all-day event needs a date as end")
    if end <= start:  # type: ignore[operator]
        raise ValueError("end must be after start")
    ev.add("dtstart", start)
    ev.add("dtend", end)
    if event.description:
        ev.add("description", event.description)
    if event.alarm_minutes_before is not None:
        alarm = icalendar.Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", event.title)
        alarm.add("trigger", timedelta(minutes=-event.alarm_minutes_before))
        ev.add_component(alarm)
    cal.add_component(ev)
    return cal.to_ical()


class OwnCalendarWriter:
    """Puts and deletes single events in the brain's own calendar collection, nowhere else."""

    def __init__(self, config: AccessConfig, secrets: Secrets, state_dir: Path,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        assert config.own_calendar is not None
        self.own: OwnCalendarConfig = config.own_calendar
        self.config = config
        self.secrets = secrets
        self.transport = transport
        self.state_file = state_dir / "own-calendar-created.json"
        state_dir.mkdir(parents=True, exist_ok=True)

    def _url(self, uid: str) -> str:
        if not OWN_UID.match(uid):
            raise WriteRefused("not an event the brain created")
        return f"{self.own.url}{uid}.ics"

    def _headers(self) -> dict[str, str]:
        user, token = self.secrets.user_and_password(self.own.credential)
        return {"Authorization": basic(user, token),
                **authelia_headers(self.config, self.secrets, self.own.behind_authelia)}

    def _created_today(self) -> int:
        try:
            data = json.loads(self.state_file.read_text())
        except (OSError, ValueError):
            return 0
        return int(data.get("count", 0)) if data.get("date") == date.today().isoformat() else 0

    async def create(self, event: OwnEventCreate) -> str:
        created = self._created_today()
        if created >= self.own.max_new_per_day:
            raise WriteRefused("daily limit for new events reached")
        uid = f"homebrain-{uuid.uuid4().hex}"
        body = build_event(uid, event, datetime.now(UTC))
        async with client(transport=self.transport) as http:
            resp = await http.put(self._url(uid), content=body, headers={
                **self._headers(), "Content-Type": "text/calendar; charset=utf-8",
                "If-None-Match": "*"})
        if resp.status_code not in {200, 201, 204}:
            raise httpx.HTTPStatusError(f"own calendar: HTTP {resp.status_code}",
                                        request=resp.request, response=resp)
        self.state_file.write_text(json.dumps({"date": date.today().isoformat(),
                                               "count": created + 1}))
        return uid

    async def delete(self, uid: str) -> bool:
        url = self._url(uid)
        async with client(transport=self.transport) as http:
            resp = await http.delete(url, headers=self._headers())
        if resp.status_code == 404:
            return False
        if resp.status_code not in {200, 204}:
            raise httpx.HTTPStatusError(f"own calendar: HTTP {resp.status_code}",
                                        request=resp.request, response=resp)
        return True
