"""Read-only CalDAV.

The client below can send only PROPFIND, REPORT and GET. RustiCal has no documented
read-only sharing (group members can write), so this is what makes calendar access read-only,
by construction.
"""

from datetime import UTC, date, datetime, timedelta
from xml.etree import ElementTree

import httpx
import icalendar
import recurring_ical_events
from homebrain_contracts import Event

from ..config import AccessConfig, CalendarConfig, Secrets
from ..http import authelia_headers, basic, client

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}

READ_METHODS = frozenset({"PROPFIND", "REPORT", "GET"})


class WriteRefused(Exception):
    pass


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

