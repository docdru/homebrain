"""Only pages of the wiki's own are read or written, never what a link in it leads to."""

import pytest
from gateway.config import Secrets
from gateway.connectors.wiki import PathRefused, WikiConnector
from gw_helpers import git
from test_app import make_config


@pytest.fixture
def wiki(tmp_path, secrets_dir, wiki_remote) -> WikiConnector:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "page.md").write_text("- [ ] outside words\n")
    clone = tmp_path / "edit"
    git("clone", str(wiki_remote), str(clone), cwd=tmp_path)
    (clone / "Notes").mkdir()
    (clone / "Notes" / "real.md").write_text("- [ ] inside words\n")
    (clone / "Notes" / "file.md").symlink_to(outside / "page.md")
    (clone / "Notes" / "folder").symlink_to(outside)
    (clone / "Notes" / "inside.md").symlink_to("../Family/Private.md")
    (clone / "Notes" / "git").symlink_to("../.git")
    git("add", ".", cwd=clone)
    git("commit", "-m", "links", cwd=clone)
    git("push", "origin", "HEAD:main", cwd=clone)
    return WikiConnector(make_config(wiki_remote), Secrets(secrets_dir), tmp_path / "wiki")


async def test_lists_and_searches_leave_links_out(wiki):
    assert await wiki.search("words") == [("Notes/real.md", "- [ ] inside words")]
    assert [p for p, _ in await wiki.open_tasks()] == ["Notes/real.md", "Todos/Family.md"]
    assert await wiki.list_pages("Notes/") == ["Notes/real.md"]


@pytest.mark.parametrize("page", ["Notes/file", "Notes/folder/page", "Notes/inside",
                                  "Notes/git/x"])
async def test_links_are_neither_read_nor_written(wiki, tmp_path, page):
    for attempt in (wiki.read(page), wiki.write(page, "new", None), wiki.append(page, "new", None),
                    wiki.write(page, "new", None, "0" * 64), wiki.delete(page, None, "0" * 64)):
        with pytest.raises(PathRefused):
            await attempt
    assert (tmp_path / "outside" / "page.md").read_text() == "- [ ] outside words\n"
    assert not (wiki.dir / ".git" / "x.md").exists()
    assert git("status", "--porcelain", cwd=wiki.dir) == ""


async def test_other_pages_still_work(wiki):
    await wiki.append("Notes/real", "- [ ] more", None)
    assert (await wiki.read("Notes/real"))[1] == "- [ ] inside words\n- [ ] more\n"
