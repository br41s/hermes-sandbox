"""docker/cont-init.d/03-biglobster-config reports a clone its boot pull could not update.

The biglobster profile's workspace clone sat frozen from 2026-08-28 to 2026-12-22:
one unpushed commit on a clean ``main`` refused every ``pull --ff-only``, and the
only trace was a boot warning. These tests run the real shell function, lifted
from the script, against throwaway git repos.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

BOOT_SCRIPT = (Path(__file__).resolve().parent.parent
               / "docker" / "cont-init.d" / "03-biglobster-config")

pytestmark = pytest.mark.skipif(
    not (shutil.which("git") and shutil.which("sh")), reason="needs git and sh")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false", *args],
                   cwd=cwd, check=True, capture_output=True)


def _commit(repo: Path, name: str) -> None:
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", name)


@pytest.fixture
def repos(tmp_path: Path) -> tuple[Path, Path]:
    upstream, clone = tmp_path / "upstream", tmp_path / "clone"
    upstream.mkdir()
    _git(upstream, "init", "-b", "main")
    _commit(upstream, "a")
    _git(tmp_path, "clone", str(upstream), str(clone))
    return upstream, clone


def _pull_and_report(clone: Path, home: Path) -> list[dict]:
    """What boot does: a pull that may fail, then the report."""
    func = re.search(r"^report_checkout_drift\(\) \{\n.*?^\}$",
                     BOOT_SCRIPT.read_text(encoding="utf-8"), re.DOTALL | re.MULTILINE)
    assert func, "report_checkout_drift is gone from the boot script"
    script = ('as_hermes() { "$@"; }\n' + func.group(0) +
              '\ngit -C "$1" pull --ff-only --quiet 2>/dev/null'
              '\nreport_checkout_drift "$1" "biglobster/biglobster"\n')
    subprocess.run(["sh", "-c", script, "sh", str(clone)], check=True,
                   env={"HERMES_HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin"})
    log = home / "incidents" / "checkout-drift.jsonl"
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def test_unpushed_commit_that_blocks_the_pull_is_reported(repos, tmp_path):
    upstream, clone = repos
    _commit(clone, "local")
    _commit(upstream, "b")
    _commit(upstream, "c")
    (rec,) = _pull_and_report(clone, tmp_path / "home")
    assert (rec["checkout"], rec["ahead"], rec["behind"]) == ("biglobster/biglobster", 1, 2)
    assert rec["path"] == str(clone)


def test_clone_that_updates_is_silent(repos, tmp_path):
    upstream, clone = repos
    _commit(upstream, "b")
    assert _pull_and_report(clone, tmp_path / "home") == []


def test_unreachable_remote_is_silent(repos, tmp_path):
    _, clone = repos
    _git(clone, "remote", "set-url", "origin", str(tmp_path / "nowhere"))
    assert _pull_and_report(clone, tmp_path / "home") == []


def test_both_sync_sections_call_it():
    text = BOOT_SCRIPT.read_text(encoding="utf-8")
    six, six_b = text.index("--- 6: per-profile"), text.index("--- 6b:")
    assert "report_checkout_drift " in text[six:six_b]
    assert "report_checkout_drift " in text[six_b:text.index("--- 7:")]
