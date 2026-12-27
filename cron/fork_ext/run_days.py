"""Each store's runs added up by day, for the owner's ``/control`` page (fork-owned).

``executions.db`` keeps only the newest ``MAX_TERMINAL_EXECUTIONS`` runs of a store, a few days for
a busy one, so the hourly watcher also saves these tallies (``incidents/history.py``). A day is a
day in Madrid, the zone the owner's pages speak. Read-only.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple, Optional
from zoneinfo import ZoneInfo

from cron.executions import MAX_TERMINAL_EXECUTIONS

DAY_ZONE = ZoneInfo("Europe/Madrid")
Tally = dict[str, Counter]  # {job id: runs by status}


class RunDays(NamedTuple):
    since: Optional[date]  # the first whole day the store still holds; None when it holds no run
    days: dict[date, Tally]


def stores(home: Path) -> list[tuple[str, Path]]:
    """``(name, folder)`` of every cron store, the main one first."""
    profiles = home / "profiles"
    found = [("principal", home)]
    if profiles.is_dir():
        found += [(p.name, p) for p in sorted(profiles.iterdir())]
    return [(name, path) for name, path in found if (path / "cron" / "jobs.json").is_file()]


def ledger(store: Path) -> Optional[sqlite3.Connection]:
    """The store's run ledger, read-only; None when it has none."""
    db = store / "cron" / "executions.db"
    return sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5) if db.is_file() else None


def local_day(epoch: float) -> date:
    return datetime.fromtimestamp(epoch, DAY_ZONE).date()


def run_days(store: Path) -> RunDays:
    """Raises ``sqlite3.Error`` when the ledger cannot be read."""
    conn = ledger(store)
    if conn is None:
        return RunDays(None, {})
    days: dict[date, Tally] = {}
    ended = 0
    with closing(conn):
        # julianday() because a store stamps its runs in its own profile's time zone.
        for job_id, status, epoch in conn.execute(
                "SELECT job_id, status, (julianday(claimed_at) - 2440587.5) * 86400 FROM executions "
                "WHERE julianday(claimed_at) IS NOT NULL"):
            ended += status not in ("claimed", "running")
            days.setdefault(local_day(epoch), {}).setdefault(str(job_id), Counter())[status] += 1
    if not days:
        return RunDays(None, {})
    # At the cap the oldest runs are being dropped, so the oldest day is cut short.
    since = min(days) + timedelta(days=ended >= MAX_TERMINAL_EXECUTIONS)
    return RunDays(since, {day: tally for day, tally in days.items() if day >= since})
