"""fork: an upstream release merge is not held to the ratchet for code that is exactly upstream's.

The ratchet compares a merge commit with fork ``main``. An upstream release moves and rewrites
units across many commits; upstream's CI ratcheted each one against its own history, but judged
in one step against ``main`` a moved unit can read as new debt (v0.23.6: 15 findings in files
byte-identical to the release). Fixing them in place would be edits to upstream files, i.e.
conflicts on every later merge.

So when the change merges a verified upstream release (``scripts/ci/upstream_release_merge.py``:
the commit comes from upstream's own repository, never from the PR), each head finding is excused
if judging that release itself against the same base gives the identical finding: same path, rule,
unit and detail (the detail carries the measured value and cap, so a fork edit that makes a unit
worse than upstream's stays a finding). Each upstream finding excuses at most one head finding.
Excused findings print under "Allowed", naming the release, so a reviewer sees them.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts.code_health import gitio
from scripts.code_health.compare import compare
from scripts.code_health.config import in_scope
from scripts.code_health.model import Finding


def merged_release(repo: Path, base: str, head: str | None):
    """The verified upstream release ``head`` merges, or None. A checkout without the helper (the
    hook's exported tree, an older branch) stays strict."""
    try:
        from scripts.ci.upstream_release_merge import merged_release as verified
    except ImportError:
        return None
    return verified(repo, base, head)


def excuse_upstream_findings(repo: Path, measurer, base: str, head: str | None,
                             findings: list[Finding]) -> None:
    pending = [f for f in findings if f.allowed_reason is None]
    if not pending:
        return
    release = merged_release(repo, base, head)
    if release is None:
        return
    tag, sha = release
    paths = {f.path for f in pending}
    changes = [c for c in gitio.changed_files(repo, base, sha) if c.new in paths]
    if not changes:
        return
    olds: set[str] = set()
    for c in changes:
        if c.old and in_scope(c.old):
            olds.add(c.old)
    base_m = measurer.measure_base(base, sorted(olds))
    upstream_m = measurer.measure(sha, sorted({c.new for c in changes if c.new is not None}))
    upstream = Counter((f.path, f.rule, f.scope, f.detail)
                       for f in compare(base_m, upstream_m, changes, gitio.module_moves(repo, sha, changes)))
    for finding in pending:
        key = (finding.path, finding.rule, finding.scope, finding.detail)
        if upstream[key] > 0:
            upstream[key] -= 1
            finding.allowed_reason = f"identical on upstream {tag}, which this change merges"
