"""PDFs and web pages the family shares: what is read, and which addresses are refused."""

import httpx
import pytest
from fastapi.testclient import TestClient
from gateway.app import create_app
from gateway.config import AccessConfig, Secrets
from gateway.connectors import weblink
from gateway.connectors.weblink import LinkReader, LinkRefused, find_links, own_hosts, page_text
from gw_helpers import GROUP_ID, GROUP_INTERNAL, HEADERS, TOKEN

LETTER = "Dear parents, please return the form by 15 January."
PUBLIC = "93.184.215.14"
HOSTS = {"school.example.org": [PUBLIC], "dav.example.org": ["93.184.215.99"],
         "blog.example.org": ["93.184.215.99"], "router.example.org": ["192.168.1.1"],
         "mixed.example.org": [PUBLIC, "10.0.0.5"], "v6.example.org": ["2606:2800:220::1", PUBLIC]}


def pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 50 700 Td ({text}) Tj ET".encode() if text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref


class Web:
    """Signal's attachments, and websites by host and path."""

    def __init__(self) -> None:
        self.attachments: dict[str, bytes] = {}
        self.pages: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "signal":
            data = self.attachments.get(request.url.path.rsplit("/", 1)[1])
            return httpx.Response(404) if data is None else httpx.Response(200, content=data)
        return self.pages[request.headers["host"] + request.url.path]


@pytest.fixture
def web(monkeypatch) -> Web:
    async def resolve(host: str) -> list[str]:
        if host not in HOSTS:
            raise OSError("no such host")
        return HOSTS[host]

    monkeypatch.setattr(weblink, "resolve", resolve)
    return Web()


def config(**signal) -> AccessConfig:
    return AccessConfig.model_validate({
        "calendars": [{"id": "family", "url": "https://dav.example.org/x/", "credential": "c"}],
        "signal": {"number": "+10000000000", "group_id": GROUP_ID,
                   "senders": {"+10000000001": "Alex"}, **signal}})


@pytest.fixture
def make(web, tmp_path):
    def _make(**signal) -> TestClient:
        app = create_app(config(**signal), Secrets(tmp_path), tmp_path / "data", TOKEN,
                         httpx.MockTransport(web.handler), listen_signal=False)
        client = TestClient(app, headers=HEADERS)
        client.signal = app.state.signal
        return client
    return _make


def message(text: str = "", *files: tuple[str, str, str], sender: str = "+10000000001") -> dict:
    return {"envelope": {"sourceNumber": sender, "timestamp": 1, "dataMessage": {
        "message": text, "groupInfo": {"groupId": GROUP_INTERNAL}, "attachments": [
            {"id": key, "contentType": kind, "filename": name} for key, kind, name in files]}}}


def html(body: str, **headers) -> httpx.Response:
    return httpx.Response(200, content=body.encode(), headers={
        "content-type": "text/html; charset=utf-8", **headers})


def test_text_of_a_shared_pdf(make, web, tmp_path):
    api = make()
    web.attachments |= {"a.pdf": pdf(LETTER), "scan": pdf(""), "bad": b"no pdf",
                        "photo.jpg": b"x"}
    msg = api.signal.accept(message("", ("a.pdf", "application/octet-stream", "letter.PDF"),
                                    ("scan", "application/pdf", "scan"),
                                    ("bad", "application/pdf", "bad.pdf"),
                                    ("photo.jpg", "image/jpeg", "photo.jpg")))
    assert [f.pdf for f in msg.files] == [True, True, True, False]
    url = f"/v1/messages/{msg.id}/files"
    assert api.get(f"{url}/0/text").json()["text"].strip() == LETTER
    assert api.get(f"{url}/1/text").json() == {
        "title": "", "text": "", "truncated": False, "scan": True}
    assert api.get(f"{url}/1/content").content == pdf("")
    assert "not a PDF" in api.get(f"{url}/2/text").json()["detail"]
    before = len(web.requests)
    assert api.get(f"{url}/3/text").status_code == 404  # never fetched
    assert api.get(f"{url}/0/dates").status_code == 404
    assert api.get("/v1/messages/1/files/0/text").status_code == 404
    assert len(web.requests) == before
    assert "parents" not in (tmp_path / "data" / "audit" / "audit.jsonl").read_text()


def test_pictures_are_handed_over_unopened(make, web):
    api = make()
    jpeg = b"\xff\xd8\xff\xe0 not really a photo"
    web.attachments |= {"a": jpeg, "b": b"GIF89a", "c.docx": b"PK", "d.ics": b"x"}
    msg = api.signal.accept(message("", ("a", "image/jpeg", None), ("b", "image/gif", "b.gif"),
                                    ("c.docx", "application/msword", "c.docx"),
                                    ("d.ics", "text/calendar", "d.ics")))
    assert [f.image for f in msg.files] == [True, True, False, False]
    url = f"/v1/messages/{msg.id}/files"
    assert api.get(f"{url}/0/content").content == jpeg
    assert "JPEG, PNG and WebP" in api.get(f"{url}/1/content").json()["detail"]
    before = len(web.requests)
    assert [api.get(f"{url}/{i}/content").status_code for i in (2, 3, 9)] == [404] * 3
    assert api.get(f"{url}/0/text").status_code == 404
    assert len(web.requests) == before


def test_a_linked_scan(make, web):
    api = make()
    web.pages |= {"school.example.org/a": httpx.Response(200, content=pdf("")),
                  "school.example.org/b": html("<p>A page that is long enough to read</p>")}
    msg = api.signal.accept(message("https://school.example.org/a https://school.example.org/b"))
    url = f"/v1/messages/{msg.id}/links"
    assert api.get(f"{url}/0/text").json()["scan"] is True
    assert api.get(f"{url}/0/content").content == pdf("")
    assert api.get(f"{url}/1/content").status_code == 422  # web pages only as text
    assert api.get(f"{url}/2/content").status_code == 404


def test_text_of_a_linked_page(make, web):
    api = make()
    web.pages["school.example.org/camp"] = html(
        "<title>Camp &amp; more</title><nav>Menu</nav><script>evil()</script>"
        "<h1>Camp</h1><table><tr><td>Mon</td><td>8:00</td></tr></table><p>Für alle Kinder "
        "der dritten Klasse</p>")
    msg = api.signal.accept(message("Look (https://school.example.org/camp?a=1#top), nice"))
    assert msg.links == ["https://school.example.org/camp?a=1#top"]
    found = api.get(f"/v1/messages/{msg.id}/links/0/text").json()
    assert found["title"] == "Camp & more"
    assert found["text"] == "Camp\nMon | 8:00\nFür alle Kinder der dritten Klasse"
    [request] = web.requests
    # It connects to the address that was checked, under the site's own name.
    assert request.url.host == PUBLIC and request.headers["host"] == "school.example.org"
    assert request.extensions["sni_hostname"] == "school.example.org"
    assert "cookie" not in request.headers and "authorization" not in request.headers
    assert api.get(f"/v1/messages/{msg.id}/links/1/text").status_code == 404


def test_a_link_to_a_pdf_and_pages_without_text(make, web):
    api = make()
    web.pages |= {"school.example.org/a": httpx.Response(200, content=pdf(LETTER)),
                  "school.example.org/b": html("<script>app()</script><div id=app></div>"),
                  "school.example.org/c": httpx.Response(200, content=b"GIF89a", headers={
                      "content-type": "image/gif"})}
    msg = api.signal.accept(message(" ".join(f"https://school.example.org/{p}" for p in "abc")))
    answers = [api.get(f"/v1/messages/{msg.id}/links/{i}/text").json() for i in range(3)]
    assert answers[0]["text"].strip() == LETTER
    assert "no text I can see" in answers[1]["detail"]
    assert "not a web page" in answers[2]["detail"]


def test_links_only_from_the_family_and_not_when_turned_off(make):
    text = "https://school.example.org/a https://dav.example.org/x"
    api = make()
    assert api.signal.accept(message(text, sender="+19999999999")) is None
    assert api.signal.accept(message(text)).links == ["https://school.example.org/a"]
    assert make(read_links=False).signal.accept(message(text)).links == []


@pytest.mark.parametrize("url,why", [
    ("https://router.example.org/", "your own network"),
    ("https://mixed.example.org/", "your own network"),  # one internal address is enough
    ("https://blog.example.org/", "your own network"),   # same machine as the calendar
    ("https://dav.example.org/", "your own services"),
    ("https://dav.example.org./", "your own services"),
    ("https://nowhere.example.org/", "could not find"),
    ("https://school.example.org:8443/", "not a web address"),
    ("https://user:pass@school.example.org/", "not a web address"),
    ("ftp://school.example.org/", "not a web address"),
    ("http://[bad", "not a web address"),
])
async def test_refused_addresses(web, url, why):
    reader = LinkReader(config(), httpx.MockTransport(web.handler))
    with pytest.raises(LinkRefused, match=why):
        await reader.fetch(url)
    # Nor by a redirect from a harmless page.
    web.pages["school.example.org/r"] = httpx.Response(302, headers={"location": url})
    if why != "not a web address" or "example" in url:
        with pytest.raises(LinkRefused, match=why):
            await reader.fetch("https://school.example.org/r")
    assert {r.url.host for r in web.requests} <= {PUBLIC}


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.1.2.3", "172.17.0.1", "192.168.0.1", "169.254.169.254", "100.64.0.1",
    "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "::", "fe80::1%eth0", "fd00::1",
    "::ffff:10.0.0.1", "::ffff:93.184.215.14", "64:ff9b::a00:1", "2002:a00:1::", "2001:0:1::1",
    "ff02::1"])
async def test_internal_addresses(web, monkeypatch, address):
    monkeypatch.setitem(HOSTS, "x.example.org", [address])
    with pytest.raises(LinkRefused, match="your own network"):
        await LinkReader(config(), httpx.MockTransport(web.handler)).fetch("http://x.example.org")
    assert web.requests == []


async def test_redirects_and_limits(web, monkeypatch):
    reader = LinkReader(config(), httpx.MockTransport(web.handler))
    web.pages |= {
        "school.example.org/1": httpx.Response(301, headers={"location": "/2"}),
        "school.example.org/2": html("hello", **{"set-cookie": "a=b"}),
        "school.example.org/loop": httpx.Response(302, headers={
            "location": "/loop", "set-cookie": "a=b"}),
        "school.example.org/login": httpx.Response(403),
        "school.example.org/gone": httpx.Response(404),
        "v6.example.org/": html("hi")}
    assert (await reader.fetch("https://school.example.org/1"))[0] == b"hello"
    for path, why in (("loop", "elsewhere"), ("login", "login"), ("gone", "404")):
        with pytest.raises(LinkRefused, match=why):
            await reader.fetch(f"https://school.example.org/{path}")
    assert all("cookie" not in r.headers for r in web.requests)
    await reader.fetch("http://v6.example.org/")
    assert web.requests[-1].url.host == PUBLIC  # IPv4 when there is a choice
    monkeypatch.setattr(weblink, "MAX_BYTES", 3)
    with pytest.raises(LinkRefused, match="too large"):
        await reader.fetch("https://school.example.org/2")


def test_find_links():
    text = ("See https://a.example.org/x_(y), (https://b.example.org/z). "
            "https://a.example.org/x_(y) http://[oops http://c.example.org! https://d.example.org https://e.example.org")
    assert find_links(text) == ["https://a.example.org/x_(y)", "https://b.example.org/z",
                                "http://c.example.org"]


def test_own_hosts_cover_every_service():
    c = AccessConfig.model_validate({
        "calendars": [{"id": "a", "url": "https://Dav.example.org/", "credential": "c"}],
        "contacts": [{"id": "a", "url": "https://card.example.org/", "credential": "c",
                      "visible_to": "family"}],
        "wiki": {"repo": "git@git.example.org:a/b.git"},
        "shared_wikis": [{"id": "s", "repo": "https://git2.example.org/a/b.git"}],
        "files": {"url": "https://files.example.org", "credential": "c", "library": "l"},
        "shopping": {"url": "https://shop.example.org/mcp", "credential": "c"},
        "llm": {"url": "https://llm.example.org/v1", "models": ["m"]}})
    assert own_hosts(c) == {f"{h}.example.org" for h in (
        "dav", "card", "git", "git2", "files", "shop", "llm")}


def test_page_text_details():
    latin = "<p>Schüler</p>".encode("latin-1")
    assert page_text(latin, "text/html; charset=iso-8859-1")[1] == "Schüler"
    assert page_text(b'<meta charset="latin1">' + latin, "text/html")[1] == "Schüler"
    assert page_text(latin, "text/html; charset=nonsense")[1].startswith("Sch")
    assert page_text(b"a < b\n<i>", "text/plain") == ("", "a < b\n<i>")
    assert page_text(b"<svg><svg></svg>x</svg><svg/>y<br/>z", "text/html")[1] == "y\nz"
