"""Outcome tests for the batch prompt-sync sweep (scripts/sync_prompt_drift.py).

Two failures this pins down, both seen in production on 2026-09-14 when the
sweep pushed four drifted prompts:

1. It wrote ``prompt`` without ``prompt_synced_sha``, so the baseline stayed at
   whatever the *previous* sync recorded. The next ``cronjob(action="sync_prompt")``
   then read this script's own write as a hand-edit and refused.
2. It called ``update_job`` directly, bypassing the clobber guard — meaning the
   one tool built for unattended fan-out was the one that would silently destroy
   an emergency fix applied to a live job.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scripts import sync_prompt_drift as sync

SOURCE = "infographic/infographic-engineer.prompt"
REPO_TEXT = "repo version of the prompt\n"
LIVE_TEXT = "older live version of the prompt\n"


def _sha(text):
    return hashlib.sha256(text.strip().encode()).hexdigest()


def _job(jid="j1", *, prompt=LIVE_TEXT, synced_sha=..., name="Infographic Engineer"):
    job = {"id": jid, "name": name, "prompt": prompt, "prompt_source": SOURCE}
    job["prompt_synced_sha"] = _sha(LIVE_TEXT) if synced_sha is ... else synced_sha
    return job


def _record(jid, name, *, prompt=LIVE_TEXT, synced_sha=...):
    """A stored record complete enough for the real update_job path."""
    now = datetime.now(UTC)
    return {
        "id": jid,
        "name": name,
        "prompt": prompt,
        "prompt_source": SOURCE,
        "prompt_synced_sha": _sha(LIVE_TEXT) if synced_sha is ... else synced_sha,
        "schedule": {"kind": "interval", "minutes": 60, "display": "every 1h"},
        "schedule_display": "every 1h",
        "repeat": {"times": None, "completed": 0},
        "enabled": True,
        "state": "scheduled",
        "next_run_at": (now + timedelta(hours=1)).isoformat(),
        "last_run_at": None,
        "created_at": now.isoformat(),
        "deliver": "local",
    }


def _seed(home, *jobs):
    from cron.jobs import save_jobs, use_cron_store

    home.mkdir(parents=True, exist_ok=True)
    with use_cron_store(home):
        save_jobs(list(jobs))


def _stored(home):
    from cron.jobs import load_jobs, use_cron_store

    with use_cron_store(home):
        return {job["id"]: job for job in load_jobs()}


@pytest.fixture
def repo_file(monkeypatch):
    monkeypatch.setattr(sync, "_read_source", lambda source: REPO_TEXT)
    monkeypatch.setattr(sync, "_scan_cron_prompt", lambda text: None)


@pytest.fixture
def two_stores(tmp_path, monkeypatch, repo_file):
    root = tmp_path / "root"
    profile = root / "profiles" / "bl-x"
    monkeypatch.setattr(sync, "_stores", lambda: [("default", root), ("bl-x", profile)])
    return root, profile


def _with_jobs(monkeypatch, *jobs):
    monkeypatch.setattr(sync, "_stores", lambda: [("default", Path("/nonexistent-default"))])
    monkeypatch.setattr(sync, "_store_jobs", lambda home: list(jobs))


def test_live_matching_its_baseline_syncs(monkeypatch, repo_file):
    _with_jobs(monkeypatch, _job())
    drift = sync.find_drift(None)
    assert [j["id"] for j, *_ in drift["changed"]] == ["j1"]
    assert drift["blocked"] == []


def test_live_edited_since_last_sync_is_blocked_not_overwritten(monkeypatch, repo_file):
    """The emergency path: someone hot-patched the live job. Do not clobber it."""
    _with_jobs(monkeypatch, _job(prompt="hand-patched in production\n"))
    drift = sync.find_drift(None)
    assert drift["changed"] == []
    (job, _source, new_text, detail, _store), = drift["blocked"]
    assert job["id"] == "j1"
    assert new_text is None
    assert "edited since the last sync" in detail
    assert "--force" in detail


def test_force_overrides_the_guard(monkeypatch, repo_file):
    _with_jobs(monkeypatch, _job(prompt="hand-patched in production\n"))
    drift = sync.find_drift(None, force=True)
    assert [j["id"] for j, *_ in drift["changed"]] == ["j1"]
    assert drift["blocked"] == []


def test_job_with_no_baseline_syncs_but_is_flagged(monkeypatch, repo_file):
    """Never synced, so nothing to judge the live side against — say so."""
    _with_jobs(monkeypatch, _job(synced_sha=None))
    (_job_row, _source, new_text, detail, _store), = sync.find_drift(None)["changed"]
    assert new_text == REPO_TEXT
    assert "first sync" in detail


def test_up_to_date_job_is_untouched(monkeypatch, repo_file):
    _with_jobs(monkeypatch, _job(prompt=REPO_TEXT, synced_sha="stale-and-irrelevant"))
    drift = sync.find_drift(None)
    assert [j["id"] for j, *_ in drift["unchanged"]] == ["j1"]
    assert drift["changed"] == [] and drift["blocked"] == []


def test_blocked_job_does_not_stop_the_rest_of_the_sweep(monkeypatch, repo_file):
    _with_jobs(
        monkeypatch,
        _job("blocked1", prompt="hand-patched in production\n"),
        _job("ok1"),
    )
    drift = sync.find_drift(None)
    assert [j["id"] for j, *_ in drift["blocked"]] == ["blocked1"]
    assert [j["id"] for j, *_ in drift["changed"]] == ["ok1"]


def test_sync_records_the_baseline_it_just_wrote(monkeypatch, repo_file, capsys):
    """The 2026-09-14 bug: prompt advanced, prompt_synced_sha did not."""
    _with_jobs(monkeypatch, _job())
    writes = {}
    monkeypatch.setattr(sync, "update_job", lambda jid, updates: writes.update({jid: updates}) or {"id": jid})
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--yes"])

    assert sync.main() == 0

    assert writes["j1"]["prompt"] == REPO_TEXT
    assert writes["j1"]["prompt_synced_sha"] == _sha(REPO_TEXT), (
        "baseline must advance with the prompt, or the next sync_prompt refuses"
    )


def test_blocked_sweep_exits_nonzero(monkeypatch, repo_file):
    _with_jobs(monkeypatch, _job(prompt="hand-patched in production\n"))
    monkeypatch.setattr(sync, "update_job", lambda jid, updates: {"id": jid})
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--yes"])
    assert sync.main() == 1


def test_one_run_syncs_default_and_profile_stores(two_stores, monkeypatch, capsys):
    root, profile = two_stores
    _seed(root, _record("d1", "Default Job"))
    _seed(profile, _record("p1", "Profile Job"))
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--yes"])

    assert sync.main() == 0

    default_job, profile_job = _stored(root)["d1"], _stored(profile)["p1"]
    assert default_job["prompt"] == REPO_TEXT
    assert default_job["prompt_synced_sha"] == _sha(REPO_TEXT)
    assert profile_job["prompt"] == REPO_TEXT
    assert profile_job["prompt_synced_sha"] == _sha(REPO_TEXT)

    out = capsys.readouterr().out
    assert "[default]" in out
    assert "[bl-x]" in out


def test_same_id_in_two_stores_syncs_each_store_independently(two_stores, monkeypatch):
    """A blocked job in one store must not stop (or redirect) the other store's write."""
    root, profile = two_stores
    _seed(root, _record("j1", "Infographic Engineer"))
    _seed(profile, _record("j1", "Infographic Engineer", prompt="hand-patched in production\n"))
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--yes"])

    assert sync.main() == 1

    assert _stored(root)["j1"]["prompt"] == REPO_TEXT
    assert _stored(profile)["j1"]["prompt"] == "hand-patched in production\n"


def test_dry_run_lists_both_stores_and_writes_nothing(two_stores, monkeypatch, capsys):
    root, profile = two_stores
    _seed(root, _record("d1", "Default Job"))
    _seed(profile, _record("p1", "Profile Job"))
    before = {home: (home / "cron" / "jobs.json").read_bytes() for home in (root, profile)}
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--dry-run"])

    assert sync.main() == 0

    out = capsys.readouterr().out
    assert "[default]" in out
    assert "[bl-x]" in out
    assert before == {home: (home / "cron" / "jobs.json").read_bytes() for home in (root, profile)}


def test_profile_without_a_store_is_skipped_not_created(two_stores, monkeypatch):
    root, profile = two_stores
    _seed(root, _record("d1", "Default Job"))
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--yes"])

    assert sync.main() == 0

    assert not (profile / "cron").exists()


def test_stores_reads_the_watchers_profile_set(monkeypatch):
    from hermes_cli import profiles

    calls = []
    pairs = [("default", Path("/h")), ("bl-x", Path("/h/profiles/bl-x"))]

    def fake(**kwargs):
        calls.append(kwargs)
        return list(pairs)

    monkeypatch.setattr(profiles, "profiles_to_serve", fake)

    assert sync._stores() == pairs
    assert calls == [{"multiplex": True}]


def test_job_gone_before_the_write_is_reported_and_fails_the_run(monkeypatch, repo_file, capsys):
    """update_job returns None when the id left that store between read and write."""
    _with_jobs(monkeypatch, _job())
    monkeypatch.setattr(sync, "update_job", lambda jid, updates: None)
    monkeypatch.setattr(sync.sys, "argv", ["sync_prompt_drift.py", "--yes"])

    assert sync.main() == 1
    assert "left the store before the write" in capsys.readouterr().out
