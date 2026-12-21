#!/usr/bin/env python3
"""fork: list the config defaults upstream changed between two of its revisions.

WHY. v1.0.8 turned ``plugins.auto_apply`` on: every day the production gateway would apply
plugin updates on its own. Nothing failed, no test broke and git raised no conflict; it was
found by reading commit subjects during the merge. A default that changes is invisible to
every other check, so this one reads ``DEFAULT_CONFIG`` itself.

HOW. Each revision's ``hermes_cli/`` is exported with ``git archive`` into a scratch directory
and ``hermes_cli.config_defaults`` is imported there in an isolated child interpreter (it is a
pure-data leaf module: stdlib only). The two trees are flattened to dotted keys and compared.
A change that turns something ON (a false/zero/empty/off value becoming a true/non-zero one,
or a new key that defaults on) is listed first. A key the fork pins in
``hermes_cli/fork_ext/config_pins.py`` says so: upstream's default does not reach production.

    python3 scripts/upstream_default_changes.py v1.0.3 v1.0.8
    python3 scripts/upstream_default_changes.py --json v1.0.8 upstream/main

The nightly rehearsal (``scripts/upstream_rehearsal.py``) runs it from the release in
``UPSTREAM_VERSION`` to the target, and the weekly merge PR lists its output.
Exit codes: 0 compared (with or without changes), 2 could not compare.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_TIMEOUT = 120
_OFF = (False, 0, 0.0, "", None, "off", "manual", "never", "disabled", "none", [], {})
_DUMP = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
         "from hermes_cli.config_defaults import DEFAULT_CONFIG; "
         "print(json.dumps(DEFAULT_CONFIG, default=repr, sort_keys=True))")


def _git(*args: str, binary: bool = False):
    proc = subprocess.run(["git", *args], cwd=REPO, capture_output=True, check=True, timeout=_TIMEOUT)
    return proc.stdout if binary else proc.stdout.decode("utf-8")


def defaults_at(ref: str) -> dict:
    """``DEFAULT_CONFIG`` as upstream's code at ``ref`` builds it."""
    archive = _git("archive", "--format=tar", ref, "hermes_cli", binary=True)
    with tempfile.TemporaryDirectory(prefix="defaults-") as tmp:
        with tarfile.open(fileobj=BytesIO(archive)) as tar:
            tar.extractall(tmp, filter="data")
        argv = [sys.executable, "-I", "-c", _DUMP, tmp]
        proc = subprocess.run(argv, cwd=tmp, capture_output=True, text=True, encoding="utf-8", check=False,
                              timeout=_TIMEOUT)
    if proc.returncode != 0:
        raise RuntimeError(f"cannot load DEFAULT_CONFIG at {ref}:\n{proc.stderr[-1500:]}")
    return json.loads(proc.stdout)


def flatten(tree: dict, prefix: str = "") -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in tree.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            out.update(flatten(value, f"{path}."))
        else:
            out[path] = value
    return out


def _is_off(value: object) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {v for v in _OFF if isinstance(v, str)}
    return any(value == v and type(value) is type(v) for v in _OFF) or value is None


def turned_on(old: object, new: object) -> bool:
    return _is_off(old) and not _is_off(new)


def pinned_keys() -> set[str]:
    """Dotted keys the fork pins on every profile, from the fork's own config_pins module."""
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
            "from hermes_cli.fork_ext import config_pins as c; "
            "keys = list(c.OVERRIDES) + list(getattr(c, 'PIN_IF_MISSING', {})); "
            "print(json.dumps(['.'.join(k) for k in keys]))")
    argv = [sys.executable, "-I", "-c", code, str(REPO)]
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", check=False,
                          timeout=_TIMEOUT)
    return set(json.loads(proc.stdout)) if proc.returncode == 0 else set()


def changes(old: dict, new: dict, pinned: set[str]) -> list[dict]:
    """One row per changed key, the ones that turn something on first."""
    a, b = flatten(old), flatten(new)
    rows = []
    for key in sorted(a.keys() | b.keys()):
        if key in a and key in b and a[key] == b[key]:
            continue
        kind = "added" if key not in a else "removed" if key not in b else "changed"
        before, after = a.get(key), b.get(key)
        on = kind != "removed" and turned_on(before, after)
        rows.append({"key": key, "kind": kind, "before": before, "after": after, "turned_on": on,
                     "pinned": any(key == p or key.startswith(f"{p}.") for p in pinned)})
    rows.sort(key=lambda r: (not r["turned_on"], r["kind"] != "changed", r["key"]))
    return rows


def describe(row: dict) -> str:
    def show(v: object) -> str:
        text = json.dumps(v, ensure_ascii=False)
        return text if len(text) <= 60 else text[:57] + "…"

    if row["kind"] == "added":
        text = f"{row['key']}: new, defaults to {show(row['after'])}"
    elif row["kind"] == "removed":
        text = f"{row['key']}: removed (was {show(row['before'])})"
    else:
        text = f"{row['key']}: {show(row['before'])} → {show(row['after'])}"
    if row["turned_on"]:
        text = "ON " + text
    if row["pinned"]:
        text += " (pinned by the fork)"
    return text


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("old", help="the upstream revision we are on (a release tag)")
    ap.add_argument("new", help="the upstream revision to compare with")
    ap.add_argument("--json", action="store_true", help="print the rows as JSON")
    args = ap.parse_args(argv)
    try:
        rows = changes(defaults_at(args.old), defaults_at(args.new), pinned_keys())
    except (RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
        print(f"upstream-default-changes: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1, default=repr))
    elif not rows:
        print(f"No config default changed between {args.old} and {args.new}.")
    else:
        on = sum(r["turned_on"] for r in rows)
        print(f"{len(rows)} config defaults changed between {args.old} and {args.new}; {on} turn something on:")
        for row in rows:
            print(f"  {describe(row)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
