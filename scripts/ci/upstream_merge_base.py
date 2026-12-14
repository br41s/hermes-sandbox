#!/usr/bin/env python3
"""Fork: the upstream release an upstream-merge pull request records, as a commit.

An upstream-merge PR is the one that moves ``UPSTREAM_VERSION`` (``ops/upstream-merge/``).
Upstream's diff-scoped checks (oxlint's warning ratchet, the ty gate) measure a PR against
``HEAD^1``; on such a PR that reads every upstream file the merge touches as the PR's own.
The fork's CI passes the merged tag's commit to them instead, through inputs upstream already
has (``js-tests.yml`` ``base_sha``) or a fork wrapper (``upstream_merge_ty_gate.py``), so no
upstream workflow carries the logic.

    python3 scripts/ci/upstream_merge_base.py >> "$GITHUB_OUTPUT"

needs ``HEAD^1`` in the checkout (``fetch-depth: 2`` or more; the PR's changed-file list is no
use here, GitHub's compare cap empties it on a merge of thousands of files). It prints
``sha=<commit>`` and ``tag=<tag>`` (``GITHUB_OUTPUT`` lines), or empty values when the PR is
not an upstream merge or the tag cannot be resolved.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

UPSTREAM_URL = "https://github.com/NousResearch/hermes-agent.git"
_TAG = re.compile(r"^v\d[\d.]*$")
_REPO = Path(__file__).resolve().parents[2]


def recorded_tag(repo: Path = _REPO) -> str | None:
    try:
        tag = (repo / "UPSTREAM_VERSION").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    return tag if _TAG.match(tag) else None


def tag_commit(tag: str, url: str = UPSTREAM_URL) -> str | None:
    """The commit *tag* names upstream (peeled for an annotated tag)."""
    try:
        out = subprocess.run(
            ["git", "ls-remote", url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=60,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    refs: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref:
            refs[ref] = sha
    return refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")


def moves_upstream_version(repo: Path = _REPO) -> bool:
    """HEAD^1..HEAD changes UPSTREAM_VERSION (a full checkout, as lint.yml's)."""
    res = subprocess.run(["git", "diff", "--quiet", "HEAD^1", "HEAD", "--", "UPSTREAM_VERSION"],
                         cwd=repo, capture_output=True, check=False, timeout=60)
    return res.returncode == 1


def merge_base_for(repo: Path = _REPO) -> tuple[str, str] | None:
    """``(tag, commit)`` when this PR is an upstream merge, else None."""
    tag = recorded_tag(repo) if moves_upstream_version(repo) else None
    sha = tag_commit(tag) if tag else None
    return (tag, sha) if tag and sha else None


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.split("\n\n")[0]).parse_args(argv)
    found = merge_base_for()
    print(f"sha={found[1] if found else ''}")
    print(f"tag={found[0] if found else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
