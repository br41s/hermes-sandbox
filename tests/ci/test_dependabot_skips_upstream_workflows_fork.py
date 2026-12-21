"""Fork: Dependabot bumps only the fork's own workflows.

Upstream bumps the action pins in its own workflows and the weekly upstream merge brings them in.
A Dependabot PR that bumps them here only adds patches to upstream files (a conflict at every
merge) and breaks upstream's pinned-SHA tests (PR 652, closed 2026-12-15). So `.github/dependabot.yml`
lists every upstream workflow under `exclude-paths`, and this test keeps that list complete: a
workflow an upstream merge adds fails here until it is listed, and a fork workflow added later
goes in FORK_WORKFLOWS below.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github/workflows"

# The workflows the fork wrote itself: Dependabot keeps bumping these.
FORK_WORKFLOWS = frozenset(
    {
        "blob-size-check.yml",
        "case-collision-check.yml",
        "ci.yml",
        "contributor-check.yml",
        "docker-lint.yml",
        "ghcr-publish.yml",
        "history-check.yml",
        "icons-freshness-check.yml",
        "infographic-check.yml",
        "lazy-deps-guard.yml",
        "lockfile-diff.yml",
        "profile-artifact-check.yml",
        "prompt-surface-diff.yml",
        "shorts-studio.yml",
        "supply-chain-audit.yml",
        "upstream-drift.yml",
        "upstream-rehearsal.yml",
        "uv-lockfile-check.yml",
    }
)


def _excluded() -> set[str]:
    # The test env has no PyYAML; the block is a plain list under the github-actions entry.
    text = (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
    # One ecosystem entry and one list, so `directory` and `exclude-paths` below are that entry's.
    assert text.count("package-ecosystem:") == 1, (
        "a second ecosystem entry: parse per entry"
    )
    assert text.count("exclude-paths:") == 1, "more than one exclude-paths list"
    block = re.search(
        r'^    exclude-paths:\n((?:      - "[^"]+"\n)+)', text, re.MULTILINE
    )
    assert block, (
        "no exclude-paths list under the github-actions entry of .github/dependabot.yml"
    )
    assert re.search(r'^    directory: "/"$', text, re.MULTILINE), (
        "exclude-paths are relative to directory; keep it '/'"
    )
    return set(re.findall(r'"([^"]+)"', block.group(1)))


def _workflows() -> set[str]:
    return {p.name for p in WORKFLOWS.iterdir() if p.suffix in (".yml", ".yaml")}


def test_every_upstream_workflow_is_excluded():
    excluded = _excluded()
    missing = sorted(
        p
        for p in (f".github/workflows/{n}" for n in _workflows() - FORK_WORKFLOWS)
        if p not in excluded
    )
    assert not missing, (
        "workflows Dependabot would bump: add each to exclude-paths in .github/dependabot.yml "
        "if upstream's, or to FORK_WORKFLOWS here if the fork wrote it:\n  "
        + "\n  ".join(missing)
    )


def test_no_fork_workflow_is_excluded():
    wrong = sorted(e for e in _excluded() if Path(e).name in FORK_WORKFLOWS)
    assert not wrong, (
        "fork workflows must keep their Dependabot bumps:\n  " + "\n  ".join(wrong)
    )


def test_every_exclusion_and_fork_workflow_exists():
    stale = sorted(e for e in _excluded() if not (ROOT / e).is_file())
    stale += sorted(
        f"FORK_WORKFLOWS: {n}" for n in FORK_WORKFLOWS if not (WORKFLOWS / n).is_file()
    )
    assert not stale, (
        "entries for workflows that no longer exist (drop them):\n  "
        + "\n  ".join(stale)
    )
