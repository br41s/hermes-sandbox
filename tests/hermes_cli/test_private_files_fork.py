"""A job's prompt is read from the private checkout first, and only from inside it."""

from pathlib import Path

import pytest

from hermes_cli.fork_ext import private_files as pf


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    private, repo = tmp_path / "privado", tmp_path / "repo"
    for root, text in ((private, "private"), (repo, "public")):
        (root / "auditor").mkdir(parents=True)
        (root / "auditor" / "auditor.prompt").write_text(text, encoding="utf-8")
    (repo / "only.prompt").write_text("public only", encoding="utf-8")
    monkeypatch.setenv(pf.PRIVATE_DIR_ENV, str(private))
    return private, repo


def test_the_private_copy_wins_and_the_repo_fills_the_gaps(dirs):
    _private, repo = dirs
    assert pf.source_path("auditor/auditor.prompt", repo).read_text(encoding="utf-8") == "private"
    assert pf.source_path("only.prompt", repo).read_text(encoding="utf-8") == "public only"


def test_without_a_checkout_everything_comes_from_the_repo(dirs, monkeypatch, tmp_path):
    _private, repo = dirs
    monkeypatch.setenv(pf.PRIVATE_DIR_ENV, str(tmp_path / "absent"))
    assert pf.source_path("auditor/auditor.prompt", repo).read_text(encoding="utf-8") == "public"


def test_a_source_that_leaves_the_checkout_is_not_read_through_it(dirs, tmp_path):
    private, repo = dirs
    (tmp_path / "secret").write_text("x", encoding="utf-8")
    (private / "link.prompt").symlink_to(tmp_path / "secret")
    assert pf.source_path("link.prompt", repo) == repo / "link.prompt"
    assert pf.source_path("../secret", repo) == Path(repo) / "../secret"


def test_the_default_checkout_is_under_the_root_and_outside_every_profile(monkeypatch, tmp_path):
    monkeypatch.delenv(pf.PRIVATE_DIR_ENV, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "root" / "profiles" / "bl-client"))
    assert "profiles" not in pf.private_root().relative_to(tmp_path).parts
