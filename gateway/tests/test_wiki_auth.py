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
