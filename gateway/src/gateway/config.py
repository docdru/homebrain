"""Access rules and secrets.

`access.yaml` says what the brain may do. Anything not listed is denied. Secrets are files in
the secrets directory and are referenced by name, so the YAML never holds a credential.
"""

import base64
import os
import re
from collections.abc import Iterator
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
    # Only for a server on the same Docker network: the password then travels unencrypted.
    allow_http: bool = False
    behind_authelia: bool = False


class ContactsConfig(Strict):
    """An address book the gateway reads birthdays from. Only names and birthdays leave it."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    url: str
    # Secret file holding "user:app-token" for the DAV server.
    credential: str
    # "family": may appear in the group, the brief and its wiki page. A list of names (as in
    # signal.senders): only in those people's private chats with the brain.
    visible_to: Literal["family"] | list[str]
    # Only for a server on the same Docker network: the password then travels unencrypted.
    allow_http: bool = False
    behind_authelia: bool = False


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


class WikiChatConfig(SharedWikiConfig):
    """A Signal group about one wiki, which the brain may read and, after a yes there, change.

    Nothing from this wiki is used outside that group, and the group can't see anything else. Give
    the brain's user Write access on the repository, and add it to a token of the brain.
    """

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$", max_length=40)
    # As signal.group_id, of the other group.
    group_id: str
    # Names from signal.senders. Only they are listened to there, and each can say yes to a change.
    # Everyone who is in the group can read the answers.
    people: list[str] = Field(min_length=1)
    author_name: str = "Home Brain"
    author_email: str = "homebrain@noreply.example.org"

    @field_validator("group_id")
    @classmethod
    def _group_id(cls, value: str) -> str:
        return normalize_group_id(value)

    def as_wiki(self) -> WikiConfig:
        return super().as_wiki().model_copy(update={
            "author_name": self.author_name, "author_email": self.author_email})


class FilesConfig(Strict):
    url: str
    # Secret file holding "user:password" for Seafile's own login, or "token:<api token>".
    credential: str
    # The brain's own library (repo id).
    library: str
    writable_dirs: list[str] = ["/Brain/"]
    # Only for a server on the same Docker network: the password then travels unencrypted.
    allow_http: bool = False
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


_B64 = re.compile(r"[A-Za-z0-9+/]+=*")


def _b64decode_lenient(text: str) -> bytes:
    """Standard base64 with or without its '=' padding."""
    body = text.rstrip("=")
    return base64.b64decode(body + "=" * (-len(body) % 4), validate=True)


def normalize_group_id(value: str) -> str:
    """Returns the group id as signal-cli-rest-api uses it: 'group.' + base64 of the internal
    id, which is itself base64. Accepts that 'id' (with or without padding) or the group's
    'internal_id' from GET /v1/groups/<number>, with or without the 'group.' prefix."""
    v = value.strip()
    body = v.removeprefix("group.")
    hint = ("signal.group_id must be the 'id' (group.…) or 'internal_id' from "
            "GET /v1/groups/<number>, with no placeholder '…'")
    if not body or not _B64.fullmatch(body):
        raise ValueError(hint)
    try:
        inner = _b64decode_lenient(body).decode("ascii")
        if _B64.fullmatch(inner) and len(_b64decode_lenient(inner)) >= 16:
            internal = inner
        else:
            raise ValueError
    except ValueError:
        # Not an 'id': maybe the internal_id (32 random bytes, base64) itself.
        try:
            if len(_b64decode_lenient(body)) < 16:
                raise ValueError
        except ValueError as exc:
            raise ValueError(hint) from exc
        internal = body
    internal = base64.b64encode(_b64decode_lenient(internal)).decode("ascii")  # re-pad
    return "group." + base64.b64encode(internal.encode("ascii")).decode("ascii")


class SignalConfig(Strict):
    url: str = "http://signal:8080"
    # The brain's own number, in international format.
    number: str
    # Group id as signal-cli-rest-api lists it ("group.…"). The only recipient.
    group_id: str
    # Allowed senders -> display name. Everyone else is dropped. Use the account's ACI (the
    # UUID that GET /v1/groups lists as a member) and/or the phone number: with Signal's
    # phone number privacy, incoming messages often carry only the UUID.
    senders: dict[str, str]

    @field_validator("senders")
    @classmethod
    def _sender_ids(cls, value: dict[str, str]) -> dict[str, str]:
        out = {}
        for key, name in value.items():
            k = key.strip()
            if re.fullmatch(r"\+[1-9]\d{6,15}", k):
                out[k] = name
            elif re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                              r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", k):
                out[k.lower()] = name
            else:
                raise ValueError(f"sender must be a +phone number or a UUID: {key!r}")
        return out

    @field_validator("group_id")
    @classmethod
    def _group_id(cls, value: str) -> str:
        return normalize_group_id(value)

    max_per_day: int = Field(default=30, ge=1, le=500)
    # Accept 1:1 messages from the senders above and let the brain answer them privately.
    direct_messages: bool = True
    # Open web pages these senders link to, when they ask the brain to read one. Only public
    # websites; never an address in your own network.
    read_links: bool = True


class ShoppingConfig(Strict):
    """The family's shopping app (ShopApp), read through its MCP server."""

    # https://<the app>/api/mcp
    url: str
    # Secret file holding the app's MCP_TOKEN, and nothing else.
    credential: str


class LlmConfig(Strict):
    """Any server with an OpenAI-compatible API: Ollama at home, or a hosted provider."""

    # The base URL, with or without the /v1 at its end.
    url: str = "http://host.docker.internal:11434"
    models: list[str] = Field(min_length=1)
    # Secret file holding a provider's API key, sent as a bearer token. Leave it out for Ollama.
    credential: str | None = None
    # Thinking models on a laptop can take minutes for one answer.
    timeout_seconds: float = 900
    # Limits on what a mistake can cost. A call over the first is refused until midnight; one that
    # asks for a longer answer than the second gets that much.
    max_calls_per_day: int = Field(default=3000, ge=1)
    max_tokens: int = Field(default=32768, ge=1)

    @property
    def chat_url(self) -> str:
        return self.url.rstrip("/").removesuffix("/v1") + "/v1/chat/completions"


class AccessConfig(Strict):
    authelia: AutheliaConfig | None = None
    calendars: list[CalendarConfig] = []
    contacts: list[ContactsConfig] = []
    wiki: WikiConfig | None = None
    shared_wikis: list[SharedWikiConfig] = []
    wiki_chats: list[WikiChatConfig] = []
    files: FilesConfig | None = None
    signal: SignalConfig | None = None
    shopping: ShoppingConfig | None = None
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


def _expand_values(node: object) -> object:
    """Replaces ${NAME} in string values only, after parsing, so comments are left alone
    and a value from the environment can never change the YAML structure."""
    if isinstance(node, str):
        return _expand_env(node)
    if isinstance(node, dict):
        return {k: _expand_values(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_expand_values(v) for v in node]
    return node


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

    def api_key(self, name: str) -> str:
        """One key alone in a secret file. The error never says what the file contains."""
        value = self.get(name)
        if not value:
            raise ConfigError(f"secret {name!r} is empty")
        if not re.fullmatch(r"[\x21-\x7e]+", value):
            raise ConfigError(f"secret {name!r} must be only the API key or token, on one line "
                              "without spaces or special characters (was other text pasted "
                              "into it?)")
        return value

    def user_and_password(self, name: str, token: bool = False) -> tuple[str, str]:
        """'user:password' from a secret file. With token=True (an access token, as for git),
        neither part may contain spaces, which catches text pasted into the file by accident.
        The error says what is wrong, never what the file contains."""
        value = self.get(name)
        user, sep, password = value.partition(":")
        if "\n" in value or "\r" in value:
            problem = "it has more than one line (was other text pasted into it?)"
        # Control characters other than \n (0x0a) and \r (0x0d), which the check above covers.
        elif re.search(r"[\x00-\x09\x0b-\x1f\x7f]", value):
            problem = "it contains control characters"
        elif not sep:
            problem = "it has no ':'"
        elif not user:
            problem = "the part before ':' (user) is empty"
        elif not password:
            problem = "the part after ':' (password or token) is empty"
        elif token and re.search(r"\s", value):
            problem = ("it contains spaces, which a user name and token never have "
                       "(was other text pasted into it?)")
        else:
            return user, password
        form = "user:token" if token else "user:password"
        raise ConfigError(f"secret {name!r} must be one line of the form {form}, but {problem}")


def load_config(path: Path) -> AccessConfig:
    if not path.is_file():
        raise ConfigError(f"access rules not found at {path}")
    raw = _expand_values(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    try:
        return AccessConfig.model_validate(raw)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def warnings(config: AccessConfig) -> list[str]:
    """What works but is better changed. Goes to the log, so without names and numbers."""
    numbers = sum(key.startswith("+") for key in config.signal.senders) if config.signal else 0
    return [f"signal.senders: {numbers} of the entries are phone numbers. A number can get a new "
            "owner, a Signal account id (UUID) can't. Please list only UUIDs "
            "(docs/setup-signal.md)"] if numbers else []


def private_values(config: AccessConfig) -> list[str]:
    """What must not show up in a log: every address, and the Signal number, group and senders."""
    def addresses(value: object) -> Iterator[str]:
        if isinstance(value, dict):
            for v in value.values():
                yield from addresses(v)
        elif isinstance(value, list):
            for v in value:
                yield from addresses(v)
        elif isinstance(value, str) and re.match(r"[a-z+]+://|[\w.+-]+@[\w.-]+:", value):
            yield value

    found = list(addresses(config.model_dump()))
    if config.signal:
        found += [config.signal.number, config.signal.group_id, *config.signal.senders]
    return found + [c.group_id for c in config.wiki_chats]


def _check_encrypted(label: str, server: CalendarConfig | ContactsConfig | FilesConfig) -> None:
    url = server.url.lower()
    if url.startswith("https://") or (server.allow_http and url.startswith("http://")):
        return
    raise ConfigError(f"{label}: url must use https://, or the password is sent unencrypted "
                      "(allow_http: true permits http:// for a server on the same Docker network)")


def _check_wiki(label: str, wiki: WikiConfig, config: AccessConfig, secrets: Secrets) -> None:
    remote = wiki.repo.lower()
    if remote.startswith("http://"):
        raise ConfigError(f"{label}: repo must use https://, not http://")
    if remote.startswith("https://"):
        if not wiki.credential:
            raise ConfigError(f"{label}: an https:// repo needs a credential")
        secrets.user_and_password(wiki.credential, token=True)
    elif wiki.credential:
        raise ConfigError(f"{label}: credential is only used with an https:// repo")
    if wiki.ssh_key:
        secrets.get(wiki.ssh_key)
        if not wiki.known_hosts:
            raise ConfigError(f"{label}: ssh_key needs known_hosts")
        secrets.get(wiki.known_hosts)
    if wiki.behind_authelia and not config.authelia:
        raise ConfigError(f"{label} is behind Authelia but no authelia credential is set")


def _plain_repo(repo: str) -> str:
    return repo.casefold().rstrip("/").removesuffix(".git")


def _check_wiki_chats(config: AccessConfig) -> None:
    chats = config.wiki_chats
    if not chats:
        return
    if not config.signal:
        raise ConfigError("wiki_chats need signal")
    groups = [config.signal.group_id, *(c.group_id for c in chats)]
    if len(groups) != len(set(groups)):
        raise ConfigError("each wiki chat needs a Signal group of its own, not the family group")
    repos = [_plain_repo(c.repo) for c in chats]
    for what, values in (("ids", [c.id for c in chats]), ("repos", repos)):
        if len(values) != len(set(values)):
            raise ConfigError(f"wiki chat {what} must be unique")
    others = {_plain_repo(w.repo) for w in [*config.shared_wikis, config.wiki] if w}
    for chat in chats:
        if _plain_repo(chat.repo) in others:
            raise ConfigError(f"wiki chat {chat.id!r}: its wiki is also under wiki or "
                              "shared_wikis, so the family group would see it; list it only once")
        if not set(chat.people) <= set(config.signal.senders.values()):
            raise ConfigError(f"wiki chat {chat.id!r}: people has a name that is not in "
                              "signal.senders")


def _check_contacts(config: AccessConfig, secrets: Secrets) -> None:
    ids = [b.id for b in config.contacts]
    if len(ids) != len(set(ids)):
        raise ConfigError("contacts ids must be unique")
    for book in config.contacts:
        label = f"contacts {book.id!r}"
        _check_encrypted(label, book)
        secrets.user_and_password(book.credential)
        if book.behind_authelia and not config.authelia:
            raise ConfigError(f"{label} is behind Authelia but no authelia credential is set")
        if book.visible_to == "family":
            continue
        if not book.visible_to:
            raise ConfigError(f"{label}: visible_to is empty; use family or a list of names")
        if not config.signal or not config.signal.direct_messages:
            raise ConfigError(f"{label}: visible_to with names needs signal.direct_messages, "
                              "because these birthdays are only told privately")
        if not set(book.visible_to) <= set(config.signal.senders.values()):
            raise ConfigError(f"{label}: visible_to has a name that is not in signal.senders")


def _check_llm(llm: LlmConfig, secrets: Secrets) -> None:
    if llm.credential:
        # Prompts hold family data and the key costs money, so neither may cross a network in
        # the clear.
        if not llm.url.lower().startswith("https://"):
            raise ConfigError("llm: a url with a credential must use https://")
        secrets.api_key(llm.credential)


def _check_shopping(shopping: ShoppingConfig, secrets: Secrets) -> None:
    # The token could change the list, so it may not cross a network in the clear.
    if not shopping.url.lower().startswith("https://"):
        raise ConfigError("shopping: url must use https://")
    secrets.api_key(shopping.credential)


def check_secrets(config: AccessConfig, secrets: Secrets) -> None:
    """Refuse to start when a referenced secret is missing or malformed."""
    if config.llm:
        _check_llm(config.llm, secrets)
    if config.shopping:
        _check_shopping(config.shopping, secrets)
    if config.authelia:
        secrets.user_and_password(config.authelia.credential)
    for cal in config.calendars:
        _check_encrypted(f"calendar {cal.id!r}", cal)
        secrets.user_and_password(cal.credential)
        if cal.behind_authelia and not config.authelia:
            raise ConfigError(f"calendar {cal.id!r} is behind Authelia but no authelia credential")
    _check_contacts(config, secrets)
    if config.files:
        _check_encrypted("files", config.files)
        secrets.user_and_password(config.files.credential)
        if config.files.behind_authelia and not config.authelia:
            raise ConfigError("files are behind Authelia but no authelia credential is set")
    wikis = ([("wiki", config.wiki)] if config.wiki else []) + [
        (f"shared wiki {w.id!r}", w.as_wiki()) for w in config.shared_wikis] + [
        (f"wiki chat {w.id!r}", w.as_wiki()) for w in config.wiki_chats]
    for label, wiki in wikis:
        _check_wiki(label, wiki, config, secrets)
    shared_ids = [w.id for w in config.shared_wikis]
    if len(shared_ids) != len(set(shared_ids)):
        raise ConfigError("shared wiki ids must be unique")
    if config.wiki and any(w.repo == config.wiki.repo for w in config.shared_wikis):
        raise ConfigError("the brain's own wiki cannot also be a shared wiki")
    _check_wiki_chats(config)
    ids = [c.id for c in config.calendars]
    if len(ids) != len(set(ids)):
        raise ConfigError("calendar ids must be unique")
