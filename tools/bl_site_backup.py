"""Daily site backup for Website Maintenance (Site Launch plan, step 10, decision D13).

Once a UTC day, ``bl_site_health`` downloads ``GET /api/site/backup`` (bl-site-package
1.38.2+): a tar.gz with a consistent ``app.db`` snapshot and the uploads. The last
``KEEP`` archives stay on the Hermes volume, outside every profile home:

    <root>/bl-site-backups/<profile>/bl-site-backup-<YYYY-MM-DD>.tar.gz   (0600)
    <root>/bl-site-backups/<profile>/last.json                             (0600)

The archive holds the site's secrets (panel password hash, JWT secret, API keys,
customer orders), so it never goes under ``<root>/profiles/<name>``: a tenant's
terminal is confined to its own home (``tenant_sandbox``) and must not read it.
``last.json`` records every attempt; the incident watcher and ``/estado`` read it.
A failure never raises: the maintenance run goes on, and the watcher says it.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional

from tools.bl_site_client import USER_AGENT

KEEP = 3
DIRNAME = "bl-site-backups"
LAST_FILE = "last.json"
PREFIX = "bl-site-backup-"
# The site builds the whole archive before the first byte (it sends the hash in a header).
TIMEOUT_SECONDS = 300
CHUNK = 1 << 20


def backups_root(home: Path) -> tuple[Path, str]:
    """``(<root>/bl-site-backups, profile name)`` for a profile home ``<root>/profiles/<name>``."""
    home = Path(os.path.realpath(home))
    if home.parent.name == "profiles":
        return home.parent.parent / DIRNAME, home.name
    return home / DIRNAME, "default"


def archives(folder: Path) -> list[Path]:
    """This site's archives, oldest first (the date in the name sorts)."""
    return sorted(folder.glob(f"{PREFIX}*.tar.gz"))


def _write_last(folder: Path, record: dict) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".last.", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    os.replace(tmp, folder / LAST_FILE)


def _download(url: str, token: str, dest: Path) -> dict:
    """Stream the archive into ``dest``; check its length and SHA-256 against the headers."""
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Authorization", f"Bearer {token}")
    digest = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
        expected_sha = (resp.headers.get("X-Backup-Sha256") or "").strip().lower()
        expected_len = resp.headers.get("Content-Length")
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            while chunk := resp.read(CHUNK):
                fh.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    if expected_len is not None and int(expected_len) != size:
        raise ValueError(f"truncated: {size} of {expected_len} bytes")
    sha = digest.hexdigest()
    if not expected_sha:
        raise ValueError("no X-Backup-Sha256 header")
    if sha != expected_sha:
        raise ValueError("SHA-256 does not match X-Backup-Sha256")
    return {"bytes": size, "sha256": sha}


def daily_backup(site_url: str, token: str, home: Path, now: Optional[datetime] = None) -> dict:
    """Take today's backup unless one exists. Returns the ``last.json`` record. Never raises."""
    now = now or datetime.now(UTC)
    date = now.date().isoformat()
    root, profile = backups_root(home)
    folder = root / profile
    target = folder / f"{PREFIX}{date}.tar.gz"
    record: dict = {"at": now.isoformat(timespec="seconds"), "date": date, "site_url": site_url}
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        if target.exists():
            return {**record, "status": "skipped", "reason": "already_today"}
        partial = folder / f".{target.name}.partial"
        partial.unlink(missing_ok=True)  # a run killed mid-download
        try:
            record.update(_download(f"{site_url.rstrip('/')}/api/site/backup", token, partial))
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
        kept = archives(folder)
        for old in kept[:-KEEP]:
            old.unlink()
        record.update(status="ok", file=target.name, kept=len(kept[-KEEP:]))
    except urllib.error.HTTPError as e:
        # 404: the site is older than 1.38.2. 503: another backup is running; next run retries.
        status = {404: "unsupported", 503: "busy"}.get(e.code, "failed")
        record.update(status=status, error=f"HTTP {e.code}")
    except (OSError, ValueError) as e:  # URLError and timeouts are OSError
        record.update(status="failed", error=f"{type(e).__name__}: {str(e)[:200]}")
    try:
        if folder.is_dir():
            _write_last(folder, record)
    except OSError:
        pass  # the watcher reads a stale last.json as an old backup and says so
    return record
