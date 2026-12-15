"""Fork: the daily site backup downloads, verifies and keeps the last three archives.

Hermetic: a local HTTP server on 127.0.0.1 serves the archive; the clock is injected.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.loopback_ports import listen_port
from tools import bl_site_backup as backup

NOW = datetime(2026, 12, 15, 10, tzinfo=UTC)


class _SiteState:
    def __init__(self):
        self.status = 200
        self.body = b"backup-archive-bytes"
        self.sha = None  # None -> sha256(body)
        self.length = None  # None -> len(body)
        self.send_bytes = None  # None -> whole body
        self.requests = []
        self.url = ""
        self.location = None  # set with a 30x status


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        st: _SiteState = self.server.state
        st.requests.append((
            self.headers.get("Authorization"),
            self.headers.get("User-Agent"),
        ))
        self.send_response(st.status)
        if st.length != -1:  # -1: no Content-Length, the body runs until close
            self.send_header(
                "Content-Length",
                str(st.length if st.length is not None else len(st.body)),
            )
        if st.location:
            self.send_header("Location", st.location)
        if st.status == 200:
            sha = st.sha if st.sha is not None else hashlib.sha256(st.body).hexdigest()
            self.send_header("X-Backup-Sha256", sha)
        self.end_headers()
        count = st.send_bytes if st.send_bytes is not None else len(st.body)
        self.wfile.write(st.body[:count])
        self.close_connection = True

    def log_message(self, format, *args):
        pass


@pytest.fixture
def site():
    state = _SiteState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.state = state
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _home(tmp_path):
    home = tmp_path / "profiles" / "acme"
    home.mkdir(parents=True)
    return home


def test_ok_saves_archive_with_private_modes_and_records_last(site, tmp_path):
    home = _home(tmp_path)
    record = backup.daily_backup(site.url, "tok-123", home, NOW)

    assert record["status"] == "ok"
    folder = tmp_path / "bl-site-backups" / "acme"
    target = folder / "bl-site-backup-2026-12-15.tar.gz"
    assert target.read_bytes() == site.body
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    last = json.loads((folder / "last.json").read_text(encoding="utf-8"))
    assert last["status"] == "ok"
    assert site.requests == [("Bearer tok-123", "hermes-bl-site/1")]
    assert list(home.iterdir()) == []


def test_same_day_again_is_skipped_without_a_second_request(site, tmp_path):
    home = _home(tmp_path)
    assert backup.daily_backup(site.url, "tok", home, NOW)["status"] == "ok"
    assert len(site.requests) == 1

    second = backup.daily_backup(site.url, "tok", home, NOW)
    assert second["status"] == "skipped"
    assert len(site.requests) == 1


def test_rotation_keeps_the_three_newest_archives(site, tmp_path):
    home = _home(tmp_path)
    folder = tmp_path / "bl-site-backups" / "acme"
    folder.mkdir(parents=True)
    for day in ("11", "12", "13"):
        (folder / f"bl-site-backup-2026-12-{day}.tar.gz").write_bytes(b"old")

    assert backup.daily_backup(site.url, "tok", home, NOW)["status"] == "ok"
    kept = sorted(p.name for p in folder.glob("bl-site-backup-*.tar.gz"))
    assert kept == [
        "bl-site-backup-2026-12-12.tar.gz",
        "bl-site-backup-2026-12-13.tar.gz",
        "bl-site-backup-2026-12-15.tar.gz",
    ]


def test_wrong_sha_fails_and_leaves_no_archive_or_partial(site, tmp_path):
    site.sha = "0" * 64
    home = _home(tmp_path)
    record = backup.daily_backup(site.url, "tok", home, NOW)

    assert record["status"] == "failed"
    folder = tmp_path / "bl-site-backups" / "acme"
    assert not (folder / "bl-site-backup-2026-12-15.tar.gz").exists()
    assert list(folder.glob("*.partial")) == []
    last = json.loads((folder / "last.json").read_text(encoding="utf-8"))
    assert last["status"] == "failed"


def test_truncated_body_fails_and_leaves_no_archive(site, tmp_path):
    site.length = len(site.body) + 50
    site.send_bytes = len(site.body)
    home = _home(tmp_path)
    record = backup.daily_backup(site.url, "tok", home, NOW)

    assert record["status"] == "failed"
    folder = tmp_path / "bl-site-backups" / "acme"
    assert not (folder / "bl-site-backup-2026-12-15.tar.gz").exists()


@pytest.mark.parametrize("code,expected", [(404, "unsupported"), (503, "busy")])
def test_http_errors_map_to_status(site, tmp_path, code, expected):
    site.status = code
    site.body = b""
    home = _home(tmp_path)
    record = backup.daily_backup(site.url, "tok", home, NOW)

    assert record["status"] == expected
    folder = tmp_path / "bl-site-backups" / "acme"
    assert list(folder.glob("*.tar.gz")) == []


def test_connection_refused_fails_and_never_raises(tmp_path):
    port = listen_port()
    home = _home(tmp_path)
    record = backup.daily_backup(f"http://127.0.0.1:{port}", "tok", home, NOW)
    assert record["status"] == "failed"


def test_home_outside_profiles_is_refused(site, tmp_path):
    home = tmp_path / "opt-data"
    home.mkdir()
    record = backup.daily_backup(site.url, "tok", home, NOW)
    assert record["status"] == "failed" and "not a profile home" in record["error"]
    assert site.requests == []
    assert not list(tmp_path.rglob("bl-site-backups"))


def test_a_redirect_is_refused_and_the_token_never_follows(site, tmp_path):
    site.status, site.location = 302, site.url + "/elsewhere"
    record = backup.daily_backup(site.url, "tok", _home(tmp_path), NOW)
    assert record["status"] == "failed" and record["error"] == "HTTP 302"
    assert len(site.requests) == 1  # the Location was never requested


@pytest.mark.parametrize("advertised", [True, False])
def test_an_archive_over_the_cap_is_refused(site, tmp_path, monkeypatch, advertised):
    monkeypatch.setattr(backup, "MAX_BYTES", 8)
    monkeypatch.setattr(backup, "CHUNK", 4)
    if not advertised:
        site.length = -1  # no size announced: only the streaming check can stop it
    record = backup.daily_backup(site.url, "tok", _home(tmp_path), NOW)
    assert record["status"] == "failed" and "too large" in record["error"]
    assert not list((tmp_path / "bl-site-backups" / "acme").glob("*.tar.gz"))
    assert not list((tmp_path / "bl-site-backups" / "acme").glob(".*.partial"))


def test_a_download_past_the_deadline_is_refused(site, tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "DEADLINE_SECONDS", -1)
    record = backup.daily_backup(site.url, "tok", _home(tmp_path), NOW)
    assert record["status"] == "failed" and "too slow" in record["error"]
    assert not list((tmp_path / "bl-site-backups" / "acme").glob("*.tar.gz"))
