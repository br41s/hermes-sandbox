"""fork: the upstream-release check, and the two gates that relax on it.

``scripts/ci/upstream_release_merge.py`` decides whether a change merges an upstream release;
the catalog admission gate and the code-health ratchet relax only for content identical to that
release. The release commit must come from upstream (stubbed here: no network in tests), be in the
head's history and not in the base's.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

from scripts.code_health import upstream_merge
from scripts.code_health.model import Finding

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_mod = _load("upstream_release_merge_under_test", "scripts/ci/upstream_release_merge.py")
catalog_mod = _load("catalog_changed_entries_under_test", "scripts/ci/catalog_changed_entries.py")


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _commit(repo: Path, files: dict[str, str], msg: str) -> str:
    _write(repo, files)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def history(tmp_path):
    """main (records v1.0.0) <- fork branch merging upstream U (v1.0.1) <- PR merge commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    root = _commit(repo, {"UPSTREAM_VERSION": "v1.0.0\n", "plugin-catalog/a.yaml": "a: 1\n",
                          "core.py": "x = 1\n"}, "root")
    _git(repo, "checkout", "-q", "-b", "upstream")
    upstream = _commit(repo, {"plugin-catalog/b.yaml": "b: 1\n", "plugin-catalog/c.yaml": "c: 1\n",
                              "core.py": "x = 2\n"}, "upstream release")
    _git(repo, "checkout", "-q", "main")
    main = _commit(repo, {"fork.py": "y = 1\n"}, "fork work")
    _git(repo, "checkout", "-q", "-b", "sync")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge upstream v1.0.1", upstream)
    # the sync's own edit to an upstream entry, and the recorded version
    _commit(repo, {"plugin-catalog/c.yaml": "c: 2\n", "UPSTREAM_VERSION": "v1.0.1\n"}, "record")
    sync = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "PR merge", sync)  # GitHub's pull_request merge commit
    return {"repo": repo, "root": root, "upstream": upstream, "main": main, "sync": sync}


def test_a_verified_release_merge_is_recognised(history, monkeypatch):
    monkeypatch.setattr(release_mod, "upstream_tag_commit", lambda tag: history["upstream"])
    assert release_mod.merged_release(history["repo"], "HEAD^1", "HEAD") == ("v1.0.1", history["upstream"])


def test_no_release_when_the_recorded_version_is_unchanged(history, monkeypatch):
    monkeypatch.setattr(release_mod, "upstream_tag_commit", lambda tag: history["upstream"])
    assert release_mod.merged_release(history["repo"], history["sync"], "HEAD") is None


def test_no_release_when_upstream_does_not_know_the_tag(history, monkeypatch):
    monkeypatch.setattr(release_mod, "upstream_tag_commit", lambda tag: None)
    assert release_mod.merged_release(history["repo"], "HEAD^1", "HEAD") is None


def test_no_release_when_upstreams_commit_is_not_merged_here(history, monkeypatch):
    # A PR naming a real upstream tag it does not actually merge relaxes nothing.
    monkeypatch.setattr(release_mod, "upstream_tag_commit", lambda tag: history["root"])
    assert release_mod.merged_release(history["repo"], "HEAD^1", "HEAD") is None


def test_no_release_when_the_base_already_has_the_commit(history, monkeypatch):
    monkeypatch.setattr(release_mod, "upstream_tag_commit", lambda tag: history["root"])
    assert release_mod.merged_release(history["repo"], history["main"], "HEAD") is None


@pytest.mark.parametrize("tag", ["v0.23.6+canary.1", "rc.1-v0.23.6", "main", "v1.0.1; rm -rf /"])
def test_only_release_tags_are_looked_up(tag):
    assert release_mod.upstream_tag_commit(tag) is None


def _run_catalog_gate(repo: Path, monkeypatch, tmp_path, release):
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(catalog_mod, "_upstream_release_merge", lambda: release)
    code = catalog_mod.main([])
    return code, (out.read_text() if out.exists() else "")


def test_catalog_gate_refuses_code_in_an_entry_pr_without_a_release(history, monkeypatch, tmp_path, capsys):
    code, _ = _run_catalog_gate(history["repo"], monkeypatch, tmp_path, None)
    assert code == 1
    assert "may only touch plugin-catalog" in capsys.readouterr().out


def test_catalog_gate_validates_only_entries_that_differ_from_the_release(history, monkeypatch, tmp_path):
    code, output = _run_catalog_gate(history["repo"], monkeypatch, tmp_path, ("v1.0.1", history["upstream"]))
    assert code == 0
    listed = output.split("files<<__EOF__\n", 1)[1].split("\n__EOF__", 1)[0].split("\n")
    # b.yaml is exactly upstream's; c.yaml was edited in the sync, so it still goes to validation.
    assert listed == ["plugin-catalog/c.yaml"]


def _finding(path, rule="PLC0415", scope="f", detail="import inside a function", line=1):
    return Finding(path=path, rule=rule, scope=scope, line=line, detail=detail)


def test_ratchet_excuses_only_findings_identical_on_the_release(monkeypatch):
    head = [_finding("a.py"), _finding("a.py", line=2), _finding("b.py", rule="FILE_LINES", scope="<module>",
                                                                   detail="lines 2016 > 2013")]
    upstream_findings = [_finding("a.py"), _finding("b.py", rule="FILE_LINES", scope="<module>",
                                                    detail="lines 2000 > 1990")]
    monkeypatch.setattr(upstream_merge, "merged_release", lambda repo, base, h: ("v1.0.1", "f" * 40))
    monkeypatch.setattr(upstream_merge.gitio, "changed_files",
                        lambda repo, base, sha: [type("C", (), {"old": p, "new": p})() for p in ("a.py", "b.py")])
    monkeypatch.setattr(upstream_merge.gitio, "module_moves", lambda repo, tree, changes: {})
    monkeypatch.setattr(upstream_merge, "compare", lambda *a, **k: upstream_findings)

    class _Measurer:
        def measure_base(self, tree, paths):
            return {}

        def measure(self, tree, paths):
            return {}

    upstream_merge.excuse_upstream_findings(ROOT, _Measurer(), "base", None, head)
    # one upstream finding excuses one head finding; a fork-made difference in value is not excused
    assert [f.allowed_reason is not None for f in head] == [True, False, False]
    assert "v1.0.1" in head[0].allowed_reason


def test_ratchet_is_strict_without_a_verified_release(monkeypatch):
    head = [_finding("a.py")]
    monkeypatch.setattr(upstream_merge, "merged_release", lambda repo, base, h: None)
    upstream_merge.excuse_upstream_findings(ROOT, object(), "base", None, head)
    assert head[0].allowed_reason is None
