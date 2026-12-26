"""The monthly agent review reads production, so it must read the right rows and change nothing."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from agent_review.collect import collect, digest

NOW = datetime(2026, 12, 26, 9, tzinfo=timezone.utc)
KEY = "sk-or-v1-" + "a1b2c3d4" * 6


def _store(home, job_id, *, prompt="Do it.", source=None):
    (home / "cron" / "output" / job_id).mkdir(parents=True)
    job = {"id": job_id, "name": job_id, "enabled": True, "prompt": prompt, "prompt_source": source}
    (home / "cron" / "jobs.json").write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
    db = sqlite3.connect(home / "cron" / "executions.db")
    db.execute("CREATE TABLE executions (id TEXT, job_id TEXT, status TEXT, claimed_at TEXT, "
               "started_at TEXT, finished_at TEXT, error TEXT, delivery_outcome TEXT)")
    for n, (days, status, error) in enumerate(
            [(1, "completed", None), (2, "failed", f"401 with {KEY}"), (45, "completed", None)]):
        start = NOW - timedelta(days=days)
        db.execute("INSERT INTO executions VALUES (?,?,?,?,?,?,?,?)",
                   (str(n), job_id, status, start.isoformat(), start.isoformat(),
                    (start + timedelta(seconds=60)).isoformat(), error, "delivered"))
    db.commit()
    db.close()


def _sessions(path, *ids, child_of=None):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (id TEXT, model TEXT, end_reason TEXT, started_at REAL, "
               "api_call_count INTEGER, input_tokens INTEGER, output_tokens INTEGER, "
               "cache_read_tokens INTEGER, tool_call_count INTEGER, actual_cost_usd REAL, "
               "estimated_cost_usd REAL, parent_session_id TEXT)")
    db.execute("CREATE TABLE session_admissions (principal_id TEXT, request_id TEXT, target_session_id TEXT)")
    db.execute("CREATE TABLE messages (session_id TEXT, role TEXT, tool_name TEXT, content TEXT)")
    for sid in ids:
        db.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (sid, "m", "done", (NOW - timedelta(days=1)).timestamp(), 3, 10, 5, 0, 2, None, 0.02,
                    (child_of or {}).get(sid)))
        db.execute("INSERT INTO messages VALUES (?, 'tool', 'web_search', '{\"error\": \"blocked\"}')", (sid,))
    # The unified runtime: the id says nothing, the admission names the job.
    db.execute("INSERT INTO session_admissions VALUES ('cron-owner', 'cron:aaa:7', 'local-1')")
    db.commit()
    db.close()


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "data"
    _store(root, "aaa")
    _store(root / "profiles" / "client", "bbb", source="p.prompt")
    _sessions(root / "state.db", "cron_aaa_20261225_090000", "cron_aaab_20261225_090000", "chat",
              "local-1", "sub-1", child_of={"sub-1": "local-1"})
    _sessions(root / "profiles" / "client" / "state.db", "cron_bbb_20261225_090000")
    answer = root / "profiles" / "client" / "cron" / "output" / "bbb" / "2026-12-25_09-00-00.md"
    answer.write_text(f"# Cron Job: bbb\n\n## Prompt\n\nsecret prompt\n\n## Response\n\nHecho. password: {KEY}\n",
                      encoding="utf-8")
    return root


def _run(root, repo):
    report = collect(root, repo, days=30, keep=2, chars=500, now=NOW)
    return {job["id"]: job for job in report["jobs"]}, report


def test_reads_every_store_and_only_the_window(root, tmp_path):
    jobs, report = _run(root, tmp_path)
    assert report["problems"] == []
    assert (jobs["aaa"]["profile"], jobs["bbb"]["profile"]) == ("default", "client")
    assert jobs["aaa"]["runs"]["status"] == {"completed": 1, "failed": 1}
    assert jobs["aaa"]["runs"]["seconds_mean"] == 60


def test_a_run_is_found_by_its_admission_and_carries_its_subagents(root, tmp_path):
    use = _run(root, tmp_path)[0]["aaa"]["usage"]
    assert use["runs"] == 2  # the legacy id and the admitted one; never "aaab" or the chat
    assert use["cost_usd"] == 0.06  # the sub-agent's cost belongs to its run
    assert (use["api_calls_max"], use["tool_errors"]) == (6, {"web_search": 3})


def test_runs_without_a_session_are_a_problem_not_a_zero(root, tmp_path):
    (root / "profiles" / "client" / "state.db").unlink()
    _, report = _run(root, tmp_path)
    assert report["problems"] == ["client/bbb: 2 runs but no agent session found"]
    assert "PROBLEM client/bbb" in digest(report)


def test_answers_carry_neither_the_prompt_nor_a_key(root, tmp_path):
    jobs, report = _run(root, tmp_path)
    assert jobs["bbb"]["answers"]["last"][0]["text"].startswith("Hecho.")
    assert KEY not in json.dumps(report)
    assert "secret prompt" not in json.dumps(report)


def test_a_failed_run_shows_its_error_not_its_prompt(root, tmp_path):
    folder = root / "profiles" / "client" / "cron" / "output" / "bbb"
    (folder / "2026-12-25_10-00-00.md").write_text(
        "# Cron Job: bbb (FAILED)\n\n## Prompt\n\nsecret prompt\n\n## Error\n\n```\nBoom\n```\n", encoding="utf-8")
    jobs, report = _run(root, tmp_path)
    assert "Boom" in jobs["bbb"]["answers"]["last"][-1]["text"]
    assert "secret prompt" not in json.dumps(report)


def test_prompt_drift_and_a_missing_source(root, tmp_path):
    assert _run(root, tmp_path)[0]["bbb"]["prompt"]["drift"] == "source file missing in the image"
    (tmp_path / "p.prompt").write_text("Do it.\n", encoding="utf-8")
    assert _run(root, tmp_path)[0]["bbb"]["prompt"]["drift"] is False


def test_an_unreadable_store_is_reported_not_counted_as_quiet(root, tmp_path):
    (root / "cron" / "executions.db").write_bytes(b"not a database" * 100)
    _, report = _run(root, tmp_path)
    assert any(line.startswith("default/aaa: DatabaseError") for line in report["problems"])


def test_changes_nothing(root, tmp_path):
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    _run(root, tmp_path)
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
