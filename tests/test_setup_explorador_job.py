"""The Explorador setup script on a hermetic home: dry run, create, re-run, board."""

from __future__ import annotations

from pathlib import Path

import pytest

from cron.fork_ext.prompt_sync import prompt_sha
from cron.jobs import list_jobs
from hermes_cli import kanban_db as kb
from scripts import setup_explorador_job as setup
from tests.private_prompts import stand_ins


@pytest.fixture(autouse=True)
def private_prompts(tmp_path_factory, monkeypatch):
    return stand_ins(tmp_path_factory.mktemp("privado"), monkeypatch)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    # Boards resolve through the shared kanban root, not the profile home.
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(home))
    return home


def _jobs() -> list[dict]:
    return [j for j in list_jobs(include_disabled=True) if j.get("name") == setup.JOB_NAME]


def test_dry_run_creates_nothing(home):
    assert setup.main(["--dry-run"]) == 0
    assert _jobs() == []
    assert not kb.board_exists(setup.BOARD_SLUG)


def test_a_real_run_creates_one_job_with_the_exact_toolsets_and_prompt(home, private_prompts):
    assert setup.main([]) == 0
    [job] = _jobs()
    assert job["enabled_toolsets"] == setup.TOOLSETS
    assert job["prompt_source"] == setup.PROMPT_SOURCE
    assert job["prompt"] == (private_prompts / setup.PROMPT_SOURCE).read_text(
        encoding="utf-8-sig").strip()
    assert job["schedule_display"] == setup.DEFAULT_SCHEDULE
    assert job["deliver"] == "telegram"


def test_a_second_run_updates_instead_of_duplicating(home):
    assert setup.main([]) == 0
    [first] = _jobs()
    assert setup.main([]) == 0
    [second] = _jobs()
    assert second["id"] == first["id"]
    # What sync_prompt_drift.py compares with, or its next run takes ours for an edit by hand.
    assert second["prompt_synced_sha"] == prompt_sha(second["prompt"])


def test_the_board_exists_after_the_run(home):
    assert setup.main([]) == 0
    assert kb.board_exists(setup.BOARD_SLUG)


def test_a_run_switches_on_the_decisions_and_their_daily_job_once(home):
    from plugins.explorador import propuestas

    assert setup.main(["--dry-run"]) == 0
    assert not propuestas.active()
    assert setup.main([]) == 0
    propuestas.ledger_path().write_text('{"propuestas": [{"id": "D1"}]}')
    assert setup.main([]) == 0
    assert "D1" in propuestas.ledger_path().read_text()
    [ask] = [j for j in list_jobs(include_disabled=True) if j["name"] == setup.ASK_JOB_NAME]
    assert ask["no_agent"] and ask["script"] == setup.ASK_SCRIPT and ask["deliver"] == "telegram"
    assert (home / "scripts" / setup.ASK_SCRIPT).stat().st_mode & 0o100
