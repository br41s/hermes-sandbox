"""Stale site backups; ``sweep()`` calls :func:`site_backup_incidents` (``site_backup`` injects).

Website Maintenance takes one backup of each bl-site a UTC day (``tools/bl_site_backup.py``,
D13) into ``<root>/bl-site-backups/<profile>/``. A backup that silently stops is found only
when the site needs restoring, so a folder whose newest archive is older than
``STALE_HOURS`` raises one brief. The id carries the newest archive's name, so a gap is
reported once, and a new gap after a recovery is reported again. A customer who cancelled
(``hermes_cli/bl_offboarding.py``) has Website Maintenance paused on purpose: no brief.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from incidents.common import Incident, _now
from tools.bl_site_backup import STALE_HOURS



def site_backup_incidents(*, root: Optional[Path] = None,
                          now: Optional[datetime] = None) -> list[Incident]:
    now = now or _now()
    if root is None:
        from hermes_constants import get_hermes_home
        root = Path(get_hermes_home()) / "bl-site-backups"
    if not root.is_dir():
        return []
    try:
        leaving = json.loads((root.parent / "bl_offboarding.json").read_text(encoding="utf-8-sig")).get("cases") or {}
    except (OSError, ValueError, AttributeError):
        leaving = {}
    out: list[Incident] = []
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        if folder.name in leaving:
            continue
        newest = max(folder.glob("bl-site-backup-*.tar.gz"), default=None)
        taken = (datetime.fromtimestamp(newest.stat().st_mtime, now.tzinfo)
                 if newest else None)
        if taken and now - taken <= timedelta(hours=STALE_HOURS):
            continue
        try:
            last = json.loads((folder / "last.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            last = {}
        since = taken.strftime("%Y-%m-%d %H:%M UTC") if taken else "never"
        out.append(Incident(
            id=f"site-backup:{folder.name}:{newest.name if newest else 'none'}",
            kind="site_backup",
            title=f"No fresh backup of {folder.name}'s site (last: {since})",
            detail=(f"site: {last.get('site_url', '?')}\n"
                    f"last attempt: {last.get('at', '?')} → {last.get('status', '?')} "
                    f"{last.get('error', '')}".rstrip() + "\n"
                    "unsupported = the site is older than bl-site-package 1.38.2; busy = another "
                    "backup was running; no attempt at all = Website Maintenance did not run."),
            handoff=(f"in the Hermes container: `ls -la {folder}` and `cat {folder}/last.json`; "
                     f"then `hermes -p {folder.name} cron list` for the Website Maintenance job"),
        ))
    return out
