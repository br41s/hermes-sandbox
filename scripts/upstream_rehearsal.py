#!/usr/bin/env python3
"""fork: rehearse tonight's upstream merge, so each break is seen the day it lands.

WHY. The v1.0.3..v1.0.8 merge (PR 715) took 27 conflicted files and two new upstream lint
checks that refused fork code nobody had touched; every one of them had been sitting upstream
for days, unseen until the merge PR ran. ``upstream_drift.py`` says HOW FAR behind we are once
a week; this says WHAT WILL BREAK, every night, while the change that broke it is one day old
and its author's commit message still explains it.

WHAT IT DOES (``.github/workflows/upstream-rehearsal.yml`` drives it; nothing reaches ``main``):

  1. ``merge``  merges the target (upstream ``main`` by default, or a release tag) into fork
                ``main`` on a scratch branch. Conflicted paths are recorded, then the merge is
                redone keeping OUR side of each conflicting hunk (``-X ours``), so the tree can
                still be linted and tested: a conflict no longer hides every other break behind
                it. Fork/upstream name collisions (``check_fork_collisions.py``) are recorded too.
  2. ``lint``   runs every tree guard of ``scripts/check`` (the blocking lint lane), ruff and
                the fork's own guards (``FORK_GUARDS``: ``fork_private_seams.py`` names fork code
                that reaches an upstream private name the merge renamed or removed) on the
                merged tree, one at a time, so the report names the guard that failed.
  3. CI runs the full test suite on the merged tree in slices; ``failed-files`` reads each
     slice's log back into a list of failing test files.
  4. ``report`` compares tonight with the last message sent (a cached JSON) and writes the
                Telegram text. It asks for a message the first red night, then at most once a week
                and only when something NEW broke since that message (or the rehearsal itself
                failed), and at once when it is all green again. Upstream lands hundreds of commits
                a day, so "new tonight" is true nearly every night, and a daily message nobody acts
                on until the next merge gets muted. Every night's full list is in its run's summary.

Exit codes: 0 done (whatever the rehearsal found), 2 the step itself failed.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import upstream_default_changes
from upstream_drift import _is_release_tag, _version_key

UPSTREAM_REMOTE = "upstream"
MERGED_REF = "refs/rehearsal/merged"  # the workflow bundles and fetches this ref
# Checks of scripts/check that judge a diff against a base, not the tree. For a merge of a
# day of upstream they would judge upstream's own day, so the rehearsal leaves them to the
# merge PR (where upstream_merge.py excuses what is exactly upstream's).
_DIFF_CHECKS = {"blob-size", "ty", "health"}
_TAIL_LINES = 15
_GIT_TIMEOUT = 600   # a merge of a few thousand upstream commits takes ~10 s
_CHECK_TIMEOUT = 900  # one guard on the whole tree
_LIST_LIMIT = 25
REPEAT_NIGHTS = 7  # at most one message a week while the rehearsal stays red or keeps failing


def _git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO, text=True, encoding="utf-8", capture_output=True, check=check,
                          timeout=_GIT_TIMEOUT)


# ── target ──────────────────────────────────────────────────────────────────────────────────


def resolve_target(target: str, tags: list[str]) -> str:
    """The ref to merge for a target name: ``main`` (upstream's branch), ``release`` (its
    newest release tag) or one release tag spelled exactly. Anything else is refused: the name
    arrives from a manual dispatch and is passed to git."""
    if target == "main":
        return f"{UPSTREAM_REMOTE}/main"
    releases = sorted((t for t in tags if _is_release_tag(t)), key=_version_key)
    if target == "release":
        if not releases:
            raise ValueError("upstream has no release tag")
        return releases[-1]
    if _is_release_tag(target) and target in releases:
        return target
    raise ValueError(f"unknown target {target!r}: use main, release or an upstream release tag")


# ── merge ───────────────────────────────────────────────────────────────────────────────────


def _unmerged() -> list[str]:
    out = _git("diff", "--name-only", "--diff-filter=U").stdout
    return sorted({line for line in out.splitlines() if line})


def _keep_ours(paths: list[str]) -> None:
    """Settle what ``-X ours`` cannot (modify/delete, add/add of whole files): keep our file
    when we have one, else take the deletion."""
    for path in paths:
        if _git("checkout", "--ours", "--", path, check=False).returncode == 0:
            _git("add", "--", path)
        else:
            _git("rm", "-q", "--cached", "--ignore-unmatch", "--", path)
            (REPO / path).unlink(missing_ok=True)


def _relock() -> str:
    """Regenerate uv.lock for the merged pyproject.toml, as the real merge does: a lock merged by
    hunks matches neither side, and every test job refuses to install from it. Returns why it
    could not, or ""."""
    if not (REPO / "uv.lock").is_file():
        return ""
    try:
        for _ in range(3):  # it resolves against PyPI
            proc = subprocess.run(["uv", "lock"], cwd=REPO, text=True, encoding="utf-8",
                                  capture_output=True, check=False, timeout=_GIT_TIMEOUT)
            if proc.returncode == 0:
                _git("add", "--", "uv.lock")
                return ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)[:500]
    return f"uv lock exit {proc.returncode}: {proc.stderr.strip()[-500:] or '(no output)'}"


def _fork_added(base: str, head: str) -> list[str]:
    out = _git("diff", "--name-only", "--diff-filter=A", base, head).stdout
    return sorted(line for line in out.splitlines() if line)


def _collisions(ref: str) -> list[str]:
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "check_fork_collisions.py"), "--ref", ref],
                          cwd=REPO, text=True, encoding="utf-8", capture_output=True, check=False,
                          timeout=_GIT_TIMEOUT)
    if proc.returncode == 0:
        return []
    if proc.returncode == 1:
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()][:_LIST_LIMIT]
    return [f"(collision check could not run: exit {proc.returncode})"]


def merge(target: str, label: str) -> dict:
    fork_sha = _git("rev-parse", "HEAD").stdout.strip()
    target_sha = _git("rev-parse", f"{target}^{{commit}}").stdout.strip()
    merge_base = _git("merge-base", "HEAD", target_sha).stdout.strip()
    message = f"Rehearsal: merge upstream {label} ({target_sha[:11]}) into fork main ({fork_sha[:11]})"
    state = {
        "target": label,
        "target_sha": target_sha,
        "fork_sha": fork_sha,
        "merge_base": merge_base,
        "upstream_commits": int(_git("rev-list", "--count", f"{merge_base}..{target_sha}").stdout.strip() or 0),
        "conflicts": [],
        "merged_sha": "",
        "up_to_date": False,
    }
    if merge_base == target_sha:
        state["up_to_date"] = True
        return state
    # Fork-added test files, to tell a fork test that broke from an upstream one.
    state["fork_tests"] = [p for p in _fork_added(merge_base, fork_sha) if p.startswith("tests/")]
    first = _git("merge", "--no-ff", "--no-edit", "-m", message, target_sha, check=False)
    if first.returncode != 0:
        state["conflicts"] = _unmerged()
        if not state["conflicts"]:
            raise RuntimeError(f"git merge failed without conflicts:\n{first.stderr[-2000:]}")
        _git("merge", "--abort")
        second = _git("merge", "--no-ff", "--no-edit", "-X", "ours", "-m", message, target_sha, check=False)
        if second.returncode != 0:
            _keep_ours(_unmerged())
            _git("commit", "--no-edit", "-q")
    state["lock_error"] = _relock()
    # One commit on top of fork main, so a bundle of it needs only fork main to unpack: the test
    # jobs get the tree that way, because GITHUB_TOKEN may not push a branch whose history
    # touches .github/workflows, and upstream's nearly always does.
    state["merged_sha"] = _git("commit-tree", _git("write-tree").stdout.strip(), "-p", fork_sha, "-m", message).stdout.strip()
    _git("update-ref", MERGED_REF, state["merged_sha"])
    state["collisions"] = _collisions(target_sha)
    state["defaults"] = _default_changes(fork_sha, target_sha)
    return state


def _default_changes(fork_sha: str, target_sha: str) -> list[str]:
    """Config defaults upstream changed since the release fork main is on. A list of lines; one
    line saying why when the comparison could not run."""
    try:
        recorded = _git("show", f"{fork_sha}:UPSTREAM_VERSION").stdout.strip()
        rows = upstream_default_changes.changes(upstream_default_changes.defaults_at(recorded),
                                                upstream_default_changes.defaults_at(target_sha),
                                                upstream_default_changes.pinned_keys())
    except (RuntimeError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        return [f"(could not compare defaults: {str(exc).splitlines()[0][:200]})"]
    return [upstream_default_changes.describe(r) for r in rows if r["key"] != "_config_version"]


# ── lint ────────────────────────────────────────────────────────────────────────────────────


def tree_checks(check_script: Path) -> list[str]:
    """The tree-judging checks the merged tree's own scripts/check knows, in its order."""
    import runpy

    names = runpy.run_path(str(check_script), run_name="scripts_check")["_CHECKS"]
    return [n for n in names if n not in _DIFF_CHECKS]


# Fork guards that are not in upstream's scripts/check (adding them there would patch an upstream
# file): name -> the script, run from the tree's root. A tree without the script skips it.
UPSTREAM_URL = "https://github.com/NousResearch/hermes-agent.git"
FORK_GUARDS = {"fork-private-seams": "scripts/fork_private_seams.py"}


def _run_one(root: Path, name: str, cmd: list[str]) -> tuple[bool, list[str]]:
    try:
        proc = subprocess.run(cmd, cwd=root, text=True, encoding="utf-8", capture_output=True,
                              check=False, timeout=_CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, [f"{name}: did not finish in {_CHECK_TIMEOUT}s"]
    lines = [ln.rstrip() for ln in (proc.stdout + proc.stderr).splitlines() if ln.strip()]
    return proc.returncode == 0, lines


def _run_checks(root: Path, names: list[str]) -> dict[str, tuple[bool, list[str]]]:
    out = {name: _run_one(root, name, [sys.executable, "scripts/check", "--only", name])
           for name in names}
    for name, script in FORK_GUARDS.items():
        if (root / script).is_file():
            out[name] = _run_one(root, name, [sys.executable, script])
    return out


def ensure_upstream_tag(root: Path) -> None:
    """fork_private_seams.py judges which files are ours by the release in UPSTREAM_VERSION; a
    shallow checkout has no tags, and the fork does not carry upstream's, so fetch that one from
    upstream (public, no credential)."""
    try:
        tag = (root / "UPSTREAM_VERSION").read_text(encoding="utf-8-sig").strip()
    except OSError:
        return
    if not tag or subprocess.run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"],
                                 cwd=root, capture_output=True, check=False,
                                 timeout=_CHECK_TIMEOUT).returncode == 0:
        return
    subprocess.run(["git", "fetch", "--quiet", "--no-tags", "--depth=1", UPSTREAM_URL,
                    f"+refs/tags/{tag}:refs/tags/{tag}"], cwd=root, capture_output=True,
                   check=False, timeout=_CHECK_TIMEOUT)


_LINE_NO = re.compile(r":\d+(?::\d+)?\b|\b\d+ (?:violation|literal|error|finding)s?\b")


def _finding_key(line: str) -> str:
    """A finding line with its line numbers and counts blanked, so the same finding a few
    lines lower after the merge is not new."""
    return _LINE_NO.sub("#", line)


def new_findings(merged: list[str], main: list[str]) -> list[str]:
    seen = {_finding_key(ln) for ln in main}
    return [ln for ln in merged if _finding_key(ln) not in seen]


def lint(baseline: Path | None = None) -> dict:
    """Run the tree checks on the merged tree and, when given, on fork main's tree. A check
    that already fails on main (fork CI does not run every guard scripts/check knows) is
    reported only for the findings the merge adds."""
    names = tree_checks(REPO / "scripts" / "check")
    ensure_upstream_tag(REPO)
    merged = _run_checks(REPO, names)
    main = _run_checks(baseline, names) if baseline is not None else {}
    results: dict[str, dict] = {}
    for name, (ok, lines) in merged.items():
        main_ok, main_lines = main.get(name, (True, []))
        added = lines if main_ok else new_findings(lines, main_lines)
        results[name] = {
            "ok": ok or (not main_ok and not added),
            "fails_on_main": not main_ok,
            "tail": added[-_TAIL_LINES:] if not ok else [],
        }
    return {"checks": results}


# ── test logs ───────────────────────────────────────────────────────────────────────────────

# run_tests_parallel.py's failure report: a "=== N files <cause> ===" header, then one
# "  tests/path.py  (detail)" line per file. The header for crashes, collection errors, test
# failures, ERRORs and non-zero exits all start with "=== <n> file".
_BUCKET = re.compile(r"^=== \d+ files? (?!passed)")
_FILE_LINE = re.compile(r"^  (tests/\S+\.py)\b")


def failed_files(text: str) -> list[str]:
    found: list[str] = []
    in_bucket = False
    for line in text.splitlines():
        if line.startswith("==="):
            in_bucket = bool(_BUCKET.match(line)) and "FLAKY" not in line
            continue
        if in_bucket and (m := _FILE_LINE.match(line)):
            found.append(m.group(1))
        elif in_bucket and not line.startswith("  "):
            in_bucket = False
    return sorted(set(found))


# ── report ──────────────────────────────────────────────────────────────────────────────────


def _problems(state: dict, lint_result: dict | None, failed: list[str] | None) -> dict[str, list[str]]:
    checks = (lint_result or {}).get("checks", {})
    return {
        "conflicts": list(state.get("conflicts", [])),
        "collisions": list(state.get("collisions", [])),
        "lint": sorted(n for n, r in checks.items() if not r.get("ok")),
        "tests": sorted(failed or []),
        "defaults": list(state.get("defaults", [])),
    }


def _bullets(items: list[str], new: set[str], fork: set[str] | None = None) -> list[str]:
    lines = []
    for item in items[:_LIST_LIMIT]:
        tags = []
        if item in new:
            tags.append("NEW")
        if fork is not None:
            tags.append("fork test" if item in fork else "upstream test")
        lines.append(f"  • {item}" + (f"  [{', '.join(tags)}]" if tags else ""))
    if len(items) > _LIST_LIMIT:
        lines.append(f"  … and {len(items) - _LIST_LIMIT} more (see the run)")
    return lines


def report(state: dict | None, lint_result: dict | None, failed: list[str] | None,
           previous: dict | None, tests_ran: bool) -> tuple[str, bool, dict]:
    """(message, send it?, the state to remember for tomorrow)."""
    if not state or not state.get("target_sha"):
        # Sent the first night and then weekly: the same line every night is noise, and never
        # again would hide a rehearsal that has stopped working.
        nights = int((previous or {}).get("failed_nights", 0)) + 1
        since = "" if nights == 1 else f" {nights} nights in a row."
        return ("❌ Upstream rehearsal FAILED: the merge step did not finish — the check itself, "
                f"not upstream.{since}", nights % REPEAT_NIGHTS == 1,
                {**(previous or {}), "failed_nights": nights})
    label = f"upstream {state['target']} ({state['target_sha'][:11]})"
    if state.get("up_to_date"):
        return (f"✅ Upstream rehearsal: fork main already contains {label}.", False,
                {"problems": {}, "broken": False})
    problems = _problems(state, lint_result, failed)
    broken_steps = []
    if lint_result is None:
        broken_steps.append("lint")
    if not tests_ran:
        broken_steps.append("tests")
    unknown = {"tests"} if not tests_ran else set()
    if lint_result is None:
        unknown.add("lint")
    prev = (previous or {}).get("problems", {})
    new = {k: set(v) - set(prev.get(k, [])) for k, v in problems.items()}
    # A changed default is news, not a break: it is reported when new but never turns the run red.
    red = any(v for k, v in problems.items() if k != "defaults")
    was_red = bool(previous) and ((previous or {}).get("red", False)
                                   or any(v for k, v in prev.items() if k != "defaults")
                                   or bool((previous or {}).get("broken")))

    lines = [f"{'🔴' if red else '✅'} Upstream rehearsal: fork main + {label}, "
             f"{state.get('upstream_commits', 0)} upstream commits since the last merge."]
    if broken_steps:
        lines.append(f"❌ Could not run: {', '.join(broken_steps)} (see the run); "
                     "the list below is incomplete.")
    if state.get("lock_error"):
        lines.append(f"uv.lock could not be regenerated, so no test could install: {state['lock_error']}")
    if problems["conflicts"]:
        lines.append(f"\nConflicts ({len(problems['conflicts'])}; linted and tested with our side kept):")
        lines += _bullets(problems["conflicts"], new["conflicts"])
    if problems["collisions"]:
        lines.append(f"\nName collisions with upstream ({len(problems['collisions'])}):")
        lines += _bullets(problems["collisions"], new["collisions"])
    if problems["lint"]:
        lines.append(f"\nLint checks failing ({len(problems['lint'])}):")
        lines += _bullets(problems["lint"], new["lint"])
        for name in problems["lint"]:
            if name in new["lint"]:
                tail = (lint_result or {}).get("checks", {}).get(name, {}).get("tail", [])
                lines += [f"    {name}: {t}" for t in tail[-5:]]
    if problems["tests"]:
        lines.append(f"\nTest files failing ({len(problems['tests'])}):")
        lines += _bullets(problems["tests"], new["tests"], set(state.get("fork_tests", [])))
    if problems["defaults"]:
        on = sum(1 for d in problems["defaults"] if d.startswith("ON "))
        lines.append(f"\nConfig defaults upstream changed ({len(problems['defaults'])}, {on} turn something on;"
                     " check each against production):")
        lines += _bullets(problems["defaults"], new["defaults"])
    if not red and not broken_steps:
        lines.append("Merges clean, lints and the full suite pass: merging now would be routine.")
    bad = red or bool(broken_steps)
    nights = int((previous or {}).get("nights_since_sent", REPEAT_NIGHTS - 1)) + 1
    due = not was_red or nights >= REPEAT_NIGHTS
    send = (was_red or any(new.values())) if not bad else due and (bool(broken_steps) or any(new.values()))
    # "New" is counted from the last message, so what a quiet night found is still new in the next one.
    told = problems if send or not bad else {
        k: v if k in unknown else [p for p in v if p in problems[k]] for k, v in prev.items()}
    remember = {"problems": told, "broken": bool(broken_steps), "red": bad,
                "nights_since_sent": 0 if send else nights}
    return "\n".join(lines), send, remember


# ── CLI ─────────────────────────────────────────────────────────────────────────────────────


def _load(path: str | None):
    if not path:
        return None
    p = Path(path)
    if not p.is_file() or not p.stat().st_size:
        return None
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _cmd_resolve_target(args: argparse.Namespace) -> None:
    print(resolve_target(args.target, _git("tag", "--list").stdout.split()))


def _cmd_merge(args: argparse.Namespace) -> None:
    label = args.target.removeprefix(f"{UPSTREAM_REMOTE}/")
    state = merge(resolve_target(args.target, _git("tag", "--list").stdout.split()), label)
    Path(args.out).write_text(json.dumps(state, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in state.items() if k != "fork_tests"}, indent=1))


def _cmd_lint(args: argparse.Namespace) -> None:
    result = lint(Path(args.baseline) if args.baseline else None)
    Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    for name, r_ in result["checks"].items():
        note = " (also fails on main)" if r_["fails_on_main"] else ""
        print(f"{'ok  ' if r_['ok'] else 'FAIL'} {name}{note}")


def _cmd_failed_files(args: argparse.Namespace) -> None:
    text = "\n".join(Path(p).read_text(encoding="utf-8-sig", errors="replace") for p in args.logs)
    print("\n".join(failed_files(text)))


def _cmd_report(args: argparse.Namespace) -> None:
    failed: list[str] = []
    for p in args.failed:
        failed += [ln.strip() for ln in Path(p).read_text(encoding="utf-8-sig").splitlines() if ln.strip()]
    text, send, remember = report(_load(args.state), _load(args.lint), failed,
                                  _load(args.previous), args.tests_ran)
    Path(args.out).write_text(text + "\n", encoding="utf-8")
    Path(args.remember).write_text(json.dumps(remember, indent=1), encoding="utf-8")
    print(text)
    print(f"send={'true' if send else 'false'}")


_COMMANDS = {
    "resolve-target": _cmd_resolve_target,
    "merge": _cmd_merge,
    "lint": _cmd_lint,
    "failed-files": _cmd_failed_files,
    "report": _cmd_report,
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("resolve-target", help="print the git ref for a target name")
    t.add_argument("target")
    m = sub.add_parser("merge", help="merge the target into HEAD and write the state JSON")
    m.add_argument("--target", required=True)
    m.add_argument("--out", required=True)
    lt = sub.add_parser("lint", help="run the tree lint checks and write their results")
    lt.add_argument("--out", required=True)
    lt.add_argument("--baseline", help="a checkout of fork main to tell old failures from new")
    f = sub.add_parser("failed-files", help="list the failing test files of run_tests logs")
    f.add_argument("logs", nargs="+")
    r = sub.add_parser("report", help="write the message and tomorrow's state")
    r.add_argument("--state")
    r.add_argument("--lint")
    r.add_argument("--failed", nargs="*", default=[])
    r.add_argument("--tests-ran", action="store_true")
    r.add_argument("--previous")
    r.add_argument("--out", required=True)
    r.add_argument("--remember", required=True)
    args = ap.parse_args(argv)

    try:
        _COMMANDS[args.cmd](args)
    except (ValueError, RuntimeError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        detail = getattr(exc, "stderr", "") or ""
        print(f"upstream-rehearsal {args.cmd}: {exc}\n{detail}"[:3000], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
