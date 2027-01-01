"""The brain's own GitQuire wiki, and the others it may use, through git.

GitQuire keeps each wiki in a git repository on its Git host (Forgejo) and pulls about every
30 seconds, so pages pushed here appear in the wiki shortly after. The gateway clones only the
brain's wiki and pushes as the brain's own Forgejo user, with an access token limited to that
repository. The token is handed to git through the environment for each call, so it is never
written into the clone's config or shown in a process list.
"""

import asyncio
import hashlib
import math
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from ..config import AccessConfig, ConfigError, Secrets, WikiConfig, is_safe_relative_path
from ..http import authelia_headers, basic

PULL_INTERVAL_SECONDS = 20
MAX_PAGE_BYTES = 512 * 1024
OPEN_TASK = re.compile(r"^\s*[-*]\s+\[ \]\s+\S")
# A GitQuire comment thread ("[^c-7f3a]: text") or a one-line HTML comment ("<!-- text -->").
PAGE_COMMENT = re.compile(r"^\s*(\[\^c-[\w-]+\]:\s*\S|<!--.*\S.*-->\s*$)")


class WikiError(Exception):
    pass


class WikiLoginError(WikiError):
    """The Git host refused the login, or the credential file is unusable."""


# What git prints when the host refuses the token. With the token in http.extraHeader, a 401
# makes git ask for a user name, which it can't without a terminal.
LOGIN_REFUSED = re.compile(r"could not read username|authentication failed|"
                           r"(?:returned error|http(?: status)?):?\s*40[13]\b", re.IGNORECASE)


class PathRefused(Exception):
    pass


class PageChanged(Exception):
    """The page is not what the brain read any more, so its change was not written."""


def _around(row: str, words: set[str], size: int = 300) -> str:
    """The part of a long line where the first of the words is."""
    row = row.strip()
    at = min((i for w in words if (i := row.casefold().find(w)) >= 0), default=0)
    start = max(0, at - size // 3) if len(row) > size else 0
    return ("…" if start else "") + row[start:start + size] + ("…" if start + size < len(row)
                                                               else "")


class WikiConnector:
    def __init__(self, access: AccessConfig, secrets: Secrets, workdir: Path,
                 config: WikiConfig | None = None, read_only: bool = False,
                 every_page: bool = False) -> None:
        """`every_page`: the brain may write all pages, not only those under writable_prefixes."""
        wiki = config or access.wiki
        assert wiki is not None
        self.access = access
        self.config: WikiConfig = wiki
        self.read_only = read_only
        self.every_page = every_page
        self.secrets = secrets
        self.dir = workdir
        self._lock = asyncio.Lock()
        self._last_pull = 0.0
        self._ssh_dir: Path | None = None

    # --- git plumbing -------------------------------------------------------------------

    def _env(self) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.dir.parent),
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": self.config.author_name,
            "GIT_AUTHOR_EMAIL": self.config.author_email,
            "GIT_COMMITTER_NAME": self.config.author_name,
            "GIT_COMMITTER_EMAIL": self.config.author_email,
        }
        headers: list[str] = []
        if self.config.credential:
            try:
                user, token = self.secrets.user_and_password(self.config.credential, token=True)
            except ConfigError as exc:  # the file is reread each call, so a bad edit shows here
                raise WikiLoginError(str(exc)) from exc
            headers.append(f"Authorization: {basic(user, token)}")
        for name, value in authelia_headers(self.access, self.secrets,
                                            self.config.behind_authelia).items():
            headers.append(f"{name}: {value}")
        if headers:
            env["GIT_CONFIG_COUNT"] = str(len(headers))
            for i, header in enumerate(headers):
                env[f"GIT_CONFIG_KEY_{i}"] = "http.extraHeader"
                env[f"GIT_CONFIG_VALUE_{i}"] = header
        if self.config.ssh_key:
            if self._ssh_dir is None:
                self._ssh_dir = Path(tempfile.mkdtemp(prefix="wiki-ssh-"))
                key = self._ssh_dir / "key"
                key.write_text(self.secrets.get(self.config.ssh_key) + "\n")
                key.chmod(0o600)
                hosts = self._ssh_dir / "known_hosts"
                hosts.write_text(self.secrets.get(self.config.known_hosts or "") + "\n")
            env["GIT_SSH_COMMAND"] = (
                f"ssh -i {self._ssh_dir / 'key'} -o IdentitiesOnly=yes "
                f"-o UserKnownHostsFile={self._ssh_dir / 'known_hosts'} "
                "-o StrictHostKeyChecking=yes -o BatchMode=yes"
            )
        return env

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        result = subprocess.run(["git", *args], cwd=cwd or self.dir, env=self._env(),
                                capture_output=True, text=True, timeout=120, check=False)
        if result.returncode != 0:
            error = WikiLoginError if LOGIN_REFUSED.search(result.stderr) else WikiError
            raise error(f"git {args[0]} failed: {self._explain(result.stderr)}")
        return result.stdout

    def _explain(self, stderr: str) -> str:
        """git's error on one log line, without credentials, with a hint for common causes."""
        lines = [ln.strip() for ln in stderr.splitlines()
                 if ln.strip() and not ln.startswith("Cloning into")]
        text = " | ".join(lines)[-800:]
        text = re.sub(r"(https?://)[^/@\s]+@", r"\1***@", text)
        text = re.sub(r"(?i)(authorization:\s*\w+\s+)\S+", r"\1***", text)
        low = text.lower()
        if "remote branch" in low and "not found" in low:
            text += f" (hint: the repository has no branch '{self.config.branch}'; set branch:)"
        elif LOGIN_REFUSED.search(low):
            secret = f"secrets/{self.config.credential}" if self.config.credential else "the key"
            text += (f" (hint: the login was refused; check that {secret} is exactly "
                     "user:token on one line, that the token is valid and covers this "
                     "repository, and Authelia in front of git)")
        elif "not found" in low or " 404" in low:
            text += " (hint: check the clone URL, and that the token covers this repository)"
        return text or "no output"

    def _ensure_clone(self) -> None:
        if (self.dir / ".git").is_dir():
            return
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        self._git("clone", "--branch", self.config.branch, "--single-branch", self.config.repo,
                  str(self.dir), cwd=self.dir.parent)
        self._last_pull = time.monotonic()

    def _pull(self, force: bool = False) -> None:
        self._ensure_clone()
        if not force and time.monotonic() - self._last_pull < PULL_INTERVAL_SECONDS:
            return
        self._git("pull", "--rebase", "--quiet", "origin", self.config.branch)
        self._last_pull = time.monotonic()

    def _replace(self, rel: str, full: Path, content: str | None, message: str,
                 replaces: str) -> None:
        """Write a page, or delete it if `content` is None, only if it still is what the brain
        read. An edit that arrives while this is pushed counts too, so nothing is merged into
        it."""
        for attempt in range(3):
            self._pull(True)
            self._no_links(rel)
            current = full.read_text(encoding="utf-8") if full.is_file() else None
            if hashlib.sha256((current or "").encode()).hexdigest() != replaces or (
                    current is None and content is None):
                raise PageChanged(rel)
            if current == content:
                return
            before = self._git("rev-parse", "HEAD").strip()
            if content is None:
                full.unlink()
            else:
                full.parent.mkdir(parents=True, exist_ok=True)
                full.write_text(content, encoding="utf-8")
            try:
                self._commit_and_push(rel, message, retry=False)
                return
            except WikiError:
                self._git("reset", "--quiet", "--hard", before)
                if attempt == 2:
                    raise

    def _commit_and_push(self, rel: str, message: str, retry: bool = True) -> None:
        if self.read_only:
            raise PathRefused("this wiki is read only")
        self._git("add", "--", rel)
        if not self._git("status", "--porcelain", "--", rel).strip():
            return
        self._git("commit", "--quiet", "-m", message, "--", rel)
        for attempt in range(3):
            try:
                self._git("push", "--quiet", "origin", f"HEAD:{self.config.branch}")
                return
            except WikiError:
                if attempt == 2 or not retry:
                    raise
                self._git("pull", "--rebase", "--quiet", "origin", self.config.branch)

    # --- path rules ---------------------------------------------------------------------

    def _page(self, path: str) -> tuple[str, Path]:
        rel = path.strip()
        if not rel.endswith(".md"):
            if PurePosixPath(rel).suffix:
                raise PathRefused(f"only Markdown pages: {path!r}")
            rel += ".md"
        if not is_safe_relative_path(rel):
            raise PathRefused(f"unsafe wiki path: {path!r}")
        return rel, self.dir / rel

    def _no_links(self, rel: str) -> None:
        """Call this after pulling and before opening a page: neither the page nor a folder on the
        way to it may be a link, which could lead anywhere."""
        path = self.dir
        for part in PurePosixPath(rel).parts:
            path = path / part
            if path.is_symlink():
                raise PathRefused("not a page of its own")

    def _files(self, prefix: str = "") -> list[str]:
        """The Markdown pages in the clone, brought up to date."""
        self._pull()
        found = []
        out = self._git("ls-files", "-z", "--", f"{prefix}*.md" if prefix else "*.md")
        for rel in sorted(p for p in out.split("\0") if p and is_safe_relative_path(p)):
            try:
                self._no_links(rel)
            except PathRefused:
                continue
            if (self.dir / rel).is_file():
                found.append(rel)
        return found

    def _texts(self, exclude: str | None = None) -> Iterator[tuple[str, str]]:
        """Every page with its text. Hold the lock until the last one, so that no pull changes
        what was checked."""
        for rel in self._files():
            if not (exclude and rel.startswith(exclude)):
                yield rel, (self.dir / rel).read_text(encoding="utf-8", errors="replace")

    def writable(self, rel: str) -> bool:
        if self.read_only:
            return False
        return self.every_page or any(rel.startswith(p) for p in self.config.writable_prefixes)

    # --- API ----------------------------------------------------------------------------

    async def read(self, path: str) -> tuple[str, str] | None:
        rel, full = self._page(path)
        async with self._lock:
            await asyncio.to_thread(self._pull)
            self._no_links(rel)
            if not full.is_file():
                return None
            return rel, full.read_text(encoding="utf-8", errors="replace")[:MAX_PAGE_BYTES]

    async def list_pages(self, prefix: str = "") -> list[str]:
        if prefix and not is_safe_relative_path(prefix.rstrip("/")):
            raise PathRefused(f"unsafe prefix: {prefix!r}")
        async with self._lock:
            return await asyncio.to_thread(self._files, prefix)

    async def search(self, query: str, limit: int = 30,
                     exclude: str | None = None) -> list[tuple[str, str]]:
        needle = query.strip().lower()
        if not needle:
            return []
        async with self._lock:
            return await asyncio.to_thread(self._search, needle, limit, exclude)

    def _search(self, needle: str, limit: int, exclude: str | None) -> list[tuple[str, str]]:
        hits: list[tuple[str, str]] = []
        for rel, text in self._texts(exclude):
            for line in text.splitlines():
                if needle in line.lower():
                    hits.append((rel, line.strip()[:300]))
                    if len(hits) >= limit:
                        return hits
        return hits

    async def find(self, query: str, pages: int = 15, lines: int = 4
                   ) -> list[tuple[str, int, str]]:
        """The pages that fit these words best, each with its best lines: (page, line number,
        line). Rare words count more, and words in the page's name double. A page found only by
        its name has one empty line 0."""
        words = set(re.findall(r"\w+", query.casefold()))
        words = {w for w in words if len(w) > 2} or words
        if not words:
            return []
        async with self._lock:
            return await asyncio.to_thread(self._find, words, pages, lines)

    def _find(self, words: set[str], pages: int, lines: int) -> list[tuple[str, int, str]]:
        found: list[tuple[str, set[str], list[tuple[int, str, set[str]]]]] = []
        total = 0
        for rel, text in self._texts():
            total += 1
            name = rel.casefold()
            rows = [(n, row, has) for n, row in enumerate(text.splitlines(), 1)
                    if (has := {w for w in words if w in row.casefold()})]
            if rows or any(w in name for w in words):
                found.append((rel, {w for w in words if w in name}, rows))
        on = {w: sum(w in name or any(w in has for _, _, has in rows) for _, name, rows in found)
              for w in words}
        worth = {w: math.log(1 + total / n) for w, n in on.items() if n}

        def score(has: set[str]) -> float:
            return sum(worth[w] for w in has)

        found.sort(key=lambda f: -score(f[1]) - score(f[1].union(*(has for _, _, has in f[2]))))
        out: list[tuple[str, int, str]] = []
        for rel, _, rows in found[:pages]:
            best = sorted(sorted(rows, key=lambda r: -score(r[2]))[:lines])
            out += [(rel, n, _around(row, has)) for n, row, has in best] or [(rel, 0, "")]
        return out

    async def open_tasks(self, limit: int = 1000) -> list[tuple[str, str]]:
        """Every open '- [ ]' line on every page, outside code blocks, and the comment lines
        of pages that have open items (they can say when a checklist matters)."""
        async with self._lock:
            return await asyncio.to_thread(self._open_tasks, limit)

    def _open_tasks(self, limit: int) -> list[tuple[str, str]]:
        hits: list[tuple[str, str]] = []
        for rel, text in self._texts():
            in_fence = False
            tasks: list[str] = []
            comments: list[str] = []
            for line in text.splitlines():
                if line.lstrip().startswith("```"):
                    in_fence = not in_fence
                    continue
                if in_fence:
                    continue
                if OPEN_TASK.match(line):
                    tasks.append(line.strip()[:300])
                elif PAGE_COMMENT.match(line):
                    comments.append(line.strip()[:300])
            if tasks:
                hits.extend((rel, line) for line in comments[:5] + tasks)
                if len(hits) >= limit:
                    return hits[:limit]
        return hits

    async def write(self, path: str, content: str, message: str | None,
                    replaces: str | None = None) -> str:
        """`replaces`: the SHA-256 of the page this is a change to, or of "" for a new page."""
        rel, full = self._page(path)
        if not self.writable(rel):
            raise PathRefused(f"the brain may not write {rel!r}")
        if len(content.encode()) > MAX_PAGE_BYTES:
            raise PathRefused("page too large")
        if not content.endswith("\n"):
            content += "\n"
        async with self._lock:
            if replaces:
                await asyncio.to_thread(self._replace, rel, full, content,
                                        message or f"Update {rel}", replaces)
                return rel
            await asyncio.to_thread(self._pull, True)
            self._no_links(rel)
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(content, encoding="utf-8")
            await asyncio.to_thread(self._commit_and_push, rel, message or f"Update {rel}")
        return rel

    async def delete(self, path: str, message: str | None, replaces: str) -> str:
        """Its history stays in git. `replaces`: the SHA-256 of the page as it was read."""
        rel, full = self._page(path)
        if not self.writable(rel):
            raise PathRefused(f"the brain may not delete {rel!r}")
        async with self._lock:
            await asyncio.to_thread(self._replace, rel, full, None, message or f"Delete {rel}",
                                    replaces)
        return rel

    async def append(self, path: str, text: str, message: str | None) -> str:
        rel, full = self._page(path)
        if not self.writable(rel):
            raise PathRefused(f"the brain may not write {rel!r}")
        async with self._lock:
            await asyncio.to_thread(self._pull, True)
            self._no_links(rel)
            existing = full.read_text(encoding="utf-8") if full.is_file() else ""
            if existing and not existing.endswith("\n"):
                existing += "\n"
            new = existing + text.rstrip("\n") + "\n"
            if len(new.encode()) > MAX_PAGE_BYTES:
                raise PathRefused("page too large")
            full.parent.mkdir(parents=True, exist_ok=True)
            full.write_text(new, encoding="utf-8")
            await asyncio.to_thread(self._commit_and_push, rel, message or f"Add to {rel}")
        return rel
