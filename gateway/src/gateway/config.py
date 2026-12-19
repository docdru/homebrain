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


class WikiConfig(Strict):
    # The brain's own wiki repository. Use a deploy key that can push to this one repository.
    repo: str
    branch: str = "main"
    # Secret file with the private SSH deploy key. Not needed for file:// repos (tests).
    deploy_key: str | None = None
    # Secret file with known_hosts lines for the git host.
    known_hosts: str | None = None
    author_name: str = "Home Brain"
    author_email: str = "homebrain@example.org"
    # The brain may only write Markdown pages under these folders.
    writable_prefixes: list[str] = ["Briefs/", "Notes/", "Todos/"]

    @field_validator("writable_prefixes")
    @classmethod
    def _safe_prefixes(cls, value: list[str]) -> list[str]:
        for prefix in value:
            if not prefix.endswith("/") or not is_safe_relative_path(prefix.rstrip("/")):
                raise ValueError(f"unsafe wiki prefix: {prefix!r}")
        return value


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
    wiki: WikiConfig | None = None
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
    if config.wiki:
        if config.wiki.deploy_key:
            secrets.get(config.wiki.deploy_key)
            if not config.wiki.known_hosts:
                raise ConfigError("wiki.deploy_key needs wiki.known_hosts")
        if config.wiki.known_hosts:
            secrets.get(config.wiki.known_hosts)
    ids = [c.id for c in config.calendars]
    if len(ids) != len(set(ids)):
        raise ConfigError("calendar ids must be unique")
