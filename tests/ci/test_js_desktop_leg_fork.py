"""Fork: the apps/desktop checks run only on a PR that touches the desktop tree.

The fork ships no desktop app. ``ci.yml`` passes ``desktop: true`` to ``js-tests.yml`` only for a
pull request whose changes ``scripts/ci/classify_changes.py`` marks ``desktop``; otherwise the
workflow names ``apps/desktop`` in ``HERMES_CI_SKIP_WORKSPACES`` and ``run-workspace-checks.mjs``
leaves its units out. Upstream v0.23.x had made the input a no-op, so every frontend PR paid the
~8 min desktop suite and its flakes.
"""

import os
import subprocess
from pathlib import Path

import pytest
import hermes_yaml as yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "run-workspace-checks.mjs"


def _workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def test_ci_passes_desktop_only_for_a_pr_that_touches_it():
    js = _workflow("ci.yml")["jobs"]["js-tests"]
    assert js["uses"] == "./.github/workflows/js-tests.yml"
    flag = js["with"]["desktop"]
    assert "event_name == 'pull_request'" in flag and "outputs.desktop == 'true'" in flag


def test_js_tests_skips_the_desktop_workspace_when_not_asked():
    wf = _workflow("js-tests.yml")
    on = wf.get("on") or wf.get(True)
    assert on["workflow_call"]["inputs"]["desktop"]["default"] is True  # other callers keep every check
    steps = wf["jobs"]["check"]["steps"]
    run_all = next(s for s in steps if "check-js-ci" in str(s.get("run", "")))
    assert run_all["env"]["HERMES_CI_SKIP_WORKSPACES"] == "${{ !inputs.desktop && 'apps/desktop' || '' }}"


_NODE = os.name != "nt" and subprocess.run(["node", "--version"], capture_output=True, check=False).returncode == 0


def _list_units(tmp_path: Path, skip: str) -> list[str]:
    """Run the real script with ``--list`` against a fake ``pnpm`` listing two workspaces."""
    import json

    for name, scripts in (("apps/desktop", {"check:lint": "x", "check:test:ui": "x"}), ("web", {"check": "x"})):
        pkg = tmp_path / name
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": name, "scripts": scripts}), encoding="utf-8")
    listing = json.dumps([{"path": str(tmp_path)}, {"path": str(tmp_path / "apps/desktop")},
                          {"path": str(tmp_path / "web")}])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "pnpm"
    fake.write_text(f"#!/bin/sh\ncat <<'JSON'\n{listing}\nJSON\n", encoding="utf-8")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HERMES_CI_SKIP_WORKSPACES": skip}
    env.pop("GITHUB_ACTIONS", None)
    out = subprocess.run(["node", str(SCRIPT), "--list"], cwd=tmp_path, env=env, capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=60)
    return out.stdout.split("\n")[:-1]


@pytest.mark.skipif(not _NODE, reason="node not installed")
def test_the_runner_drops_a_skipped_workspace(tmp_path):
    assert _list_units(tmp_path, "apps/desktop") == ["web :: check"]


@pytest.mark.skipif(not _NODE, reason="node not installed")
def test_the_runner_keeps_every_workspace_by_default(tmp_path):
    assert sorted(_list_units(tmp_path, "")) == [
        "apps/desktop :: check:lint", "apps/desktop :: check:test:ui", "web :: check"]
