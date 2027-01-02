"""Tests for scripts/upstream_rehearsal.py — the nightly upstream-merge rehearsal.

What must hold: a conflict never stops the lint and test steps (the tree is still produced,
with our side kept), the test-log parser finds every failing file run_tests prints, and the
report speaks only when something new broke, when it is green again, or when it broke itself.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "upstream_rehearsal.py"


@pytest.fixture(scope="module")
def rehearsal():
    spec = importlib.util.spec_from_file_location("upstream_rehearsal", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestResolveTarget:
    TAGS = ["v1.0.7", "v1.0.10", "v1.0.8", "v0.22.2+canary.20261101", "rc.3-v1.0.9", "v2026.9.24"]

    def test_main_is_upstreams_branch(self, rehearsal):
        assert rehearsal.resolve_target("main", self.TAGS) == "upstream/main"

    def test_release_is_the_newest_numerically(self, rehearsal):
        assert rehearsal.resolve_target("release", self.TAGS) == "v1.0.10"

    def test_an_existing_release_tag(self, rehearsal):
        assert rehearsal.resolve_target("v1.0.8", self.TAGS) == "v1.0.8"

    @pytest.mark.parametrize("bad", ["v1.0.99", "rc.3-v1.0.9", "main; rm -rf /", "--upload-pack=x", ""])
    def test_anything_else_is_refused(self, rehearsal, bad):
        with pytest.raises(ValueError):
            rehearsal.resolve_target(bad, self.TAGS)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True, encoding="utf-8", capture_output=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, rehearsal, monkeypatch):
    """Fork main and an upstream branch that both edit one line of a.py; upstream also
    deletes b.py, which the fork edited (modify/delete), and adds c.py."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("b = 1\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    _git(tmp_path, "checkout", "-qb", "up")
    (tmp_path / "a.py").write_text("x = 'upstream'\ny = 2\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("c = 1\n", encoding="utf-8")
    _git(tmp_path, "rm", "-q", "b.py")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "upstream work")
    _git(tmp_path, "checkout", "-q", "main")
    (tmp_path / "a.py").write_text("x = 'fork'\ny = 2\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("b = 'fork'\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_fork_thing.py").write_text("", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "fork work")
    monkeypatch.setattr(rehearsal, "REPO", tmp_path)
    monkeypatch.setattr(rehearsal, "_collisions", lambda ref: [])
    monkeypatch.setattr(rehearsal, "_default_changes", lambda fork, target: ["ON x.y: false → true"])
    return tmp_path


class TestMerge:
    def test_conflicts_are_recorded_and_the_tree_still_produced(self, rehearsal, repo):
        state = rehearsal.merge("up", "main")
        assert state["conflicts"] == ["a.py", "b.py"]
        # One commit on fork main holding the merged tree, so a bundle needs only fork main.
        assert _git(repo, "rev-parse", f"{state['merged_sha']}^@") == state["fork_sha"]
        assert _git(repo, "rev-parse", f"{state['merged_sha']}^{{tree}}") == _git(repo, "rev-parse", "HEAD^{tree}")
        assert _git(repo, "rev-parse", rehearsal.MERGED_REF) == state["merged_sha"]
        assert _git(repo, "status", "--porcelain") == ""
        # Our side of each conflict, upstream's clean changes.
        assert (repo / "a.py").read_text(encoding="utf-8-sig") == "x = 'fork'\ny = 2\n"
        assert (repo / "b.py").read_text(encoding="utf-8-sig") == "b = 'fork'\n"
        assert (repo / "c.py").is_file()
        assert state["fork_tests"] == ["tests/test_fork_thing.py"]
        assert state["upstream_commits"] == 1
        assert state["defaults"] == ["ON x.y: false → true"]

    def test_the_lock_is_regenerated_for_the_merged_tree(self, rehearsal, repo, monkeypatch):
        (repo / "uv.lock").write_text("old\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "lock")
        bin_dir = repo.parent / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        uv = bin_dir / "uv"
        uv.write_text("#!/bin/sh\necho new > uv.lock\n", encoding="utf-8")
        uv.chmod(0o755)
        monkeypatch.setenv("PATH", str(bin_dir), prepend=":")
        state = rehearsal.merge("up", "main")
        assert state["lock_error"] == ""
        assert _git(repo, "show", f"{state['merged_sha']}:uv.lock") == "new"

        uv.write_text("#!/bin/sh\necho no solution >&2\nexit 1\n", encoding="utf-8")
        assert rehearsal._relock() == "uv lock exit 1: no solution"
        uv.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        assert rehearsal._relock() == "uv lock exit 1: (no output)"
        text, _, _ = rehearsal.report({**STATE, "lock_error": "no solution"}, LINT_GREEN, [], None, tests_ran=False)
        assert "uv.lock could not be regenerated" in text and "no solution" in text

    def test_already_merged_is_up_to_date(self, rehearsal, repo):
        _git(repo, "merge", "-q", "-s", "ours", "-m", "merged", "up")
        state = rehearsal.merge("up", "main")
        assert state["up_to_date"] is True
        assert state["merged_sha"] == ""


RUN_TESTS_LOG = """\
=== Failure output ===

--- tests/agent/test_a.py ---
FAILED tests/agent/test_a.py::test_x - assert 1 == 2

=== 1 file where the interpreter CRASHED mid-run (native fault — a real bug) ===
  tests/gateway/test_crash.py  Fatal Python error: Segmentation fault
=== 1 file that FAILED AT IMPORT/COLLECTION (0 tests ran) ===
  tests/plugins/test_import.py  ModuleNotFoundError: No module named 'hermes_state'
=== 2 files with test failures ===
  tests/agent/test_a.py  (1 test failed)
  tests/cron/test_b.py  (3 tests failed)
=== Summary: 1100 files, 9000 tests passed, 4 failed; FAILED: 4 of 1100 files in 900.0s (4 workers) ===
=== ⚠ 1 FLAKY file (failed once, passed on retry — fix these) ===
  tests/agent/test_flaky.py
"""


def test_failed_files_reads_every_bucket_and_skips_flaky(rehearsal):
    assert rehearsal.failed_files(RUN_TESTS_LOG) == [
        "tests/agent/test_a.py", "tests/cron/test_b.py",
        "tests/gateway/test_crash.py", "tests/plugins/test_import.py",
    ]


def test_failed_files_of_a_green_log_is_empty(rehearsal):
    assert rehearsal.failed_files("=== Summary: 10 files, 50 tests passed, 0 failed in 3.0s ===\n") == []


def test_new_findings_ignore_moved_lines_and_counts(rehearsal):
    main = ["=== shebangs (failed) ===", "ops/a.sh:1: use #!/usr/bin/env bash",
            "docker/x:531: use #!/usr/bin/env bash", "Bash shebang check: 2 violation(s)"]
    merged = ["=== shebangs (failed) ===", "ops/a.sh:1: use #!/usr/bin/env bash",
              "docker/x:540: use #!/usr/bin/env bash", "tools/new.sh:1: use #!/usr/bin/env bash",
              "Bash shebang check: 3 violation(s)"]
    assert rehearsal.new_findings(merged, main) == ["tools/new.sh:1: use #!/usr/bin/env bash"]


STATE = {"target": "main", "target_sha": "a" * 40, "upstream_commits": 120,
         "conflicts": ["agent/x.py"], "collisions": [], "fork_tests": ["tests/test_fork.py"]}
LINT_RED = {"checks": {"ruff": {"ok": True, "tail": []},
                       "shims": {"ok": False, "tail": ["agent/m.py:3: imports hermes_state"]}}}
LINT_GREEN = {"checks": {"ruff": {"ok": True, "tail": []}, "shims": {"ok": True, "tail": []}}}


class TestReport:
    def test_first_red_night_is_sent_with_everything_marked_new(self, rehearsal):
        text, send, remember = rehearsal.report(STATE, LINT_RED, ["tests/test_fork.py", "tests/test_up.py"],
                                                None, tests_ran=True)
        assert send
        assert "agent/x.py  [NEW]" in text
        assert "shims  [NEW]" in text and "imports hermes_state" in text
        assert "tests/test_fork.py  [NEW, fork test]" in text
        assert "tests/test_up.py  [NEW, upstream test]" in text
        assert remember["problems"]["lint"] == ["shims"]

    def test_the_same_problems_tomorrow_stay_quiet(self, rehearsal):
        _, _, remember = rehearsal.report(STATE, LINT_RED, ["tests/test_fork.py"], None, tests_ran=True)
        text, send, _ = rehearsal.report(STATE, LINT_RED, ["tests/test_fork.py"], remember, tests_ran=True)
        assert not send
        assert "[NEW" not in text

    def test_new_failures_every_night_are_sent_once_a_week_with_all_of_them_new(self, rehearsal):
        remember, sent, failed = None, [], []
        for night in range(1, 16):
            failed.append(f"tests/test_{night}.py")
            text, send, remember = rehearsal.report(STATE, LINT_RED, list(failed), remember, tests_ran=True)
            if send:
                sent.append(night)
                last = text
        assert sent == [1, 8, 15]
        assert "tests/test_9.py  [NEW, upstream test]" in last and "tests/test_15.py  [NEW" in last
        assert "tests/test_8.py  [NEW" not in last

    def test_a_red_week_whose_failures_keep_changing_is_still_one_message(self, rehearsal):
        clean = {**STATE, "conflicts": []}
        remember, sent = None, []
        for night in range(1, 8):
            _, send, remember = rehearsal.report(clean, LINT_GREEN, [f"tests/test_{night}.py"], remember,
                                                 tests_ran=True)
            sent.append(send)
        assert sent == [True] + [False] * 6

    def test_tests_cut_short_every_night_are_sent_weekly_and_forget_nothing(self, rehearsal):
        _, _, remember = rehearsal.report(STATE, LINT_RED, ["tests/test_up.py"], None, tests_ran=True)
        sent = []
        for night in range(1, 7):
            _, send, remember = rehearsal.report(STATE, LINT_RED, [], remember, tests_ran=False)
            sent.append(send)
        assert sent == [False] * 6
        text, send, _ = rehearsal.report(STATE, LINT_RED, ["tests/test_up.py"], remember, tests_ran=True)
        assert not send and "[NEW" not in text

    def test_green_after_red_is_sent_once(self, rehearsal):
        clean = {**STATE, "conflicts": []}
        _, _, red = rehearsal.report(STATE, LINT_RED, [], None, tests_ran=True)
        text, send, green = rehearsal.report(clean, LINT_GREEN, [], red, tests_ran=True)
        assert send and text.startswith("✅")
        _, send_again, _ = rehearsal.report(clean, LINT_GREEN, [], green, tests_ran=True)
        assert not send_again

    def test_a_step_that_did_not_run_is_sent(self, rehearsal):
        text, send, remember = rehearsal.report(STATE, None, [], None, tests_ran=False)
        assert send and "Could not run: lint, tests" in text
        assert remember["broken"]

    def test_a_missing_merge_is_the_check_failing(self, rehearsal):
        text, send, _ = rehearsal.report(None, None, [], None, tests_ran=False)
        assert send and "FAILED" in text

    def test_a_merge_that_keeps_failing_is_sent_weekly_and_keeps_the_last_problems(self, rehearsal):
        _, _, remember = rehearsal.report(STATE, LINT_RED, [], None, tests_ran=True)
        sent = []
        for night in range(1, 9):
            text, send, remember = rehearsal.report(None, None, [], remember, tests_ran=False)
            if send:
                sent.append(night)
        assert sent == [1, 8] and "8 nights in a row" in text
        _, send, remember = rehearsal.report(STATE, LINT_RED, [], remember, tests_ran=True)
        assert not send and "failed_nights" not in remember

    def test_up_to_date_is_quiet(self, rehearsal):
        text, send, _ = rehearsal.report({**STATE, "up_to_date": True}, None, [], None, tests_ran=False)
        assert not send and "already contains" in text


    def test_a_changed_default_is_news_not_red(self, rehearsal):
        clean = {**STATE, "conflicts": [], "defaults": ["ON plugins.auto_apply: false → true"]}
        text, send, remember = rehearsal.report(clean, LINT_GREEN, [], None, tests_ran=True)
        assert send and text.startswith("✅")
        assert "ON plugins.auto_apply: false → true  [NEW]" in text
        _, send_again, _ = rehearsal.report(clean, LINT_GREEN, [], remember, tests_ran=True)
        assert not send_again


class TestForkGuards:
    """Fork guards run beside scripts/check's, and only in a tree that has them."""

    def test_a_fork_guard_runs_when_its_script_exists(self, rehearsal, tmp_path, monkeypatch):
        calls = []

        def fake_run(root, name, cmd):
            calls.append((name, cmd[1:]))
            return True, []

        monkeypatch.setattr(rehearsal, "_run_one", fake_run)
        (tmp_path / "scripts").mkdir()
        assert set(rehearsal._run_checks(tmp_path, ["ruff"])) == {"ruff"}
        (tmp_path / "scripts" / "fork_private_seams.py").write_text("", encoding="utf-8")
        assert set(rehearsal._run_checks(tmp_path, ["ruff"])) == {"ruff", "fork-private-seams"}
        assert ("fork-private-seams", ["scripts/fork_private_seams.py"]) in calls

    def test_a_guard_failing_on_main_reports_only_what_the_merge_adds(self, rehearsal, monkeypatch, tmp_path):
        main_lines = ["New reach into upstream private names (…):", "  a.py: cron.jobs._x"]
        merged_lines = main_lines + ["  b.py: cron.jobs._y"]
        trees = {}

        def fake_checks(root, names):
            return trees[root]

        monkeypatch.setattr(rehearsal, "tree_checks", lambda _p: [])
        monkeypatch.setattr(rehearsal, "ensure_upstream_tag", lambda _r: None)
        monkeypatch.setattr(rehearsal, "_run_checks", fake_checks)
        trees[rehearsal.REPO] = {"fork-private-seams": (False, merged_lines)}
        trees[tmp_path] = {"fork-private-seams": (False, main_lines)}
        result = rehearsal.lint(tmp_path)["checks"]["fork-private-seams"]
        assert result == {"ok": False, "fails_on_main": True, "tail": ["  b.py: cron.jobs._y"]}
