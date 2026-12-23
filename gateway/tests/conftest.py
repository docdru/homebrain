from pathlib import Path

import pytest
from gw_helpers import git


@pytest.fixture
def wiki_remote(tmp_path: Path) -> Path:
    """A bare repo standing in for the brain's wiki repository, with one page."""
    bare = tmp_path / "wiki.git"
    git("init", "--bare", "--initial-branch=main", str(bare), cwd=tmp_path)
    seed = tmp_path / "seed"
    git("clone", str(bare), str(seed), cwd=tmp_path)
    (seed / "Todos").mkdir()
    (seed / "Todos" / "Family.md").write_text("# Todos\n\n- [ ] Buy stamps\n- [x] Done thing\n")
    (seed / "Family").mkdir()
    (seed / "Family" / "Private.md").write_text("not for the brain to change\n")
    git("add", ".", cwd=seed)
    git("commit", "-m", "seed", cwd=seed)
    git("push", "origin", "HEAD:main", cwd=seed)
    return bare


@pytest.fixture
def family_remote(tmp_path: Path) -> Path:
    """A family wiki shared read-only with the brain."""
    bare = tmp_path / "family.git"
    git("init", "--bare", "--initial-branch=main", str(bare), cwd=tmp_path)
    seed = tmp_path / "family-seed"
    git("clone", str(bare), str(seed), cwd=tmp_path)
    (seed / "Haushalt").mkdir()
    (seed / "Haushalt" / "Müllabfuhr.md").write_text(
        "# Müllabfuhr\n\nGelbe Tonne: jeden zweiten Dienstag.\n\n"
        "- [ ] Tonne putzen due: 2026-12-23\n- [x] Kalender holen\n"
        "<!-- relevant from mid-January -->\n"
        "```\n- [ ] not a task, code\n```\n")
    git("add", ".", cwd=seed)
    git("commit", "-m", "seed", cwd=seed)
    git("push", "origin", "HEAD:main", cwd=seed)
    return bare


@pytest.fixture
def secrets_dir(tmp_path: Path) -> Path:
    d = tmp_path / "secrets"
    d.mkdir()
    (d / "rustical").write_text("homebrain:app-token-123\n")
    (d / "rustical-alex").write_text("alex:app-token-456\n")
    (d / "seafile").write_text("homebrain@example.org:seafile-pass\n")
    (d / "authelia").write_text("homebrain:authelia-pass\n")
    return d
