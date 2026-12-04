"""Contract test: docker/cont-init.d/03-biglobster-config clones repos in FULL.

Sections 6 (per-profile repos.txt) and 6b (isolated BigLobster site checkouts)
used to clone with `--depth=1`. Cron jobs with a `workdir` run in an isolated
copy made by `git clone --local` (cron/fork_ext/isolated_checkout.py:233),
which is meant to hardlink objects and take seconds. Git refuses `--local` for
a shallow source ("warning: source repository is shallow, ignoring --local")
and copies every object instead — for the auditor's workspace/hermes-sandbox
that is ~955 MB / 735k objects, which regularly blew the 300 s clone timeout on
the loaded server. The run then aborted fail-closed and the GitHub auditor
skipped most PR reviews (8 aborted runs, 2026-12-03/04).

So both boot sections must clone full history and unshallow any existing
shallow checkout. Like tests/test_biglobster_site_checkouts.py, executing the
real cont-init script needs root + s6-setuidgid + git (none available in CI),
so we assert the section's invariants on the script text instead.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOT_SCRIPT = REPO_ROOT / "docker" / "cont-init.d" / "03-biglobster-config"


@pytest.fixture(scope="module")
def boot_text() -> str:
    if not BOOT_SCRIPT.exists():
        pytest.skip("docker/cont-init.d/03-biglobster-config not present")
    return BOOT_SCRIPT.read_text(encoding="utf-8")


def _section6(boot_text: str) -> str:
    """Section 6 only — stops before 6b so the site-checkout plumbing can't
    satisfy an assertion meant for the per-profile repo sync."""
    start = boot_text.index("--- 6:")
    end = boot_text.index("--- 6b:")
    return boot_text[start:end]


def _section6b(boot_text: str) -> str:
    start = boot_text.index("--- 6b:")
    end = boot_text.index("--- 7:")
    return boot_text[start:end]


SECTIONS = {"section 6": _section6, "section 6b": _section6b}


@pytest.mark.parametrize("name", list(SECTIONS))
def test_clones_are_not_shallow(boot_text: str, name: str) -> None:
    s = SECTIONS[name](boot_text)
    assert "--depth" not in s


@pytest.mark.parametrize("name", list(SECTIONS))
def test_existing_shallow_clone_is_unshallowed(boot_text: str, name: str) -> None:
    """A clone made before this fix must be repaired in place on the next boot,
    otherwise it keeps paying the full-object copy forever."""
    s = SECTIONS[name](boot_text)
    assert ".git/shallow" in s
    assert "--unshallow" in s


@pytest.mark.parametrize("name", list(SECTIONS))
def test_unshallow_is_bounded_and_non_fatal(boot_text: str, name: str) -> None:
    """The unshallow can take minutes on a big repo; it must be under a timeout
    and degrade to a warning so it can never abort container boot."""
    s = SECTIONS[name](boot_text)
    lines = s.splitlines()
    cmd = ""
    for i, ln in enumerate(lines):
        if "--unshallow" in ln:
            cmd = ln
            while cmd.rstrip().endswith("\\"):
                i += 1
                cmd = cmd.rstrip()[:-1] + " " + lines[i].strip()
            break
    assert cmd, f"{name} has no --unshallow command"
    assert "timeout" in cmd
    assert "|| echo" in cmd


@pytest.mark.parametrize("name", list(SECTIONS))
def test_clone_timeout_raised(boot_text: str, name: str) -> None:
    """A full clone is slower than a depth-1 clone, so the bound is 900 s."""
    s = SECTIONS[name](boot_text)
    assert "timeout 900 git clone" in s
