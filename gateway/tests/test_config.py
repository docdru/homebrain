from pathlib import Path

import pytest
from gateway.config import (
    AccessConfig,
    ConfigError,
    LlmConfig,
    Secrets,
    check_secrets,
    is_safe_relative_path,
    load_config,
    warnings,
)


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


def test_env_in_comments_is_ignored(tmp_path, monkeypatch):
    monkeypatch.delenv("NAME", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://host.docker.internal:11434")
    cfg = load_config(write(tmp_path, """
# ${NAME} is replaced from the gateway's environment.
llm:
  url: ${OLLAMA_URL}  # not ${NAME} either
  models: [m]
"""))
    assert cfg.llm.url == "http://host.docker.internal:11434"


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



@pytest.mark.parametrize("content", [
    "hausgeist:abc_def", "hausgeist$family:abc_def", "hausgeist:a$b:c_d\n",
])
def test_secret_user_and_password_accepts_special_chars(tmp_path, content):
    (tmp_path / "rustical").write_text(content)
    user, password = Secrets(tmp_path).user_and_password("rustical")
    assert user.startswith("hausgeist") and password


@pytest.mark.parametrize("content,problem", [
    ("only_a_token", "no ':'"), (":token", "user"), ("hausgeist:", "empty"),
    ("hausgeist:a\nb", "more than one line"),
])
def test_secret_errors_say_what_is_wrong(tmp_path, content, problem):
    (tmp_path / "rustical").write_text(content)
    with pytest.raises(ConfigError, match=problem):
        Secrets(tmp_path).user_and_password("rustical")


@pytest.mark.parametrize("content,problem", [
    ("hausgeist:s3cr3t\nsome pasted text", "more than one line"),
    ("hausgeist:s3cr3t some pasted text", "spaces"),
    ("hausgeist:s3cr3t\tx", "control characters"),
])
def test_token_secret_with_pasted_text_is_refused_without_showing_it(tmp_path, content,
                                                                      problem):
    (tmp_path / "forgejo").write_text(content)
    with pytest.raises(ConfigError, match=problem) as err:
        Secrets(tmp_path).user_and_password("forgejo", token=True)
    assert "s3cr3t" not in str(err.value) and "pasted" not in str(err.value).split("(")[0]


def test_passwords_may_still_have_spaces(tmp_path):
    (tmp_path / "seafile").write_text("bot:correct horse battery\n")
    assert Secrets(tmp_path).user_and_password("seafile") == ("bot", "correct horse battery")


@pytest.mark.parametrize("group_id", ["group.…", "group.", "abc", "group.ab!c"])
def test_bad_signal_group_id_is_a_config_error(tmp_path, group_id):
    with pytest.raises(ConfigError, match="group_id"):
        load_config(write(tmp_path, f"""
signal:
  number: "+491700000000"
  group_id: "{group_id}"
  senders: {{}}
"""))


def test_group_id_forms_are_normalized():
    import base64
    import os

    from gateway.config import normalize_group_id
    internal = base64.b64encode(os.urandom(32)).decode()
    canonical = "group." + base64.b64encode(internal.encode()).decode()
    assert canonical.endswith("=")
    for form in (canonical, canonical.rstrip("="), internal, "group." + internal,
                 internal.rstrip("="), f"  {canonical}\n"):
        assert normalize_group_id(form) == canonical


@pytest.mark.parametrize("url", [
    "https://llm.example.org/x/v1", "https://llm.example.org/x/v1/", "https://llm.example.org/x",
])
def test_llm_url_works_with_and_without_v1(url):
    assert LlmConfig(url=url, models=["m"]).chat_url == (
        "https://llm.example.org/x/v1/chat/completions")


@pytest.mark.parametrize("url,content,problem", [
    ("https://llm.example.org/v1", None, "missing"),
    ("https://llm.example.org/v1", "\n", "empty"),
    ("https://llm.example.org/v1", "Bearer s3cr3t", "only the API key"),
    ("https://llm.example.org/v1", "s3cr3t\npasted", "only the API key"),
    ("http://llm.example.org/v1", "s3cr3t", "https://"),
])
def test_bad_llm_key_is_refused_without_showing_it(tmp_path, url, content, problem):
    if content is not None:
        (tmp_path / "llm").write_text(content)
    config = AccessConfig(llm=LlmConfig(url=url, models=["m"], credential="llm"))
    with pytest.raises(ConfigError, match=problem) as err:
        check_secrets(config, Secrets(tmp_path))
    assert "s3cr3t" not in str(err.value)


def test_llm_key_is_optional(tmp_path):
    check_secrets(AccessConfig(llm=LlmConfig(models=["m"])), Secrets(tmp_path))
    (tmp_path / "llm").write_text("s3cr3t\n")
    check_secrets(AccessConfig(llm=LlmConfig(url="https://llm.example.org/v1", models=["m"],
                                             credential="llm")), Secrets(tmp_path))


@pytest.mark.parametrize("url,allow,ok", [
    ("https://dav.example.org/", False, True), ("http://dav.example.org/", False, False),
    ("http://dav:8000/", True, True), ("dav.example.org", True, False)])
def test_passwords_travel_encrypted(secrets_dir, url, allow, ok):
    server = {"url": url, "allow_http": allow, "credential": "rustical"}
    for raw in ({"calendars": [server | {"id": "a"}]}, {"files": server | {"library": "x"}},
                {"contacts": [server | {"id": "a", "visible_to": "family"}]}):
        cfg = AccessConfig.model_validate(raw)
        if ok:
            check_secrets(cfg, Secrets(secrets_dir))
        else:
            with pytest.raises(ConfigError, match="https://"):
                check_secrets(cfg, Secrets(secrets_dir))


def test_phone_numbers_as_senders_get_a_warning():
    uuid = "00000000-0000-4000-8000-000000000001"
    signal = {"number": "+10000000000", "group_id": "A" * 43 + "="}
    both = AccessConfig(signal=signal | {"senders": {"+10000000001": "Alex", uuid: "Alex"}})
    [warning] = warnings(both)
    assert "1 of the entries" in warning and "+1" not in warning and "Alex" not in warning
    assert warnings(AccessConfig(signal=signal | {"senders": {uuid: "Alex"}})) == []
