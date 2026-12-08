"""fork: is this change an upstream release merge, and which upstream commit does it bring in?

Two gates need the answer (``scripts/ci/catalog_changed_entries.py`` and the code-health
ratchet, ``scripts/code_health/upstream_merge.py``): both hold a weekly upstream sync to rules
written for a single hand-made change, and both may relax only for content that is exactly what
upstream released. So the answer must not be anything the change itself can assert:

* the tag name comes from ``UPSTREAM_VERSION`` at the head, must differ from the base's, and must be
  a release tag (``vX.Y.Z`` / ``vYYYY.M.D[.N]``, the rule ``scripts/upstream_drift.py`` owns);
* the commit comes from upstream's own repository (``git ls-remote``), never from a local tag:
  the fork's tags and the PR's history are writable by whoever opens the PR;
* that commit must be an ancestor of the head and NOT of the base: this change merges it.

Any failure (offline, unknown tag, ancestry) answers None and the caller keeps its strict rule.
Stdlib only: the catalog gate runs it with ``python3 -I`` before anything is installed.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

UPSTREAM_URL = "https://github.com/NousResearch/hermes-agent.git"
_RELEASE = re.compile(r"v\d+\.\d+\.\d+|v\d{4}\.\d+\.\d+(?:\.\d+)?")
_SHA = re.compile(r"[0-9a-f]{40}")
_TIMEOUT_S = 60


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", stdin=subprocess.DEVNULL, timeout=_TIMEOUT_S, check=False)


def _recorded(repo: Path, rev: str | None) -> str | None:
    if rev is None:  # the working tree
        try:
            return (repo / "UPSTREAM_VERSION").read_text(encoding="utf-8-sig").strip() or None
        except OSError:
            return None
    proc = _git(repo, "show", f"{rev}:UPSTREAM_VERSION")
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def upstream_tag_commit(tag: str) -> str | None:
    """The commit upstream's repository says ``tag`` names (peeled), or None."""
    if not _RELEASE.fullmatch(tag):
        return None
    try:
        proc = subprocess.run(["git", "ls-remote", UPSTREAM_URL, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL,
                              timeout=_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    refs = dict(reversed(line.split("\t", 1)) for line in proc.stdout.splitlines() if "\t" in line)
    sha = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
    return sha if proc.returncode == 0 and sha and _SHA.fullmatch(sha) else None


def merged_release(repo: Path, base: str, head: str | None = None) -> tuple[str, str] | None:
    """``(tag, commit)`` of the upstream release that ``head`` merges and ``base`` lacks, else None.

    ``head`` None is the working tree, judged with ``HEAD`` for ancestry."""
    tag = _recorded(repo, head)
    if not tag or tag == _recorded(repo, base):
        return None
    sha = upstream_tag_commit(tag)
    if sha is None:
        return None
    tip = head or "HEAD"
    if _git(repo, "merge-base", "--is-ancestor", sha, tip).returncode != 0:
        return None  # not in the head's history (also: commit missing locally)
    if _git(repo, "merge-base", "--is-ancestor", sha, base).returncode == 0:
        return None  # already on the base: this change does not merge it
    return tag, sha
