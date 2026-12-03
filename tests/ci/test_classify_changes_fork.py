"""Fork lanes of scripts/ci/classify_changes.py.

The fork keeps its own ``ci.yml`` orchestrator, which reads three lanes that
upstream's ``ci.yaml`` does not: ``desktop`` (the ~20-minute apps/desktop leg,
run only when a PR touches it), ``mcp_catalog`` and ``ci_review`` (the
``ci-reviewed`` label gate on CI-sensitive files). The WhatsApp lead bot is
also a frontend path here, so a bot-only PR runs its JS job.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "classify_changes.py"
_spec = importlib.util.spec_from_file_location("classify_changes_fork", _PATH)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
classify = _mod.classify
ci_review_files = _mod.ci_review_files


def _fork(files: list[str]) -> dict[str, bool]:
    lanes = classify(files)
    return {k: lanes[k] for k in ("desktop", "mcp_catalog", "ci_review")}


@pytest.mark.parametrize("files,desktop,mcp_catalog,ci_review", [
    (["apps/desktop/src/app.tsx"], True, False, False),
    (["apps/shared/src/x.ts"], True, False, False),
    (["pnpm-lock.yaml"], True, False, False),
    (["web/src/pages/CronPage.tsx"], False, False, False),
    (["ui-tui/src/entry.ts"], False, False, False),
    (["gateway/run.py"], False, False, False),
    (["optional-mcps/foo/manifest.yaml"], False, True, False),
    (["hermes_cli/mcp_catalog.py"], False, True, False),
    (["apps/desktop/eslint.config.mjs"], True, False, True),
    (["eslint.config.shared.mjs"], False, False, True),
    (["web/eslint.config.js"], False, False, True),
    ([".prettierrc"], False, False, True),
    ([".github/supply-chain-reviewed.txt"], True, False, True),
    ([".github/workflows/tests.yml"], True, False, True),
    ([], True, False, True),
])
def test_fork_lanes(files, desktop, mcp_catalog, ci_review):
    assert _fork(files) == {"desktop": desktop, "mcp_catalog": mcp_catalog, "ci_review": ci_review}


@pytest.mark.parametrize("path", [
    "scripts/whatsapp-lead-bot/src/assistant.js",
    "scripts/whatsapp-lead-bot/package-lock.json",
])
def test_whatsapp_lead_bot_runs_the_frontend_lane(path):
    assert classify([path])["frontend"]


def test_ci_review_files_returns_only_sensitive_paths_sorted_and_unique():
    assert ci_review_files([
        "apps/desktop/src/app.tsx",
        ".github/workflows/ci.yml",
        "apps/desktop/eslint.config.mjs",
        ".github/workflows/ci.yml",
    ]) == [
        ".github/workflows/ci.yml",
        "apps/desktop/eslint.config.mjs",
    ]


def test_main_emits_the_ci_review_files_output(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(_mod.sys, "stdin", __import__("io").StringIO("web/eslint.config.js\n"))
    monkeypatch.setattr(_mod, "pull_request_labels", list)
    assert _mod.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert "ci_review=true" in out
    assert f"ci_review_files={json.dumps(['web/eslint.config.js'])}" in out


def test_fork_lanes_reach_the_composite_action():
    action = (Path(__file__).resolve().parents[2] / ".github/actions/detect-changes/action.yml").read_text()
    for lane in ("desktop", "mcp_catalog", "ci_review", "ci_review_files", "changed_files"):
        assert f"steps.classify.outputs.{lane} }}}}" in action, lane


@pytest.mark.parametrize("path,e2e", [
    ("gateway/run.py", True),
    ("cron/scheduler.py", True),
    ("tui_gateway/server.py", True),
    ("plugins/social/inbox.py", False),
    ("tools/file_tools.py", False),
    ("tests/gateway/test_run.py", False),
])
def test_fork_e2e_paths_start_the_e2e_lane(path, e2e):
    # ci.yml runs the e2e job on a PR only when this lane is on.
    assert classify([path])["e2e"] is e2e


@pytest.mark.parametrize("stdin,expected", [
    ("plugins/social/inbox.py\nREADME.md\n", ["plugins/social/inbox.py", "README.md"]),
    ("new/name.py\told/name.py\n", ["new/name.py", "old/name.py"]),  # a rename lists both sides
    ("", []),  # a push: select_tests.py reads [] as "run everything"
])
def test_main_emits_the_changed_files_output(monkeypatch, capsys, stdin, expected):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("EVENT_NAME", raising=False)
    monkeypatch.setattr(_mod.sys, "stdin", __import__("io").StringIO(stdin))
    monkeypatch.setattr(_mod, "pull_request_labels", list)
    assert _mod.main() == 0
    assert f"changed_files={json.dumps(expected)}" in capsys.readouterr().out.splitlines()


def test_ci_wires_selection_and_the_e2e_gate_into_the_test_workflow():
    yaml = pytest.importorskip("hermes_yaml")
    workflows = Path(__file__).resolve().parents[2] / ".github" / "workflows"
    ci = yaml.safe_load((workflows / "ci.yml").read_text(encoding="utf-8"))["jobs"]
    tests = yaml.safe_load((workflows / "tests.yml").read_text(encoding="utf-8"))
    assert set(ci["detect"]["outputs"]) >= {"e2e", "changed_files"}
    assert set(ci["tests"]["with"]) >= {"e2e", "changed_files"}
    # A push must keep the full run: changed_files is passed on pull requests only.
    assert "pull_request" in ci["tests"]["with"]["changed_files"]
    inputs = (tests.get("on") or tests[True])["workflow_call"]["inputs"]  # YAML 1.1 reads `on:` as True
    assert inputs["e2e"]["default"] is True and inputs["changed_files"]["default"] == ""
    assert tests["jobs"]["e2e"]["if"] == "inputs.e2e"
    select = next(s for s in tests["jobs"]["generate"]["steps"] if "select_tests.py" in s.get("run", ""))
    # PR filenames are untrusted: they reach the selector through env, never inline in the script.
    assert select["env"]["CHANGED_FILES"] == "${{ inputs.changed_files }}"
    assert "inputs.changed_files" not in select["run"]
