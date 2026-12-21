"""The brain's own Seafile library.

Uses Seafile's own login (`/api2/auth-token/`) with the brain's Seafile account, because
Seafile's API and clients do not work through Authelia's login page. When Seafile sits behind
Authelia with header auth, the brain's Authelia credentials go in Proxy-Authorization.
"""

import io
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import httpx
from pypdf import PdfReader

from ..config import AccessConfig, FilesConfig, Secrets, is_safe_relative_path
from ..http import authelia_headers, client

MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
TEXT_SUFFIXES = {".txt", ".md", ".csv"}
WRITABLE_SUFFIXES = {".txt", ".md"}


class FilesError(Exception):
    pass


class FilePathRefused(Exception):
    pass


def normalize(path: str) -> str:
    """'/a/b.txt' style path inside the library, or raise."""
    p = path.strip()
    if not p.startswith("/"):
        p = "/" + p
    inner = p.strip("/")
    if inner and not is_safe_relative_path(inner):
        raise FilePathRefused(f"unsafe path: {path!r}")
    return "/" + inner + ("/" if p.endswith("/") and inner else "")


def extract_text(name: str, data: bytes) -> tuple[str, bool]:
    """Text of a document and whether extraction was possible."""
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return data.decode("utf-8", errors="replace"), True
    if suffix == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(data))
            parts: list[str] = []
            for page in reader.pages:
                parts.append(page.extract_text() or "")
                if sum(len(x) for x in parts) > MAX_TEXT_CHARS:
                    break
            return "\n".join(parts), True
        except Exception:  # noqa: BLE001 - a broken PDF is just unreadable
            return "", False
    return "", False


class SeafileConnector:
    def __init__(self, config: AccessConfig, secrets: Secrets,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        assert config.files is not None
        self.files: FilesConfig = config.files
        self.config = config
        self.secrets = secrets
        self.transport = transport
        self.base = self.files.url.rstrip("/")
        self._host = urlsplit(self.base).netloc
        self._token: str | None = None

    def _extra(self) -> dict[str, str]:
        return authelia_headers(self.config, self.secrets, self.files.behind_authelia)

    async def _login(self, http: httpx.AsyncClient) -> str:
        user, password = self.secrets.user_and_password(self.files.credential)
        if user == "token":
            return password
        resp = await http.post(f"{self.base}/api2/auth-token/",
                               data={"username": user, "password": password},
                               headers=self._extra())
        if resp.status_code != 200:
            # Seafile says why, e.g. "Unable to login with provided credentials."; never
            # includes the password.
            reason = resp.text[:200].replace("\n", " ")
            raise FilesError(f"Seafile login failed: HTTP {resp.status_code} {reason}")
        return resp.json()["token"]

    async def _api(self, method: str, path: str, **kwargs: object) -> httpx.Response:
        async with client(transport=self.transport) as http:
            for attempt in range(2):
                if self._token is None:
                    self._token = await self._login(http)
                headers = {"Authorization": f"Token {self._token}", **self._extra()}
                resp = await http.request(method, f"{self.base}{path}", headers=headers,
                                          **kwargs)  # type: ignore[arg-type]
                if resp.status_code == 401 and attempt == 0:
                    self._token = None
                    continue
                if resp.status_code >= 400:
                    raise FilesError(f"Seafile {path.split('?')[0]}: HTTP {resp.status_code}")
                return resp
        raise FilesError("Seafile: unauthorised")

    def _check_link(self, url: str) -> str:
        if urlsplit(url).netloc != self._host:
            raise FilesError("Seafile returned a link to another host; refusing")
        return url

    def _lib(self, suffix: str) -> str:
        return f"/api2/repos/{self.files.library}/{suffix}"

    async def list_dir(self, directory: str) -> list[dict[str, object]]:
        d = normalize(directory if directory.endswith("/") else directory + "/")
        resp = await self._api("GET", self._lib("dir/"), params={"p": d})
        out = []
        for item in resp.json():
            name = str(item["name"])
            out.append({"path": d.rstrip("/") + "/" + name, "name": name,
                        "is_dir": item.get("type") == "dir", "size": int(item.get("size", 0)),
                        "mtime": int(item.get("mtime", 0))})
        return out

    async def read_text(self, path: str) -> tuple[str, str, bool, bool]:
        p = normalize(path)
        link = await self._api("GET", self._lib("file/"), params={"p": p, "reuse": "1"})
        url = self._check_link(str(link.json()))
        async with client(transport=self.transport, timeout=120) as http:
            async with http.stream("GET", url, headers=self._extra()) as resp:
                if resp.status_code >= 400:
                    raise FilesError(f"Seafile download: HTTP {resp.status_code}")
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > MAX_DOWNLOAD_BYTES:
                        raise FilesError("file too large")
        text, extracted = extract_text(p, bytes(buf))
        truncated = len(text) > MAX_TEXT_CHARS
        return p, text[:MAX_TEXT_CHARS], truncated, extracted

    def writable(self, path: str) -> bool:
        p = normalize(path)
        return (PurePosixPath(p).suffix.lower() in WRITABLE_SUFFIXES
                and any(p.startswith(d) for d in self.files.writable_dirs))

    async def write_text(self, path: str, text: str) -> str:
        p = normalize(path)
        if not self.writable(p):
            raise FilePathRefused(f"the brain may not write {p!r}")
        parent = str(PurePosixPath(p).parent)
        parent = parent if parent.endswith("/") else parent + "/"
        link = await self._api("GET", self._lib("upload-link/"), params={"p": parent})
        url = self._check_link(str(link.json()))
        async with client(transport=self.transport, timeout=120) as http:
            resp = await http.post(
                url,
                headers={"Authorization": f"Token {self._token}", **self._extra()},
                data={"parent_dir": parent, "replace": "1"},
                files={"file": (PurePosixPath(p).name, text.encode("utf-8"), "text/plain")},
            )
        if resp.status_code >= 400:
            raise FilesError(f"Seafile upload: HTTP {resp.status_code}")
        return p
