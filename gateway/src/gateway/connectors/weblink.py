"""Reads one web page a family member linked in Signal, as plain text.

The address comes from someone else's message, so it is treated as hostile: only http(s) on the
usual ports, never an address inside the house or on the server, never one of the family's own
services, and no credentials or cookies. The name is looked up once and the connection goes to
exactly the address that was checked, again for every redirect.
"""

import asyncio
import codecs
import ipaddress
import re
import socket
from collections.abc import Iterable
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from ..config import AccessConfig

MAX_LINKS = 3
MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT_SECONDS = 25
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; homebrain)",
    "Accept": "text/html,application/pdf,text/plain;q=0.9",
    "Accept-Language": "de,en;q=0.8",
    "Accept-Encoding": "identity",
}

URL = re.compile(r"\bhttps?://[^\s<>\"]+", re.IGNORECASE)

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class LinkRefused(Exception):
    """The message is for the family."""


def find_links(text: str, own: Iterable[str] = ()) -> list[str]:
    """The web addresses in a message, without those of the family's own services."""
    out: list[str] = []
    for url in URL.findall(text):
        url = url.rstrip(".,;:!?'”“»*_")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1].rstrip(".,;:!?")
        try:
            host = urlsplit(url).hostname
        except ValueError:
            continue
        if host and host.rstrip(".") not in own and url not in out:
            out.append(url)
    return out[:MAX_LINKS]


def own_hosts(config: AccessConfig) -> set[str]:
    """The hosts of the services this gateway holds credentials for."""
    urls = [c.url for c in config.calendars] + [c.url for c in config.contacts]
    urls += [w.repo for w in [*config.shared_wikis, *config.wiki_chats]]
    urls += [part.url for part in (config.files, config.shopping, config.signal, config.llm)
             if part]
    if config.wiki:
        urls.append(config.wiki.repo)
    hosts = set()
    for url in urls:
        if "://" not in url:  # git@host:path
            url = "ssh://" + url.replace(":", "/", 1)
        if host := urlsplit(url).hostname:
            hosts.add(host.rstrip("."))
    return hosts


async def resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def is_public(address: IPAddress) -> bool:
    """True for an ordinary internet address. IPv6 forms that wrap an IPv4 address are refused,
    because they could lead to an internal one."""
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return (address in ipaddress.ip_network("2000::/3") and address.sixtofour is None
                and address.teredo is None)
    return True


class LinkReader:
    def __init__(self, config: AccessConfig,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.own = own_hosts(config)
        self.transport = transport

    async def _own_addresses(self) -> set[str]:
        """Where the family's services are. Other services on that machine have the same address,
        and may trust requests that come from it."""
        found = await asyncio.gather(*(resolve(h) for h in sorted(self.own)),
                                     return_exceptions=True)
        return {a for addresses in found if not isinstance(addresses, BaseException)
                for a in addresses}

    async def _address(self, host: str, own: set[str]) -> str:
        """The address to connect to, or raise."""
        if host.rstrip(".") in self.own:
            raise LinkRefused("it is one of your own services, which I don't open as a web page")
        try:
            addresses = await resolve(host)
        except (OSError, UnicodeError) as exc:
            raise LinkRefused("I could not find that website") from exc
        if not addresses:
            raise LinkRefused("I could not find that website")
        for a in addresses:
            if a in own or not is_public(ipaddress.ip_address(a.split("%")[0])):
                raise LinkRefused("it leads to a computer in your own network, "
                                  "and I only open public websites")
        # IPv4 first: Docker networks often have no IPv6 route.
        return min(addresses, key=lambda a: ":" in a)

    async def fetch(self, url: str) -> tuple[bytes, str]:
        """(content, content type) of a public page, or raise LinkRefused."""
        try:
            async with asyncio.timeout(TIMEOUT_SECONDS):
                return await self._fetch(url)
        except TimeoutError as exc:
            raise LinkRefused("the website took too long to answer") from exc
        except httpx.HTTPError as exc:
            raise LinkRefused("I could not reach the website") from exc

    async def _fetch(self, url: str) -> tuple[bytes, str]:
        own = await self._own_addresses()
        # trust_env=False: a proxy would look the name up again, past the check.
        async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False,
                                     transport=self.transport) as http:
            for _ in range(MAX_REDIRECTS + 1):
                try:
                    parts = urlsplit(url)
                    host, port = parts.hostname, parts.port
                except ValueError as exc:
                    raise LinkRefused("it is not a web address I can open") from exc
                if (parts.scheme not in {"http", "https"} or not host
                        or port not in {None, 80, 443} or parts.username is not None):
                    raise LinkRefused("it is not a web address I can open")
                address = await self._address(host, own)
                target = httpx.URL(url).copy_with(host=address, fragment=None)
                name = httpx.URL(url).raw_host.decode()
                headers = HEADERS | {"Host": name + (f":{port}" if port else "")}
                # A new cookie jar each time, and the certificate is checked for the real name.
                http.cookies.clear()
                async with http.stream("GET", target, headers=headers,
                                       extensions={"sni_hostname": name}) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        url = urljoin(url, resp.headers.get("location", ""))
                        continue
                    if resp.status_code in {401, 403}:
                        raise LinkRefused("the website doesn't let me in "
                                          "(it may need a login)")
                    if resp.status_code >= 400:
                        raise LinkRefused(f"the website answered with error {resp.status_code}")
                    data = bytearray()
                    async for chunk in resp.aiter_bytes():
                        data += chunk
                        if len(data) > MAX_BYTES:
                            raise LinkRefused("the page is too large")
                    return bytes(data), resp.headers.get("content-type", "").lower()
        raise LinkRefused("the website keeps sending me elsewhere")


# --- HTML to text -------------------------------------------------------------------------

SKIPPED = {"script", "style", "noscript", "template", "svg", "nav", "iframe", "select"}
BLOCKS = {"p", "div", "br", "li", "tr", "table", "ul", "ol", "dl", "dt", "dd", "section",
          "article", "header", "footer", "main", "aside", "h1", "h2", "h3", "h4", "h5", "h6",
          "blockquote", "pre", "hr", "figure", "form", "option", "address"}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip: str | None = None
        self._depth = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip:
            self._depth += tag == self._skip
        elif tag in SKIPPED:
            self._skip, self._depth = tag, 1
        elif tag == "title" and not self.title:
            self._in_title = True
        elif tag in BLOCKS:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" | ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in SKIPPED:  # <svg/> has no end tag to wait for
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if self._skip:
            self._depth -= tag == self._skip
            if not self._depth:
                self._skip = None
        elif tag == "title":
            self._in_title = False
        elif tag in BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def _decode(data: bytes, content_type: str) -> str:
    m = re.search(r"charset=[\"']?([\w.:-]+)", content_type) or re.search(
        r"<meta[^>]+charset=[\"']?([\w.:-]+)", data[:4096].decode("ascii", "replace"),
        re.IGNORECASE)
    try:
        name = codecs.lookup(m[1]).name if m else "utf-8"
        return data.decode(name, "replace")
    except (LookupError, UnicodeError):
        return data.decode("utf-8", "replace")


def page_text(data: bytes, content_type: str) -> tuple[str, str]:
    """(title, text) of a web page or plain text file."""
    text = _decode(data, content_type)
    if "html" not in content_type and content_type.startswith("text/"):
        return "", text
    parser = _Text()
    parser.feed(text)
    parser.close()
    lines = (" ".join(ln.split()).strip("| ") for ln in "".join(parser.parts).split("\n"))
    return " ".join(parser.title.split())[:200], "\n".join(ln for ln in lines if ln)


def is_readable(content_type: str) -> bool:
    kind = content_type.split(";")[0].strip()
    return kind in {"", "application/xhtml+xml"} or kind.startswith("text/")
