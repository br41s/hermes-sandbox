#!/usr/bin/env python3
"""fork: list where OUR code reaches into upstream's private names, and refuse new ones.

WHY. An upstream merge breaks fork code in two ways. A conflict, which git shows. Or a silent
one: our own file (no conflict possible) imports ``cron.jobs._jobs_lock`` or reads
``agent._api_max_retries``, and upstream renames or drops it, because a leading underscore is
upstream telling its own contributors they may. The v1.0.8 merge met both kinds; upstream's
shims / backend-imports guards now catch the state.db family, and this catches the rest.

WHAT COUNTS. In every fork-owned Python file (absent from the upstream release in
``UPSTREAM_VERSION``; tests excluded), a private name (``_x``, not dunder) of an upstream
module, reached by ``from m import _x``, ``m._x`` on an imported module, or ``<agent>._x`` on a
variable named ``agent``. Upstream modules are the ones the release ships.

MODES.
  --check   (default) fail on a seam that is not in ``scripts/fork_private_seams.json``, and on
            a baselined seam whose name no longer exists in the upstream module of this tree:
            that is the silent break, named the night the rehearsal merges it.
  --update  rewrite the baseline to the current seams (an intended new seam: say why in the PR).
  --report  print every seam by file.

The baseline is a burn-down list: replace a seam with a public API when one exists, or ask
upstream for one, and drop its line. Exit codes: 0 clean, 1 findings, 2 could not run.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BASELINE = REPO / "scripts" / "fork_private_seams.json"
_AGENT_NAMES = {"agent", "parent_agent", "_agent"}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, text=True, encoding="utf-8", capture_output=True,
                          check=True, timeout=120).stdout


def upstream_ref() -> str:
    tag = (REPO / "UPSTREAM_VERSION").read_text(encoding="utf-8-sig").strip()
    if not tag:
        raise RuntimeError("UPSTREAM_VERSION is empty")
    return tag


def upstream_files(ref: str) -> set[str]:
    try:
        return set(_git("ls-tree", "-r", "--name-only", ref).split())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"cannot read {ref}; fetch it first: git fetch upstream tag {ref} --no-tags") from exc


def fork_files(upstream: set[str]) -> list[str]:
    tracked = _git("ls-files", "*.py").split()
    return sorted(p for p in tracked if p not in upstream and not p.startswith("tests/")
                  and "/tests/" not in p)


def _module_file(module: str, files: set[str]) -> str | None:
    base = module.replace(".", "/")
    for candidate in (f"{base}.py", f"{base}/__init__.py"):
        if candidate in files:
            return candidate
    return None


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def seams_in(source: str, upstream: set[str]) -> set[str]:
    """The private upstream names one fork file reaches, as ``module._name`` or ``agent._attr``."""
    tree = ast.parse(source)
    alias: dict[str, str] = {}
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if _module_file(a.name, upstream):
                    alias[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for a in node.names:
                full = f"{node.module}.{a.name}"
                if _module_file(full, upstream):
                    alias[a.asname or a.name] = full
                elif _private(a.name) and _module_file(node.module, upstream):
                    found.add(full)
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and _private(node.attr)):
            continue
        parts: list[str] = []
        value = node.value
        while isinstance(value, ast.Attribute):
            parts.append(value.attr)
            value = value.value
        if not isinstance(value, ast.Name):
            continue
        if value.id in _AGENT_NAMES and not parts:
            found.add(f"agent.{node.attr}")
        elif value.id in alias:
            module = ".".join([alias[value.id], *reversed(parts)])
            if _module_file(module, upstream):
                found.add(f"{module}.{node.attr}")
    return found


def current_seams(upstream: set[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for rel in fork_files(upstream):
        try:
            source = (REPO / rel).read_text(encoding="utf-8-sig")
            names = seams_in(source, upstream)
        except (OSError, SyntaxError, ValueError):
            continue
        if names:
            out[rel] = sorted(names)
    return out


def defined_names(module_source: str) -> set[str]:
    """Names a module binds at top level (defs, classes, assignments, imports)."""
    names: set[str] = set()
    for node in ast.parse(module_source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                for sub in ast.walk(t):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.If, ast.Try)):
            names.update(_nested_names(node))
    return names


def _nested_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(sub.name)
        elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
            names.add(sub.id)
        elif isinstance(sub, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in sub.names)
    return names


def gone(seams: dict[str, list[str]]) -> list[str]:
    """Baselined module seams whose name this tree's upstream module no longer binds. Agent
    attributes are runtime state and cannot be judged statically; tests cover those."""
    tracked = set(_git("ls-files", "*.py").split())
    missing: list[str] = []
    cache: dict[str | None, set[str] | None] = {}
    for rel, names in sorted(seams.items()):
        for full in names:
            if full.startswith("agent."):
                continue
            module, _, name = full.rpartition(".")
            path = _module_file(module, tracked)
            if path not in cache:
                try:
                    cache[path] = defined_names((REPO / path).read_text(encoding="utf-8-sig")) if path else None
                except (OSError, SyntaxError, ValueError):
                    cache[path] = None
            bound = cache[path]
            if bound is None or name not in bound:
                missing.append(f"{rel}: {full} no longer exists upstream")
    return missing


def compare(current: dict[str, list[str]], baseline: dict[str, list[str]]) -> list[str]:
    new: list[str] = []
    for rel, names in sorted(current.items()):
        known = set(baseline.get(rel, []))
        new += [f"{rel}: {n}" for n in names if n not in known]
    return new


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--update", action="store_true")
    mode.add_argument("--report", action="store_true")
    ap.add_argument("--upstream-ref", help="upstream release to judge ownership by (default: UPSTREAM_VERSION)")
    args = ap.parse_args(argv)
    try:
        upstream = upstream_files(args.upstream_ref or upstream_ref())
        current = current_seams(upstream)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"fork-private-seams: {exc}", file=sys.stderr)
        return 2
    if args.update:
        BASELINE.write_text(json.dumps(current, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"recorded {sum(map(len, current.values()))} seams in {len(current)} files")
        return 0
    if args.report:
        by_module: dict[str, int] = defaultdict(int)
        for rel, names in current.items():
            print(rel)
            for n in names:
                print(f"    {n}")
                by_module[n.rpartition(".")[0]] += 1
        print(f"\n{sum(by_module.values())} seams in {len(current)} files")
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8-sig")) if BASELINE.is_file() else {}
    problems = []
    if new := compare(current, baseline):
        problems.append("New reach into upstream private names (use a public API, or run "
                        "scripts/fork_private_seams.py --update and say why in the PR):")
        problems += [f"  {line}" for line in new]
    if missing := gone(baseline):
        problems.append("Fork code reaches upstream names that are gone (an upstream merge "
                        "renamed or removed them):")
        problems += [f"  {line}" for line in missing]
    if problems:
        print("\n".join(problems))
        return 1
    print(f"ok: {sum(map(len, baseline.values()))} known seams, none new, none gone")
    return 0


if __name__ == "__main__":
    sys.exit(main())
