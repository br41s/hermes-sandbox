"""The owner status page ``/estado``: one read-only HTML view of what is wrong right now.

It only reads local files under HERMES_HOME, escapes every dynamic value, has no JavaScript, and
stays behind the dashboard login (its router is included by ``hermes_cli/fork_ext/web.py``, never
public). These tests call ``render()`` directly against a temp home and check the page renders,
escapes, and treats stale sweeps and paid orders correctly.
"""
import html
import json
import os
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops
from hermes_cli import bl_status
from hermes_cli.bl_connect import notices

NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC).timestamp()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _write_last_sweep(home, at, incidents=(), dependency_alerts=0):
    path = home / "incidents" / "last-sweep.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "at": at,
        "incidents": list(incidents),
        "dependency_alerts": dependency_alerts,
    }), encoding="utf-8")


def test_empty_home_says_the_watcher_has_not_saved_yet(home):
    page = bl_status.render(NOW, home)
    assert "todavía no ha guardado" in page


def test_incident_fields_are_escaped(home):
    raw = "<script>x</script>"
    _write_last_sweep(home, datetime.fromtimestamp(NOW, UTC).isoformat(), [{
        "id": "i1", "kind": "cron", "title": raw, "detail": raw, "handoff": raw,
    }])
    page = bl_status.render(NOW, home)
    assert html.escape(raw) in page
    assert "<script>x" not in page


def test_a_sweep_older_than_two_hours_is_called_out(home):
    at = datetime.fromtimestamp(NOW - 3 * 3600, UTC).isoformat()
    _write_last_sweep(home, at)
    page = bl_status.render(NOW, home)
    assert "no ha pasado desde" in page


def test_open_orders_are_listed_and_settled_ones_are_not(home):
    rental._save_state(rental.INSTANCES_FILENAME, {"instances": [
        {"site_url": "https://s-000001.sites.biglobster.top", "status": "free"},
        {"site_url": "https://s-000002.sites.biglobster.top", "status": "claimed"},
    ]})
    rental._save_state(notices.NOTICES_FILENAME, {"orders": {
        "cs_open": {"received_at": int(NOW - 2 * 86400), "client_name": "Cliente Abierto",
                    "email": "abierto@example.com", "agents": ["gap-hunter"], "site_launch": False,
                    "exp": int(NOW) + 14 * 86400, "reminded": []},
        "cs_done": {"received_at": int(NOW - 3 * 86400), "client_name": "Cliente Cerrado",
                    "email": "cerrado@example.com", "agents": ["gap-hunter"], "site_launch": False,
                    "exp": int(NOW) + 14 * 86400, "reminded": []},
    }})
    rental._save_state(rental.ORDERS_FILENAME, {"cs_done": {"status": "provisioned"}})

    page = bl_status.render(NOW, home)
    assert "Cliente Abierto" in page
    assert "Cliente Cerrado" not in page


def test_our_rehearsals_are_not_paid_orders(home):
    ids = ("prueba-e2-20261220", "test-1", "Canary-20261215", "cs_live_1", "ord_a_mano")
    rental._save_state(notices.NOTICES_FILENAME, {"orders": {
        oid: {"received_at": n, "client_name": oid} for n, oid in enumerate(ids, 1)}})
    assert [oid for oid, _record in bl_status.open_orders()] == ["cs_live_1", "ord_a_mano"]


def test_runner_secret_unset_says_unconfigured(home, monkeypatch):
    monkeypatch.delenv(bl_site_ops.SECRET_ENV_VAR, raising=False)
    page = bl_status.render(NOW, home)
    assert "Runner sin configurar" in page


def _backups_section(page):
    start = page.index("<h2>Copias de seguridad</h2>")
    end = page.index("<h2>Pedidos pagados sin terminar</h2>")
    return page[start:end]


def _write_archive(home, profile, mtime):
    folder = home / "bl-site-backups" / profile
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / "bl-site-backup-2026-12-15.tar.gz"
    archive.write_bytes(b"x" * 1024)
    os.utime(archive, (mtime, mtime))
    return folder


def test_no_backups_says_so(home):
    page = bl_status.render(NOW, home)
    assert "Todavía no hay copias" in page


def test_a_fresh_backup_and_ok_last_attempt_are_shown_without_bad_row(home):
    folder = _write_archive(home, "acme", NOW - 3600)
    (folder / "last.json").write_text(json.dumps({"status": "ok"}), encoding="utf-8")

    section = _backups_section(bl_status.render(NOW, home))
    assert "acme" in section
    assert "ok" in section
    assert '<tr class="bad">' not in section


def test_a_three_day_old_backup_is_marked_bad(home):
    folder = _write_archive(home, "acme", NOW - 3 * 86400)
    (folder / "last.json").write_text(json.dumps({"status": "ok"}), encoding="utf-8")

    section = _backups_section(bl_status.render(NOW, home))
    assert "acme" in section
    assert '<tr class="bad">' in section


def test_route_serves_html_with_no_store(home):
    app = FastAPI()
    app.include_router(bl_status.router)
    client = TestClient(app)
    response = client.get("/estado")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert response.headers["cache-control"] == "no-store"
