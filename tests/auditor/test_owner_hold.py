"""A PR opened for the owner is reviewed, never merged, by the auditor (biglobster#996)."""
import json
import subprocess

import pytest

from auditor import owner_hold, pending, safety

BLOG = "br41s/biglobster"


def _pending_tier(monkeypatch, tmp_path, head_ref, body):
    pr = {
        "number": 996, "title": "t", "headRefName": head_ref, "headRefOid": "abc",
        "author": {"login": "br41s"}, "isDraft": False, "url": "u", "body": body,
        "files": [{"path": "site/blog/p.html"}], "changedFiles": 1,
    }
    monkeypatch.setattr(pending, "_gh_list_open_prs", lambda repo: [pr])
    return pending.compact(pending.pending_prs(BLOG, tmp_path / "s.json")[0])


@pytest.mark.parametrize("head_ref, body", [
    ("claude/project-thread-di2hpo", ""),
    ("claude/project-thread-di2hpo", None),
    ("docs/terms", "x\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)"),
    ("fix/y", '<!-- claude-projects-attribution: {"github_login":"br41s"} -->'),
])
def test_prose_pr_opened_for_the_owner_is_left_to_the_owner(monkeypatch, tmp_path, head_ref, body):
    out = _pending_tier(monkeypatch, tmp_path, head_ref, body)
    assert out["tier"] == "system"
    assert "owner" in out["tier_reason"]


@pytest.mark.parametrize("head_ref", ["content-update/a", "infographic/b", "blog/c"])
def test_routine_agent_pr_still_tiers_content(monkeypatch, tmp_path, head_ref):
    out = _pending_tier(monkeypatch, tmp_path, head_ref, "## LANE A — articles only")
    assert out["tier"] == "content"


def test_pending_asks_github_for_the_body_but_keeps_it_out_of_the_payload(monkeypatch, tmp_path):
    assert "body" in pending._PR_FIELDS.split(",")
    assert "body" not in _pending_tier(monkeypatch, tmp_path, "blog/c", "long body")


def _gh_view(monkeypatch, stdout=None, exc=None):
    def run(cmd, **kwargs):
        if exc:
            raise exc
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
    monkeypatch.setattr(owner_hold.subprocess, "run", run)
    monkeypatch.setattr(safety, "check_mass_deletion", lambda repo, number: (True, "ok"))


_ARGS = ["--repo", BLOG, "--number", "996"]


def test_merge_check_refuses_a_held_pr_and_passes_a_routine_one(monkeypatch, capsys):
    _gh_view(monkeypatch, json.dumps({"headRefName": "claude/x", "body": ""}))
    assert safety.main(_ARGS) == 1
    assert "owner hold" in capsys.readouterr().out
    _gh_view(monkeypatch, json.dumps({"headRefName": "infographic/x", "body": "b"}))
    assert safety.main(_ARGS) == 0


@pytest.mark.parametrize("stdout, exc", [
    (None, subprocess.CalledProcessError(1, "gh")),
    ("not json", None),
    ("null", None),
    ("{}", None),
])
def test_merge_check_refuses_when_the_pr_cannot_be_read(monkeypatch, stdout, exc):
    _gh_view(monkeypatch, stdout, exc)
    assert safety.main(_ARGS) == 1
