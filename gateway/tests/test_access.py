import pytest
from gateway.access import load_or_create
from gateway.config import ConfigError


def test_the_token_is_made_once_and_only_its_owner_can_read_it(tmp_path):
    path = tmp_path / "token"
    token = load_or_create(path)
    assert len(token) >= 32 and load_or_create(path) == token
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["token"]


def test_no_start_without_a_usable_token(tmp_path):
    with pytest.raises(ConfigError, match="git pull"):
        load_or_create(tmp_path / "missing" / "token")
    (tmp_path / "token").write_text("")
    with pytest.raises(ConfigError, match="damaged"):
        load_or_create(tmp_path / "token")
