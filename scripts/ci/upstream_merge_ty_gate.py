#!/usr/bin/env python3
"""Fork: the blocking ty gate for an upstream-merge pull request.

``lint_baseline.py diff --ty-gate`` measures a PR against one base. An upstream merge has
two parents, and neither is a fair base on its own:

* against ``main`` every upstream file the merge touches reads as this PR's own errors
  (118 on the v1.0.3 merge, PR 645, every one of them upstream's code);
* against the merged upstream tag every fork patch reads as new, along with its old type
  debt (34 on the same merge, every line already on ``main``).

An error belongs to the merge only if it is new against BOTH. This runs the unchanged gate
twice and fails on that intersection, matched by path, rule and message (line numbers move
between bases). Either run failing closed (no base report) fails closed here too.

Usage (lint.yml calls it when a PR moves ``UPSTREAM_VERSION``)::

    python scripts/ci/upstream_merge_ty_gate.py --main-sha SHA --upstream-sha SHA \
        --upstream-tag v1.0.3 --baseline-dir DIR --out-dir DIR --head-ref REF
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_ERROR_LINE = re.compile(r"^(?P<path>[^\s:][^:]*):(?P<line>\d+): \[(?P<rule>[^\]]+)\] (?P<msg>.*)$")


def parse_blocking(stderr: str) -> list[tuple[str, int, str, str]]:
    """The ``path:line: [rule] message`` lines ``lint_diff._emit_blocking_ty_errors`` prints."""
    out = []
    for raw in stderr.splitlines():
        m = _ERROR_LINE.match(raw.strip())
        if m:
            out.append((m["path"], int(m["line"]), m["rule"], m["msg"]))
    return out


def intersect(
    vs_main: list[tuple[str, int, str, str]], vs_upstream: list[tuple[str, int, str, str]]
) -> list[tuple[str, int, str, str]]:
    """Errors new against both bases, as a multiset keyed without the line number."""
    budget = Counter((p, r, m) for p, _, r, m in vs_upstream)
    kept = []
    for p, n, r, m in vs_main:
        if budget[(p, r, m)] > 0:
            budget[(p, r, m)] -= 1
            kept.append((p, n, r, m))
    return kept


def _run_gate(base_sha: str, base_ref: str, head_ref: str, out_dir: Path, baseline_dir: Path | None):
    cmd = [sys.executable, str(_REPO / "scripts/ci/lint_baseline.py"), "diff",
           "--base-sha", base_sha, "--base-ref", base_ref, "--head-ref", head_ref,
           "--out-dir", str(out_dir), "--ty-gate"]
    if baseline_dir is not None:
        cmd += ["--baseline-dir", str(baseline_dir)]
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}  # no per-run annotations
    # One full ty scan per base takes ~3 min on CI; 30 min means it hung.
    res = subprocess.run(cmd, cwd=_REPO, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", env=env, check=False, timeout=1800)
    sys.stdout.write(res.stdout)
    return res.returncode, res.stderr


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--main-sha", required=True)
    ap.add_argument("--upstream-sha", required=True)
    ap.add_argument("--upstream-tag", required=True)
    ap.add_argument("--baseline-dir", type=Path, default=None)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--head-ref", default="HEAD")
    args = ap.parse_args(argv)

    rc_main, err_main = _run_gate(args.main_sha, "HEAD^1", args.head_ref, args.out_dir / "vs-main", args.baseline_dir)
    rc_up, err_up = _run_gate(args.upstream_sha, f"upstream {args.upstream_tag}", args.head_ref,
                              args.out_dir / "vs-upstream", None)
    for rc, label, err in ((rc_main, "main", err_main), (rc_up, args.upstream_tag, err_up)):
        if rc not in (0, 1):
            sys.stderr.write(err)
            print(f"ty gate failed closed: the run against {label} exited {rc}", file=sys.stderr)
            return rc or 2

    vs_main, vs_up = parse_blocking(err_main), parse_blocking(err_up)
    new = intersect(vs_main, vs_up)
    summary = [
        f"# 🔎 ty gate for an upstream merge: `{args.head_ref}`\n",
        f"New against main: {len(vs_main)}. New against upstream {args.upstream_tag}: {len(vs_up)}. "
        f"New against both (this merge's own): **{len(new)}**.\n",
    ]
    summary += [f"- `{p}:{n}` [{r}] {m}" for p, n, r, m in new[:50]]
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "summary.md").write_text("\n".join(summary) + "\n", encoding="utf-8")

    gha = os.environ.get("GITHUB_ACTIONS") == "true"
    for p, n, r, m in new:
        print(f"{p}:{n}: [{r}] {m}", file=sys.stderr)
        if gha:
            print(f"::error file={p},line={n},title=ty ({r})::{m}")
    if new:
        print(f"ty gate failed: {len(new)} new blocking type error(s) against both main and upstream "
              f"{args.upstream_tag}.", file=sys.stderr)
        return 1
    print(f"ty gate passed: 0 errors new against both main and upstream {args.upstream_tag} "
          f"({len(vs_main)} are upstream's, {len(vs_up)} were already on main).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
