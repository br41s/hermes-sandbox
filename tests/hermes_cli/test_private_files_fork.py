"""A job's prompt is read from the private checkout first, and only from inside it."""

import io
import tarfile
import urllib.error
from pathlib import Path

import pytest

from hermes_cli.fork_ext import private_files as pf


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    tmp_path = tmp_path / "root"  # the suite's own HERMES_HOME also sits in tmp_path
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


def test_an_absolute_path_into_the_repo_names_the_same_file(dirs):
    private, repo = dirs
    assert pf.source_path(str(repo / "auditor/auditor.prompt"), repo) == private / "auditor/auditor.prompt"
    assert pf.source_path(str(repo / "only.prompt"), repo) == repo / "only.prompt"
    assert pf.source_path(str(repo / "../secret"), repo) == repo / "../secret"
    outside = private.parent / "elsewhere.prompt"
    assert pf.source_path(str(outside), repo) == outside


def test_without_a_checkout_everything_comes_from_the_repo(dirs, monkeypatch, tmp_path):
    _private, repo = dirs
    monkeypatch.setenv(pf.PRIVATE_DIR_ENV, str(tmp_path / "absent"))
    assert pf.source_path("auditor/auditor.prompt", repo).read_text(encoding="utf-8") == "public"


def test_a_source_that_leaves_the_checkout_is_not_read_through_it(dirs):
    private, repo = dirs
    tmp_path = private.parent
    (tmp_path / "secret").write_text("x", encoding="utf-8")
    (private / "link.prompt").symlink_to(tmp_path / "secret")
    assert pf.source_path("link.prompt", repo) == repo / "link.prompt"
    assert pf.source_path("../secret", repo) == Path(repo) / "../secret"


def test_the_default_checkout_is_under_the_root_and_outside_every_profile(monkeypatch, tmp_path):
    monkeypatch.delenv(pf.PRIVATE_DIR_ENV, raising=False)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "root" / "profiles" / "bl-client"))
    assert "profiles" not in pf.private_root().relative_to(tmp_path).parts


def _archive(files: dict[str, str], top: str = "br41s-hermes-privado-0123456789abcdef") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


def _serve(monkeypatch, data: bytes) -> list:
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        return io.BytesIO(data)

    monkeypatch.setattr(pf.urllib.request, "urlopen", urlopen)
    return requests


def test_a_refresh_replaces_the_whole_copy_and_keeps_the_token_off_redirects(dirs, monkeypatch):
    private, repo = dirs
    (private / "withdrawn.prompt").write_text("old", encoding="utf-8")
    requests = _serve(monkeypatch, _archive({"auditor/auditor.prompt": "new"}))
    assert pf.refresh("secret-token") == "012345678"
    assert pf.source_path("auditor/auditor.prompt", repo).read_text(encoding="utf-8") == "new"
    assert not (private / "withdrawn.prompt").exists()
    assert private.stat().st_mode & 0o077 == 0
    assert requests[0].unredirected_hdrs == {"Authorization": "Bearer secret-token"}
    assert "Authorization" not in requests[0].headers
    assert sorted(p.name for p in private.parent.iterdir()) == ["privado", "repo"]


def test_a_first_refresh_creates_the_copy(dirs, monkeypatch, tmp_path):
    monkeypatch.setenv(pf.PRIVATE_DIR_ENV, str(tmp_path / "fresh" / "privado"))
    _serve(monkeypatch, _archive({"a/a.prompt": "x"}))
    pf.refresh("t")
    assert (tmp_path / "fresh" / "privado" / "a" / "a.prompt").is_file()


@pytest.mark.parametrize("data", [
    b"not an archive",
    _archive({"README.md": "no prompts here"}),
    _archive({"../escape.prompt": "x"}, top=""),
], ids=["not an archive", "no prompts", "path escape"])
def test_a_bad_download_keeps_the_previous_copy_and_never_stops_the_boot(dirs, monkeypatch, capsys, data):
    private, repo = dirs
    _serve(monkeypatch, data)
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    assert pf.main() == 1
    out = capsys.readouterr().out
    assert "the previous copy stays" in out and "secret-token" not in out
    assert pf.source_path("auditor/auditor.prompt", repo).read_text(encoding="utf-8") == "private"
    assert sorted(p.name for p in private.parent.iterdir()) == ["privado", "repo"]


def test_a_refused_token_keeps_the_previous_copy(dirs, monkeypatch, capsys):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)

    monkeypatch.setattr(pf.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert pf.main() == 1
    assert "404" in capsys.readouterr().out
    assert (dirs[0] / "auditor" / "auditor.prompt").is_file()


def test_no_token_is_said_and_downloads_nothing(dirs, monkeypatch, capsys):
    requests = _serve(monkeypatch, b"")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert pf.main() == 1 and requests == []
    assert "no GITHUB_TOKEN" in capsys.readouterr().out
