"""Access rules and secrets.

`access.yaml` says what the brain may do. Anything not listed is denied. Secrets are files in
the secrets directory and are referenced by name, so the YAML never holds a credential.
"""

import os
import re
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ConfigError(Exception):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AutheliaConfig(Strict):
    # Secret file holding "user:password" of the brain's Authelia account.
    credential: str


class CalendarConfig(Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    url: str
    # Secret file holding "user:app-token" for the DAV server.
    credential: str
    hide_fields: list[Literal["description", "location"]] = []
    behind_authelia: bool = False


class OwnCalendarConfig(Strict):
    """The brain's own calendar: the only calendar it may write to.

    Create it as the brain's RustiCal user and share it with the family read-only, so their
    phones show its reminders. The gateway's writing client is bound to this one collection.
    """

    id: str = Field(default="brain", pattern=r"^[a-z0-9][a-z0-9_-]*$")
    url: str
    credential: str
    behind_authelia: bool = False
    max_new_per_day: int = Field(default=20, ge=1, le=200)

    @field_validator("url")
    @classmethod
    def _collection(cls, value: str) -> str:
        if not value.startswith("https://") and not value.startswith("http://"):
            raise ValueError("own_calendar.url must be an http(s) URL")
        return value if value.endswith("/") else value + "/"


class WikiConfig(Strict):
    # The brain's own wiki repository on the Git host behind GitQuire (e.g. Forgejo), as an
    # https:// URL. The brain's own Forgejo account (signed in through Authelia) needs write
    # access to it.
    repo: str
    branch: str = "main"
    # Secret file holding "<forgejo user>:<access token>" of the brain's account. Make the token
    # with "Specific repositories" and write:repository, so it reaches only the brain's wiki.
    credential: str | None = None
    # Alternative to credential for ssh:// or git@ URLs: an SSH key of the brain's account
    # (or a deploy key) and known_hosts lines for the host.
    ssh_key: str | None = None
    known_hosts: str | None = None
    behind_authelia: bool = False
    author_name: str = "Home Brain"
    # Use the account's Forgejo no-reply address so Forgejo links commits to the brain's user.
    author_email: str = "homebrain@noreply.example.org"
    # The brain may only write Markdown pages under these folders.
    writable_prefixes: list[str] = ["Briefs/", "Notes/", "Todos/"]

    @field_validator("writable_prefixes")
    @classmethod
    def _safe_prefixes(cls, value: list[str]) -> list[str]:
        for prefix in value:
            if not prefix.endswith("/") or not is_safe_relative_path(prefix.rstrip("/")):
                raise ValueError(f"unsafe wiki prefix: {prefix!r}")
        return value


class SharedWikiConfig(Strict):
    """A family wiki shared with the brain's Forgejo user. Read only: the gateway never pushes.

    Give the brain's user Read access on the repository in Forgejo, so it is read-only there
    too, and add the repository to the brain's token ("Specific repositories").
    """

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    repo: str
    branch: str = "main"
    credential: str | None = None
    ssh_key: str | None = None
    known_hosts: str | None = None
    behind_authelia: bool = False

    def as_wiki(self) -> WikiConfig:
        return WikiConfig(repo=self.repo, branch=self.branch, credential=self.credential,
                          ssh_key=self.ssh_key, known_hosts=self.known_hosts,
                          behind_authelia=self.behind_authelia, writable_prefixes=[])


class FilesConfig(Strict):
    url: str
    # Secret file holding "user:password" for Seafile's own login, or "token:<api token>".
    credential: str
    # The brain's own library (repo id).
    library: str
    writable_dirs: list[str] = ["/Brain/"]
    behind_authelia: bool = False

    @field_validator("writable_dirs")
    @classmethod
    def _safe_dirs(cls, value: list[str]) -> list[str]:
        for d in value:
            if not d.startswith("/") or not d.endswith("/"):
                raise ValueError(f"writable dir must start and end with '/': {d!r}")
            if d != "/" and not is_safe_relative_path(d.strip("/")):
                raise ValueError(f"unsafe writable dir: {d!r}")
        return value


class SignalConfig(Strict):
    url: str = "http://signal:8080"
    # The brain's own number, in international format.
    number: str
    # Group id as signal-cli-rest-api lists it ("group.…"). The only recipient.
    group_id: str
    # Allowed senders: number -> display name. Everyone else is dropped.
    senders: dict[str, str]
    max_per_day: int = Field(default=30, ge=1, le=500)


class LlmConfig(Strict):
    url: str = "http://host.docker.internal:11434"
    models: list[str] = Field(min_length=1)
    timeout_seconds: float = 300


class AccessConfig(Strict):
    authelia: AutheliaConfig | None = None
    calendars: list[CalendarConfig] = []
    own_calendar: OwnCalendarConfig | None = None
    wiki: WikiConfig | None = None
    shared_wikis: list[SharedWikiConfig] = []
    files: FilesConfig | None = None
    signal: SignalConfig | None = None
    llm: LlmConfig | None = None


_SAFE_SEGMENT = re.compile(r"^[^/\\\x00]+$")


def is_safe_relative_path(path: str) -> bool:
    """True for a plain relative path with no '..', no hidden segments and no backslashes."""
    if not path or path.startswith("/"):
        return False
    parts = PurePosixPath(path).parts
    return all(_SAFE_SEGMENT.match(p) and p not in {".", ".."} and not p.startswith(".")
               for p in parts) and "\\" not in path


_ENV = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand_env(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in os.environ:
            raise ConfigError(f"access.yaml uses ${{{name}}} but it is not set")
        return os.environ[name]

    return _ENV.sub(repl, text)


class Secrets:
    """Reads named secrets from files in one directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, name: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or name.startswith("."):
            raise ConfigError(f"invalid secret name: {name!r}")
        return self.directory / name

    def get(self, name: str) -> str:
        p = self.path(name)
        if not p.is_file():
            raise ConfigError(f"secret {name!r} is missing (expected {p})")
        return p.read_text(encoding="utf-8").strip()

    def user_and_password(self, name: str) -> tuple[str, str]:
        value = self.get(name)
        user, sep, password = value.partition(":")
        if not sep or not user or not password:
            raise ConfigError(f"secret {name!r} must have the form user:password")
        return user, password


def load_config(path: Path) -> AccessConfig:
    if not path.is_file():
        raise ConfigError(f"access rules not found at {path}")
    raw = yaml.safe_load(_expand_env(path.read_text(encoding="utf-8"))) or {}
    try:
        return AccessConfig.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def _check_wiki(label: str, wiki: WikiConfig, config: AccessConfig, secrets: Secrets) -> None:
    remote = wiki.repo.lower()
    if remote.startswith("http://"):
        raise ConfigError(f"{label}: repo must use https://, not http://")
    if remote.startswith("https://"):
        if not wiki.credential:
            raise ConfigError(f"{label}: an https:// repo needs a credential")
        secrets.user_and_password(wiki.credential)
    elif wiki.credential:
        raise ConfigError(f"{label}: credential is only used with an https:// repo")
    if wiki.ssh_key:
        secrets.get(wiki.ssh_key)
        if not wiki.known_hosts:
            raise ConfigError(f"{label}: ssh_key needs known_hosts")
        secrets.get(wiki.known_hosts)
    if wiki.behind_authelia and not config.authelia:
        raise ConfigError(f"{label} is behind Authelia but no authelia credential is set")


def check_secrets(config: AccessConfig, secrets: Secrets) -> None:
    """Refuse to start when a referenced secret is missing or malformed."""
    if config.authelia:
        secrets.user_and_password(config.authelia.credential)
    for cal in config.calendars:
        secrets.user_and_password(cal.credential)
        if cal.behind_authelia and not config.authelia:
            raise ConfigError(f"calendar {cal.id!r} is behind Authelia but no authelia credential")
    if config.files:
        secrets.user_and_password(config.files.credential)
        if config.files.behind_authelia and not config.authelia:
            raise ConfigError("files are behind Authelia but no authelia credential is set")
    wikis = ([("wiki", config.wiki)] if config.wiki else []) + [
        (f"shared wiki {w.id!r}", w.as_wiki()) for w in config.shared_wikis]
    for label, wiki in wikis:
        _check_wiki(label, wiki, config, secrets)
    shared_ids = [w.id for w in config.shared_wikis]
    if len(shared_ids) != len(set(shared_ids)):
        raise ConfigError("shared wiki ids must be unique")
    if config.wiki and any(w.repo == config.wiki.repo for w in config.shared_wikis):
        raise ConfigError("the brain's own wiki cannot also be a shared wiki")
    ids = [c.id for c in config.calendars]
    own = config.own_calendar
    if own:
        secrets.user_and_password(own.credential)
        if own.behind_authelia and not config.authelia:
            raise ConfigError("own_calendar is behind Authelia but no authelia credential is set")
        ids.append(own.id)
        read_urls = {c.url.rstrip("/") for c in config.calendars}
        if own.url.rstrip("/") in read_urls:
            raise ConfigError("own_calendar must not be one of the family's calendars")
    if len(ids) != len(set(ids)):
        raise ConfigError("calendar ids must be unique")
