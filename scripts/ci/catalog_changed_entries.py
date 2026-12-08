#!/usr/bin/env python3
"""List the catalog entry files a plugin-catalog PR adds or changes, for the pinned-source gate.

Runs on the ``pull_request`` merge commit: HEAD diffed against its first parent is exactly what
the PR would land. Anything else is refused rather than silently diffing a single commit.

Admission PRs must be data-only: the gate's own enforcement code (the workflow, the validator,
the composite actions, the built hermes) resolves from the PR checkout, so an entry PR that also
touches tooling could neuter the gate vetting it. Contributor email maps are data the gate never
executes; README/policy/CI PRs with no entry change skip this check.

Writes ``files`` (newline-separated entry paths, empty when none) to ``$GITHUB_OUTPUT``.
Exit 0 = listed, 1 = not a merge commit or a non-data path in an entry PR, other = git failed.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

_REMOVED_LIST = re.compile(r"/removed\.yaml$")
_DATA_PATHS = re.compile(r"^(plugin-catalog|contributors/emails)/")


_GIT_SECONDS = 900


def _git_lines(*args: str) -> list[str]:
    # git quotes unusual path bytes itself (core.quotePath), so its output is ASCII.
    out = subprocess.run(["git", *args], stdout=subprocess.PIPE, encoding="utf-8", check=True,
                         timeout=_GIT_SECONDS).stdout
    return out.rstrip("\n").split("\n") if out.strip("\n") else []


def changed_entries() -> list[str]:
    # Added + modified + renamed + typechanged entry files only; deletions and removed.yaml have
    # nothing to clone. A rename or file->symlink change that slipped past this list would skip
    # the supply-chain gate.
    changed = _git_lines("diff", "--name-only", "--diff-filter=AMRT", "HEAD^1", "HEAD",
                         "--", "plugin-catalog/*.yaml", "plugin-catalog/*.yml")
    return [path for path in changed if not _REMOVED_LIST.search(path)]


def non_data_paths() -> list[str]:
    return [path for path in _git_lines("diff", "--name-only", "HEAD^1", "HEAD")
            if not _DATA_PATHS.search(path)]


def _upstream_release_merge():
    """fork: ``(tag, commit)`` when HEAD merges a verified upstream release, else None.

    Loaded by path: this script runs under ``python3 -I``, which leaves its own folder off sys.path."""
    import importlib.util
    from pathlib import Path

    here = Path(__file__).resolve().parent
    spec = importlib.util.spec_from_file_location("_upstream_release_merge", here / "upstream_release_merge.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.merged_release(here.parents[1], "HEAD^1", "HEAD")


def _unlike_upstream(paths: list[str], upstream: str) -> list[str]:
    """fork: the entries whose content differs from the upstream release (upstream vetted the rest)."""
    return [p for p in paths if subprocess.run(["git", "diff", "--quiet", upstream, "HEAD", "--", p],
                                               timeout=_GIT_SECONDS, check=False).returncode != 0]


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description="List the catalog entries a PR changes.").parse_args(argv)
    merge = subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD^2"],
                           stdout=subprocess.DEVNULL, check=False, timeout=_GIT_SECONDS)
    if merge.returncode != 0:
        print("::error::expected the pull_request merge commit as HEAD")
        return 1
    try:
        changed = changed_entries()
        outside = non_data_paths() if changed else []
    except subprocess.CalledProcessError as exc:
        return exc.returncode
    # fork: an upstream release merge carries upstream's catalog entries AND its code, so the
    # data-only rule cannot hold for it. The entries upstream released were vetted by upstream's
    # own gate; every entry that differs from the release (a fork edit or conflict resolution)
    # is still validated below at its pinned sha. The release is verified against upstream's
    # repository, never taken from the PR (scripts/ci/upstream_release_merge.py).
    release = _upstream_release_merge() if outside else None
    if release is not None:
        tag, upstream = release
        changed = _unlike_upstream(changed, upstream)
        print(f"Upstream release merge ({tag} at {upstream[:12]}): the data-only rule does not apply; "
              "validating the catalog entries that differ from the release.")
        outside = []
    if outside:
        print("::error::catalog entry PRs may only touch plugin-catalog/** and "
              "contributors/emails/**, found:")
        # Filenames are PR-controlled; a newline in one could smuggle a workflow command into
        # the log.
        print(" ".join(outside))
        return 1

    listed = "\n".join(changed)
    print("Changed catalog entries:")
    print(listed or "<none>", flush=True)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8", newline="\n") as output:
        output.write(f"files<<__EOF__\n{listed}\n__EOF__\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
