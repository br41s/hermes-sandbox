"""Regression lock for the site-backup staleness signal.

A backup that silently stops is found only when the site needs restoring, so a
folder whose newest archive is older than STALE_HOURS raises one incident naming
that archive.

Hermetic: injected root and clock; no site is contacted.
"""
import json
import os
from datetime import UTC, datetime, timedelta

import incidents.sweep as sw
from incidents.site_backups import site_backup_incidents

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


def _archive(root, profile="acme", age_hours=0, name="bl-site-backup-2026-12-15.tar.gz"):
    folder = root / profile
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / name
    archive.write_bytes(b"archive")
    ts = (NOW - timedelta(hours=age_hours)).timestamp()
    os.utime(archive, (ts, ts))
    return archive


def test_no_root_is_silent(tmp_path):
    assert site_backup_incidents(root=tmp_path / "missing", now=NOW) == []


def test_a_fresh_archive_is_silent(tmp_path):
    root = tmp_path / "bl-site-backups"
    _archive(root, age_hours=2)
    assert site_backup_incidents(root=root, now=NOW) == []


def test_an_old_archive_raises_one_incident_naming_it(tmp_path):
    root = tmp_path / "bl-site-backups"
    archive = _archive(root, age_hours=3 * 24)
    out = site_backup_incidents(root=root, now=NOW)

    assert len(out) == 1
    assert out[0].id == f"site-backup:acme:{archive.name}"
    assert out[0].kind == "site_backup"


def test_a_folder_with_only_last_json_reports_none(tmp_path):
    root = tmp_path / "bl-site-backups"
    folder = root / "acme"
    folder.mkdir(parents=True)
    (folder / "last.json").write_text(
        json.dumps({"status": "unsupported", "site_url": "https://client.example"}),
        encoding="utf-8",
    )
    out = site_backup_incidents(root=root, now=NOW)

    assert len(out) == 1
    assert out[0].id.endswith(":none")
    assert "unsupported" in out[0].detail


def test_sweep_delivers_the_site_backup_brief(tmp_path):
    _archive(tmp_path / "backups", age_hours=3 * 24)
    brief = site_backup_incidents(root=tmp_path / "backups", now=NOW)
    assert len(brief) == 1

    text = sw.sweep(now=NOW, jobs=[], langfuse=[], blocked=[], checkout_drift=[],
                    deploy_drift=[], app_drift=[], judge_liveness=[], dependency_alerts=[],
                    unclean_exits=[], laptop_backup=[], site_down=[], volume_backup=[],
                    openrouter_budget=[], disk_space=[], phone_health=[], site_backup=brief,
                    state_path=tmp_path / "state.json", dry_run=True,
                    ledger_path=tmp_path / "ledger.jsonl", modes_path=tmp_path / "modes.json")
    assert brief[0].title in text


def test_a_customer_who_cancelled_has_backups_paused_on_purpose(tmp_path):
    root = tmp_path / "bl-site-backups"
    _archive(root, profile="bl-ana", age_hours=3 * 24)
    _archive(root, profile="bl-leo", age_hours=3 * 24)
    (tmp_path / "bl_offboarding.json").write_text(json.dumps({"cases": {"bl-ana": {}}}), encoding="utf-8")
    assert [i.id.split(":")[1] for i in site_backup_incidents(root=root, now=NOW)] == ["bl-leo"]
