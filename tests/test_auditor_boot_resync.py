"""03-biglobster-config §6d keeps the auditor's clone, SOUL and prompt current.

Its SOUL and prompt come from the private checkout (§0a), its code from the clone.

On 2026-12-22 a deploy left the auditor on old instructions: a stray edit in its
clone blocked the ff-only pull, and the prompt resync only looked in the default
cron store while the review job lives in the auditor's own. These tests run the
section's real shell and Python against scratch repos and stores.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOT_SCRIPT = REPO_ROOT / "docker" / "cont-init.d" / "03-biglobster-config"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull}


@pytest.fixture(scope="module")
def section() -> str:
    text = BOOT_SCRIPT.read_text(encoding="utf-8")
    return text[text.index("# --- 6d: auto-resync"):text.index("# --- 6e: auditor GitHub webhook")]


def _run(cmd, **env) -> str:
    out = subprocess.run(cmd, env={**os.environ, **GIT_ENV, **env}, capture_output=True, text=True,
                         timeout=120, cwd=str(REPO_ROOT), check=False)
    assert out.returncode == 0, out.stderr
    return out.stdout


def _git(repo: Path, *args: str) -> str:
    return _run(["git", "-C", str(repo), *args]).strip()


def _commit(repo: Path, version: str) -> None:
    for name in ("auditor/pending.py", "other.py"):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{name} {version}\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", version)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    """A HERMES_HOME whose auditor clone has fetched v2 but still sits on v1."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-qb", "main")
    _commit(upstream, "v1")
    clone = tmp_path / "home/profiles/auditor/workspace/hermes-sandbox"
    clone.parent.mkdir(parents=True)
    _run(["git", "clone", "-q", str(upstream), str(clone)])
    _commit(upstream, "v2")
    _git(clone, "fetch", "-q")
    for name in ("docker/profiles/auditor/SOUL.md", "auditor/auditor.prompt"):
        path = tmp_path / "home/privado" / name
        path.parent.mkdir(parents=True)
        path.write_text(f"{name} v2\n", encoding="utf-8")
    return tmp_path / "home"


def _seed_jobs(home: Path, own_store: bool) -> dict:
    """Create the review job and merge-on-green, and point the webhook route at the former."""
    script = f"""
import contextlib, json
from pathlib import Path
from cron.jobs import create_job, update_job, use_cron_store
own = {own_store!r}
with use_cron_store(Path({str(home / "profiles/auditor")!r})) if own else contextlib.nullcontext():
    ids = {{n: create_job(prompt="old", schedule="every 6 hours", name=n)["id"]
           for n in ("merge-on-green", "auditor-review")}}
print(json.dumps(ids))
"""
    ids = json.loads(_run([sys.executable, "-c", script], HERMES_HOME=str(home),
                          PYTHONPATH=str(REPO_ROOT)).splitlines()[-1])
    route = {"trigger_cron_job_id": ids["auditor-review"]}
    (home / "config.yaml").write_text(json.dumps(
        {"platforms": {"webhook": {"extra": {"routes": {"auditor-pr-trigger": route}}}}}), encoding="utf-8")
    return ids


def _boot(section: str, home: Path) -> str:
    return _run(["bash", "-c", 'as_hermes() { "$@"; }\n' + section], HERMES_HOME=str(home),
                INSTALL_DIR=str(REPO_ROOT), PY=sys.executable, PRIVATE_DIR=str(home / "privado"))


def _jobs(store: Path) -> dict:
    data = json.loads((store / "cron/jobs.json").read_text(encoding="utf-8"))
    return {job["id"]: job for job in data["jobs"]}


def test_a_dirty_clone_is_stashed_and_fast_forwarded(section, home) -> None:
    clone = home / "profiles/auditor/workspace/hermes-sandbox"
    (clone / "other.py").write_text("hand edit\n", encoding="utf-8")

    out = _boot(section, home)

    assert "Fast-forwarded" in out
    assert _git(clone, "rev-parse", "HEAD") == _git(clone, "rev-parse", "origin/main")
    assert "hand edit" in _git(clone, "stash", "show", "-p")
    assert "v2" in (home / "profiles/auditor/SOUL.md").read_text(encoding="utf-8")


def test_without_the_private_copy_the_auditor_keeps_what_it_has(section, home) -> None:
    ids = _seed_jobs(home, True)
    (home / "profiles/auditor/SOUL.md").write_text("live\n", encoding="utf-8")
    (home / "privado").rename(home / "gone")

    _boot(section, home)

    assert (home / "profiles/auditor/SOUL.md").read_text(encoding="utf-8") == "live\n"
    assert _jobs(home / "profiles/auditor")[ids["auditor-review"]]["prompt"] == "old"


def test_local_commits_are_kept_and_reported(section, home) -> None:
    clone = home / "profiles/auditor/workspace/hermes-sandbox"
    _git(clone, "commit", "-q", "--allow-empty", "-m", "local")
    before = _git(clone, "rev-parse", "HEAD")

    assert "still behind origin/main" in _boot(section, home)
    assert _git(clone, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("own_store", [True, False])
def test_only_the_review_job_gets_the_prompt(section, home, own_store) -> None:
    from cron.fork_ext.prompt_sync import prompt_sha

    ids = _seed_jobs(home, own_store)
    assert "into 1 job(s)" in _boot(section, home)

    jobs = _jobs(home / "profiles/auditor" if own_store else home)
    review = jobs[ids["auditor-review"]]
    assert review["prompt"].strip() == "auditor/auditor.prompt v2"
    assert review["prompt_synced_sha"] == prompt_sha(review["prompt"])
    assert jobs[ids["merge-on-green"]]["prompt"] == "old"

    assert "into 0 job(s)" in _boot(section, home)  # second boot: nothing to do


def test_a_missing_review_job_is_reported(section, home) -> None:
    (home / "config.yaml").write_text("{}\n", encoding="utf-8")
    assert "auditor review job not found" in _boot(section, home)
