"""Fake upstream servers for the invented test family."""

import json
from dataclasses import dataclass, field

import httpx

ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//test//EN
BEGIN:VEVENT
UID:swim-1
DTSTART;TZID=Europe/Berlin:20261207T170000
DTEND;TZID=Europe/Berlin:20261207T180000
RRULE:FREQ=WEEKLY;BYDAY=MO
SUMMARY:Schwimmkurs Mia
LOCATION:Hallenbad
DESCRIPTION:Secret note that must be hidden
END:VEVENT
BEGIN:VEVENT
UID:trip-1
DTSTART;VALUE=DATE:20261222
DTEND;VALUE=DATE:20261224
SUMMARY:Visit grandparents
END:VEVENT
END:VCALENDAR
"""


def vcard(*lines: str) -> str:
    return "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", *lines, "END:VCARD", ""])


FAMILY_CONTACTS = [
    vcard("FN:Mia Example", "BDAY:2018-12-28", "TEL:+10000000099",
          "ADR:;;1 Hidden Street;Town;;;"),
    vcard("FN:Oma Example", "item1.BDAY;VALUE=date;X-APPLE-OMIT-YEAR=1604:1604-02-29"),
    vcard("FN:Broken Date", "BDAY;VALUE=text:circa spring"),
]
ALEX_CONTACTS = [
    vcard("FN:Oma Example", "BDAY:19500229"),
    vcard("FN:Colleague Example", "BDAY:--0103", "EMAIL:colleague@example.org"),
]


def addressbook(*vcards: str) -> str:
    responses = "".join(
        f"<d:response><d:href>/card/{i}.vcf</d:href><d:propstat><d:prop>"
        f"<c:address-data><![CDATA[{v}]]></c:address-data></d:prop>"
        f"<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        for i, v in enumerate(vcards))
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
            f'xmlns:c="urn:ietf:params:xml:ns:carddav">{responses}</d:multistatus>')


def multistatus(*items: str) -> str:
    responses = "".join(
        f"<d:response><d:href>/cal/{i}.ics</d:href><d:propstat><d:prop>"
        f"<c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop>"
        f"<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"
        for i, ics in enumerate(items))
    return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" '
            f'xmlns:c="urn:ietf:params:xml:ns:caldav">{responses}</d:multistatus>')


@dataclass
class Upstreams:
    requests: list[httpx.Request] = field(default_factory=list)
    file_link_host: str = "files.example.org"
    sent: list[dict] = field(default_factory=list)
    reactions: list[tuple[str, dict]] = field(default_factory=list)
    uploads: list[bytes] = field(default_factory=list)
    attachments: dict[str, bytes] = field(default_factory=dict)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host, path = request.url.host, request.url.path
        if host == "dav.example.org":
            if request.method != "REPORT":
                return httpx.Response(405)
            if path.startswith("/carddav/"):
                book = FAMILY_CONTACTS if "/family/" in path else ALEX_CONTACTS
                return httpx.Response(207, text=addressbook(*book))
            return httpx.Response(207, text=multistatus(ICS))
        if host == "files.example.org":
            return self._seafile(request, path)
        if host == "signal" and path == "/v1/attachments":
            return httpx.Response(200, json=list(self.attachments))
        if host == "signal" and request.method == "DELETE" and path.startswith("/v1/attachments/"):
            gone = self.attachments.pop(path.removeprefix("/v1/attachments/"), None)
            return httpx.Response(404 if gone is None else 204)
        if host == "signal" and path.startswith("/v1/attachments/"):
            data = self.attachments.get(path.removeprefix("/v1/attachments/"))
            return httpx.Response(404) if data is None else httpx.Response(200, content=data)
        if host == "signal" and path.startswith("/v1/reactions/"):
            self.reactions.append((request.method, json.loads(request.content)))
            return httpx.Response(204)
        if host == "signal":
            self.sent.append(json.loads(request.content))
            return httpx.Response(201, json={"timestamp": "1"})
        if host == "host.docker.internal":
            body = json.loads(request.content)
            return httpx.Response(200, json={"model": body["model"], "stream": body["stream"],
                                             "reasoning_effort": body.get("reasoning_effort"),
                                             "choices": [{"message": {"content": "hi"}}]})
        return httpx.Response(599, text=f"unexpected host {host}")

    def _seafile(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/api2/auth-token/":
            return httpx.Response(200, json={"token": "tok-1"})
        if not path.startswith("/seafhttp/") and request.headers.get("Authorization") != (
                "Token tok-1"):
            return httpx.Response(401)
        if path == "/api2/repos/lib1/dir/":
            return httpx.Response(200, json=[
                {"type": "file", "name": "Brief Schule.txt", "size": 120, "mtime": 1000},
                {"type": "dir", "name": "Old", "mtime": 900},
            ])
        if path == "/api2/repos/lib1/file/":
            return httpx.Response(200, json=f"https://{self.file_link_host}/seafhttp/files/x/f")
        if path == "/seafhttp/files/x/f":
            return httpx.Response(200, content=b"Liebe Eltern, am 15.01. ist Elternabend.")
        if path == "/api2/repos/lib1/upload-link/":
            return httpx.Response(200, json="https://files.example.org/seafhttp/upload-api/u1")
        if path == "/seafhttp/upload-api/u1":
            self.uploads.append(request.content)
            return httpx.Response(200, text="ok")
        return httpx.Response(404)
