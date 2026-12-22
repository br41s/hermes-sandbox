"""PRs opened for the owner: the auditor reviews them but never merges them.

Every PR on our repos is authored by ``br41s``, whether a content cron opened it
or Brais asked a Claude session for it, so the author cannot tell them apart. On
2026-12-22 the auditor merged biglobster#996 (blog files only, so content tier)
while Brais was still being asked for his go-ahead.

What does tell them apart is how the PR was made. A Claude session works on a
``claude/`` branch or signs the PR body; the cron agents do neither (checked on
the last 119 merged PRs of biglobster and hermes-sandbox: 96 signed, all from
sessions; the 23 ``content-update/``, ``infographic/`` and ``blog/`` ones not).
So routine publishing keeps merging on its own.
"""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Optional

_BRANCH_PREFIX = "claude/"
#: Matched case-insensitively anywhere in the PR body.
_BODY_MARKERS = ("claude-projects-attribution", "generated with [claude code]")

HOLD_REASON = "opened for the owner (Claude session) — review it, the owner merges it"


def is_held(head_ref: Optional[str], body: Optional[str]) -> bool:
    """True if this PR waits for the owner's own merge."""
    if (head_ref or "").startswith(_BRANCH_PREFIX):
        return True
    text = (body or "").lower()
    return any(marker in text for marker in _BODY_MARKERS)


def check_owner_hold(repo: str, number: int) -> tuple[bool, str]:
    """``(may_merge, reason)`` read fresh from GitHub; an unreadable PR is held."""
    cmd = ["gh", "pr", "view", str(number), "--repo", repo, "--json", "headRefName,body"]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=True
        ).stdout
        pr = json.loads(out)
        head_ref, body = pr["headRefName"], pr["body"]
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
            FileNotFoundError, ValueError, KeyError, TypeError) as e:
        print(f"auditor.owner_hold: gh pr view failed: {e}", file=sys.stderr)
        return False, "could not read the PR to see whose merge it is — not auto-merging"
    if is_held(head_ref, body):
        return False, f"owner hold: {HOLD_REASON}. Do NOT merge."
    return True, "ok: not held for the owner"
