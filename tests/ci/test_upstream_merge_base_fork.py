"""Fork: an upstream-merge PR (it moves UPSTREAM_VERSION) resolves to the merged tag's commit."""

import importlib.util
import subprocess
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "upstream_merge_base.py"
_spec = importlib.util.spec_from_file_location("upstream_merge_base", _PATH)
base = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(base)


def _git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                   check=True, capture_output=True)


def _repo(tmp_path, first, second):
    _git(tmp_path, "init", "-q")
    (tmp_path / "UPSTREAM_VERSION").write_text(first + "\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    (tmp_path / "UPSTREAM_VERSION").write_text(second + "\n")
    (tmp_path / "other.py").write_text("x = 1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "head")
    return tmp_path


def test_a_pr_that_moves_upstream_version_is_an_upstream_merge(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "v1.0.2", "v1.0.3")
    monkeypatch.setattr(base, "tag_commit", lambda tag: {"v1.0.3": "abc123"}.get(tag))
    assert base.merge_base_for(repo) == ("v1.0.3", "abc123")


def test_any_other_pr_is_not(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "v1.0.3", "v1.0.3")
    monkeypatch.setattr(base, "tag_commit", lambda tag: "abc123")
    assert base.merge_base_for(repo) is None


def test_an_unresolvable_or_malformed_tag_falls_back_to_the_normal_gate(tmp_path, monkeypatch):
    repo = _repo(tmp_path, "v1.0.2", "not-a-tag")
    monkeypatch.setattr(base, "tag_commit", lambda tag: "abc123")
    assert base.merge_base_for(repo) is None
    repo2 = _repo(tmp_path / "b", "v1.0.2", "v1.0.3") if (tmp_path / "b").mkdir() is None else None
    monkeypatch.setattr(base, "tag_commit", lambda tag: None)
    assert base.merge_base_for(repo2) is None
