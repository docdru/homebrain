import base64

import pytest
from gateway.config import AccessConfig, ConfigError, Secrets, check_secrets
from gateway.connectors.wiki import WikiConnector


def access(repo: str, **wiki: object) -> AccessConfig:
    raw: dict = {"wiki": {"repo": repo, **wiki}}
    if wiki.get("behind_authelia"):
        raw["authelia"] = {"credential": "authelia"}
    return AccessConfig.model_validate(raw)


def test_token_goes_to_git_through_the_environment(secrets_dir, tmp_path):
    (secrets_dir / "forgejo").write_text("homebrain:fj-token-123\n")
    cfg = access("https://git.example.org/family/homebrain-wiki.git", credential="forgejo",
                 behind_authelia=True)
    check_secrets(cfg, Secrets(secrets_dir))
    env = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "wiki")._env()
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == env["GIT_CONFIG_KEY_1"] == "http.extraHeader"
    expected = base64.b64encode(b"homebrain:fj-token-123").decode()
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Basic {expected}"
    assert env["GIT_CONFIG_VALUE_1"].startswith("Proxy-Authorization: Basic ")


async def test_token_is_not_written_into_the_clone(secrets_dir, tmp_path, wiki_remote):
    (secrets_dir / "forgejo").write_text("homebrain:fj-token-123\n")
    cfg = access(str(wiki_remote), credential="forgejo")
    wiki = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "wiki")
    await wiki.append("Notes/Inbox", "- hello", None)
    stored = "".join(p.read_text(errors="ignore") for p in (tmp_path / "wiki" / ".git").glob("*")
                     if p.is_file())
    assert "fj-token-123" not in stored
    assert base64.b64encode(b"homebrain:fj-token-123").decode() not in stored


@pytest.mark.parametrize("wiki,match", [
    ({"repo": "http://git.example.org/x.git", "credential": "forgejo"}, "https"),
    ({"repo": "https://git.example.org/x.git"}, "credential"),
    ({"repo": "git@git.example.org:x.git", "ssh_key": "key"}, "missing"),
])
def test_wiki_access_rules(secrets_dir, wiki, match):
    (secrets_dir / "forgejo").write_text("homebrain:t\n")
    with pytest.raises(ConfigError, match=match):
        check_secrets(AccessConfig.model_validate({"wiki": wiki}), Secrets(secrets_dir))


async def test_clone_error_is_one_line_with_a_hint(secrets_dir, tmp_path, wiki_remote):
    from gateway.connectors.wiki import WikiError
    cfg = access(str(wiki_remote), branch="master")
    wiki = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "wiki")
    with pytest.raises(WikiError) as err:
        await wiki.list_pages()
    msg = str(err.value)
    assert "\n" not in msg and "Cloning into" not in msg
    assert "master" in msg and "hint" in msg


def test_git_errors_hide_credentials(secrets_dir, tmp_path):
    cfg = access("https://git.example.org/x.git", credential="forgejo")
    (secrets_dir / "forgejo").write_text("homebrain:t\n")
    wiki = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "wiki")
    text = wiki._explain("fatal: unable to access 'https://bot:secret@git.example.org/x.git/'"
                         "\nAuthorization: Basic c2VjcmV0")
    assert "secret" not in text and "c2VjcmV0" not in text


def test_a_credential_file_broken_after_start_is_a_login_error(secrets_dir, tmp_path):
    from gateway.connectors.wiki import WikiLoginError
    cfg = access("https://git.example.org/x.git", credential="forgejo")
    (secrets_dir / "forgejo").write_text("homebrain:t\n")
    wiki = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "wiki")
    (secrets_dir / "forgejo").write_text("homebrain:fj-token-123\nnotes I pasted\n")
    with pytest.raises(WikiLoginError, match="more than one line") as err:
        wiki._env()
    assert "fj-token-123" not in str(err.value) and "notes I pasted" not in str(err.value)


def test_a_refused_login_is_a_login_error_with_a_hint(secrets_dir, tmp_path, monkeypatch):
    import subprocess

    from gateway.connectors.wiki import WikiLoginError
    cfg = access("https://git.example.org/x.git", credential="forgejo")
    (secrets_dir / "forgejo").write_text("homebrain:t\n")
    wiki = WikiConnector(cfg, Secrets(secrets_dir), tmp_path / "wiki")
    stderr = ("fatal: could not read Username for 'https://git.example.org': "
              "terminal prompts disabled\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 128, "", stderr))
    with pytest.raises(WikiLoginError) as err:
        wiki._git("pull")
    assert "login was refused" in str(err.value) and "secrets/forgejo" in str(err.value)


@pytest.mark.parametrize("stderr,login", [
    ("fatal: unable to access 'https://git.example.org/x.git/': "
     "The requested URL returned error: 403", True),
    ("error: RPC failed; HTTP 401 curl 22", True),
    ("fatal: bad object 4013abc", False),
    ("fatal: repository 'https://git.example.org/x.git/' not found", False),
])
def test_login_refused_matches_only_http_status(stderr, login):
    from gateway.connectors.wiki import LOGIN_REFUSED
    assert bool(LOGIN_REFUSED.search(stderr)) is login
