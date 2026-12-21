from pathlib import Path

import pytest
from gateway.config import ConfigError, Secrets, check_secrets, is_safe_relative_path, load_config


def write(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "access.yaml"
    p.write_text(text)
    return p


def test_env_expansion_and_missing_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DAV_URL", "https://dav.example.org")
    cfg = load_config(write(tmp_path, """
calendars:
  - id: family
    url: ${DAV_URL}/cal/family/
    credential: rustical
"""))
    assert cfg.calendars[0].url == "https://dav.example.org/cal/family/"
    with pytest.raises(ConfigError, match="NOT_SET"):
        load_config(write(tmp_path, "llm:\n  url: ${NOT_SET}\n  models: [m]\n"))


def test_unknown_keys_are_refused(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, "calendars: []\nshell: {allow: true}\n"))


@pytest.mark.parametrize("prefix", ["../", "/abs/", ".git/", "a/../b/", "Notes"])
def test_unsafe_wiki_prefixes_are_refused(tmp_path, prefix):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, f"wiki:\n  repo: x\n  writable_prefixes: ['{prefix}']\n"))


def test_missing_secret_refuses_start(tmp_path, secrets_dir):
    cfg = load_config(write(tmp_path, """
calendars:
  - id: family
    url: https://dav.example.org/
    credential: does-not-exist
"""))
    with pytest.raises(ConfigError, match="missing"):
        check_secrets(cfg, Secrets(secrets_dir))


def test_behind_authelia_needs_credential(tmp_path, secrets_dir):
    cfg = load_config(write(tmp_path, """
calendars:
  - id: family
    url: https://dav.example.org/
    credential: rustical
    behind_authelia: true
"""))
    with pytest.raises(ConfigError, match="Authelia"):
        check_secrets(cfg, Secrets(secrets_dir))


def test_secret_names_cannot_escape(secrets_dir):
    with pytest.raises(ConfigError):
        Secrets(secrets_dir).get("../etc/passwd")


@pytest.mark.parametrize("path,ok", [("Notes/a.md", True), ("../x.md", False),
                                     (".git/config", False), ("/etc/passwd", False),
                                     ("a\\b.md", False), ("Notes/.hidden.md", False)])
def test_safe_paths(path, ok):
    assert is_safe_relative_path(path) is ok


def test_own_calendar_cannot_be_a_family_calendar(tmp_path, secrets_dir):
    cfg = load_config(write(tmp_path, """
calendars:
  - id: family
    url: https://dav.example.org/cal/family/
    credential: rustical
own_calendar:
  url: https://dav.example.org/cal/family
  credential: rustical
"""))
    with pytest.raises(ConfigError, match="family"):
        check_secrets(cfg, Secrets(secrets_dir))
