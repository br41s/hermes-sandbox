"""Regression lock for the signal on Hermes's own nightly zip in R2.

Hermetic: the rclone listing and the clock are injected; rclone never runs.
"""
from datetime import datetime, timedelta, UTC

import pytest

from incidents import backups
import incidents.sweep as sw
from incidents.backups import HERMES_BACKUP_STALE_HOURS, hermes_backup_incidents

NOW = datetime(2026, 12, 24, 3, 0, 0, tzinfo=UTC)


def _zip(hours_ago):
    stamp = (NOW - timedelta(hours=hours_ago)).strftime("%Y%m%d-%H%M%S")
    return {"Name": f"hermes-backup-{stamp}.zip.age", "Size": 1_300_000_000, "IsDir": False}


def test_a_recent_copy_is_silent_whatever_else_is_in_the_folder():
    files = [_zip(51), _zip(3), {"Name": "notes.txt"}, {"Name": "hermes-backup-20269999-000000.zip.age"}, "junk"]
    assert hermes_backup_incidents(files=files, now=NOW) == []


def test_one_missed_night_is_silent():
    assert hermes_backup_incidents(files=[_zip(HERMES_BACKUP_STALE_HOURS - 1)], now=NOW) == []


def test_a_stall_alerts_once_naming_the_newest_copy():
    files = [_zip(HERMES_BACKUP_STALE_HOURS + 24), _zip(HERMES_BACKUP_STALE_HOURS)]
    out = hermes_backup_incidents(files=files, now=NOW)
    assert len(out) == 1 and out[0].kind == "hermes_backup"
    assert files[1]["Name"] in out[0].id and files[1]["Name"] in out[0].detail
    assert hermes_backup_incidents(files=files, now=NOW + timedelta(hours=7))[0].id == out[0].id


def test_an_unencrypted_zip_is_not_a_copy():
    plain = dict(_zip(3), Name=_zip(3)["Name"].removesuffix(".age"))
    assert hermes_backup_incidents(files=[plain], now=NOW)[0].id == "hermes-backup-stale:none"


@pytest.mark.parametrize("status, ids", [(3, ["hermes-backup-stale:none"]), (7, [])])
def test_a_missing_folder_alerts_and_other_refusals_are_the_volume_checks(monkeypatch, status, ids):
    def refused(path):
        raise backups.DependencyAlertBlind(status, "refused")

    monkeypatch.setattr(backups, "_rclone_lsjson", refused)
    assert [i.id for i in hermes_backup_incidents(in_deployment=True, now=NOW)] == ids
    assert "BLIND" in backups.volume_backup_incidents(in_deployment=True, now=NOW)[0].title


def test_a_timeout_is_quiet_and_outside_the_deployment_rclone_never_runs(monkeypatch):
    asked = []
    monkeypatch.setattr(backups, "_rclone_lsjson", asked.append)
    assert hermes_backup_incidents(in_deployment=False, now=NOW) == [] and not asked
    assert hermes_backup_incidents(in_deployment=True, now=NOW) == []
    assert asked == [backups.HERMES_BACKUP_REMOTE]


def test_the_sweep_delivers_it(tmp_path, monkeypatch):
    monkeypatch.setattr(sw, "runaway_incidents", lambda **kwargs: [])
    stale = hermes_backup_incidents(files=[_zip(60)], now=NOW)
    text = sw.sweep(now=NOW, jobs=[], langfuse=[], blocked=[], checkout_drift=[], deploy_drift=[], app_drift=[],
                    judge_liveness=[], dependency_alerts=[], unclean_exits=[], laptop_backup=[], site_down=[],
                    volume_backup=[], hermes_backup=stale, openrouter_budget=[], disk_space=[], phone_health=[],
                    site_backup=[], state_path=tmp_path / "state.json", ledger_path=tmp_path / "ledger.json",
                    modes_path=tmp_path / "modes.json")
    assert "Hermes backup has not reached R2" in text
