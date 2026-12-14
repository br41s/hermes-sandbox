#!/usr/bin/env python3
"""Fork: the blocking ty gate for an upstream-merge pull request.

``lint_baseline.py diff --ty-gate`` measures a PR against one base. An upstream merge has
two parents, and neither is a fair base on its own:

* against ``main`` every upstream file the merge touches reads as this PR's own errors
  (118 on the v1.0.3 merge, PR 645, every one of them upstream's code);
* against the merged upstream tag every fork patch reads as new, along with its old type
  debt (208 on the same merge, every line already on ``main``).

An error belongs to the merge only if it is new against BOTH. This runs the unchanged gate
twice and fails on that intersection, matched by path, rule and message (line numbers move
between bases). Either run failing closed (no base report) fails closed here too.

Usage: a drop-in for ``lint_baseline.py diff`` (``lint.yml`` calls it in that command's place,
the fork's only line in that step)::

    python scripts/ci/upstream_merge_ty_gate.py diff --base-sha SHA --base-ref HEAD^1 \
        --head-ref REF --baseline-dir DIR --out-dir DIR --ty-gate

On any other PR it hands the exact arguments to ``lint_baseline.py`` and changes nothing.
"""

from __future__ import annotations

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


def _run_gate(args: list[str]) -> tuple[int, str]:
    cmd = [sys.executable, str(_REPO / "scripts/ci/lint_baseline.py"), *args]
    env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}  # no per-run annotations
    # One full ty scan per base takes ~3 min on CI; 30 min means it hung.
    res = subprocess.run(cmd, cwd=_REPO, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", env=env, check=False, timeout=1800)
    sys.stdout.write(res.stdout)
    return res.returncode, res.stderr


def _with(args: list[str], flag: str, value: str | None) -> list[str]:
    """*args* with ``flag``'s value replaced (dropped when *value* is None)."""
    out, skip = [], False
    for i, a in enumerate(args):
        if skip:
            skip = False
            continue
        if a == flag:
            skip = True
            continue
        if a.startswith(flag + "="):
            continue
        out.append(a)
    return out if value is None else [*out, flag, value]


def _value(args: list[str], flag: str) -> str | None:
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from upstream_merge_base import merge_base_for

    found = merge_base_for() if args[:1] == ["diff"] else None
    if found is None:  # not an upstream merge: exactly upstream's gate
        os.execv(sys.executable, [sys.executable, str(_REPO / "scripts/ci/lint_baseline.py"), *args])
    tag, upstream_sha = found
    out_dir = Path(_value(args, "--out-dir") or "lint-reports")
    head_ref = _value(args, "--head-ref") or "HEAD"
    print(f"upstream merge: counting only ty errors new against main AND upstream {tag}")

    rc_main, err_main = _run_gate(_with(args, "--out-dir", str(out_dir / "vs-main")))
    up_args = _with(_with(_with(args, "--out-dir", str(out_dir / "vs-upstream")),
                          "--base-sha", upstream_sha), "--baseline-dir", None)
    rc_up, err_up = _run_gate(_with(up_args, "--base-ref", f"upstream {tag}"))
    for rc, label, err in ((rc_main, "main", err_main), (rc_up, tag, err_up)):
        if rc not in (0, 1):
            sys.stderr.write(err)
            print(f"ty gate failed closed: the run against {label} exited {rc}", file=sys.stderr)
            return rc or 2

    vs_main, vs_up = parse_blocking(err_main), parse_blocking(err_up)
    new = intersect(vs_main, vs_up)
    summary = [
        f"# 🔎 ty gate for an upstream merge: `{head_ref}`\n",
        f"New against main: {len(vs_main)}. New against upstream {tag}: {len(vs_up)}. "
        f"New against both (this merge's own): **{len(new)}**.\n",
    ]
    summary += [f"- `{p}:{n}` [{r}] {m}" for p, n, r, m in new[:50]]
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "summary.md").write_text("\n".join(summary) + "\n", encoding="utf-8")

    gha = os.environ.get("GITHUB_ACTIONS") == "true"
    for p, n, r, m in new:
        print(f"{p}:{n}: [{r}] {m}", file=sys.stderr)
        if gha:
            print(f"::error file={p},line={n},title=ty ({r})::{m}")
    if new:
        print(f"ty gate failed: {len(new)} new blocking type error(s) against both main and upstream "
              f"{tag}.", file=sys.stderr)
        return 1
    print(f"ty gate passed: 0 errors new against both main and upstream {tag} "
          f"({len(vs_main)} are upstream's, {len(vs_up)} were already on main).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
