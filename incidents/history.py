"""``history.json``: one line per day of what a sweep saw, for the owner's ``/control`` page.

``last-sweep.json`` only says what is wrong now, OpenRouter only what was spent today, and
``executions.db`` drops a busy store's runs after a few days. Without this file a bar for last
Tuesday has nothing behind it. A day no sweep saw is absent, which the page shows as «sin datos»,
never as fine. ``hermes_cli/bl_control_days.py`` reads it.

    {"days": {"2026-12-27": {"sweeps": 24,
                             "incidents": {"<id>": {"kind", "title", "sweeps"}},
                             "sites": {"<name>": {"checked": 24, "down": 1, "host": "x.com"}},
                             "spend": {"main": 1.12},
                             "runs": {"principal": {"<job id>": {"completed": 24}}}}}}

A day is a day in Madrid, but ``spend`` is filed under the UTC day, when OpenRouter's count restarts.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence

from cron.fork_ext.run_days import DAY_ZONE, run_days, stores

logger = logging.getLogger(__name__)

FILENAME = "history.json"
KEEP_DAYS = 120
MAX_INCIDENTS_A_DAY = 100
_SITE_ID = "site-down:"  # incidents/site_probes.py: site-down:<name>:<UTC day>


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("days"), dict):
            return data["days"]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    # Kept beside it: starting over must not destroy months of days.
    os.replace(path, path.with_name(f"{path.name}.unreadable"))
    logger.warning("%s could not be read; kept as .unreadable and started again", path)
    return {}


def _save(path: Path, days: dict) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"days": days}, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _add_incidents(day: dict, incidents: list) -> None:
    seen = day.setdefault("incidents", {})
    for incident in incidents:
        key = incident.repeat_key or incident.id  # a job failing ten times the same way is one row
        if key in seen:
            seen[key]["sweeps"] += 1
        elif len(seen) < MAX_INCIDENTS_A_DAY:
            seen[key] = {"kind": incident.kind, "title": str(incident.title)[:200], "sweeps": 1}


def _add_sites(day: dict, incidents: list, probed: Mapping[str, str]) -> None:
    down = {i.id.removeprefix(_SITE_ID).rpartition(":")[0] for i in incidents if i.id.startswith(_SITE_ID)}
    for name in {*probed, *down}:
        site = day.setdefault("sites", {}).setdefault(name, {"checked": 0, "down": 0})
        site["checked"] += 1
        site["down"] += name in down
        if probed.get(name):
            site["host"] = probed[name]  # ties the site to the customer whose it is


def _add_spend(day: dict, openrouter: Sequence[tuple]) -> None:
    for holders, data in openrouter:
        used = data.get("usage_daily") if isinstance(data, dict) else None
        # By the first holder: the rest of the list changes as profiles come and go.
        if holders and isinstance(used, (int, float)):
            spend = day.setdefault("spend", {})
            spend[str(holders[0])] = max(round(float(used), 4), spend.get(str(holders[0]), 0))


def _add_runs(days: dict, home: Path) -> None:
    """Every whole day the ledgers still hold, so the first sweep also fills in the days before it."""
    for name, store in stores(home):
        try:
            found = run_days(store).days
        except sqlite3.Error:
            logger.warning("Could not read the runs of %s", name, exc_info=True)
            continue
        for day, tally in found.items():
            days.setdefault(day.isoformat(), {}).setdefault("runs", {})[name] = tally


def record(path: Path, now: datetime, incidents: list, openrouter: Sequence[tuple] = (),
           probed: Mapping[str, str] = MappingProxyType({})) -> None:
    """Add one sweep to its day. A failure is logged and never breaks the sweep."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        days = _load(path)
        today = days.setdefault(now.astimezone(DAY_ZONE).date().isoformat(), {})
        today["sweeps"] = today.get("sweeps", 0) + 1
        _add_incidents(today, incidents)
        _add_sites(today, incidents, probed)
        _add_spend(days.setdefault(now.astimezone(UTC).date().isoformat(), {}), openrouter)
        _add_runs(days, path.parent.parent)  # <home>/incidents/history.json
        oldest = (now.astimezone(DAY_ZONE).date() - timedelta(days=KEEP_DAYS)).isoformat()
        _save(path, {day: facts for day, facts in sorted(days.items()) if day > oldest})
    except Exception:
        logger.warning("Could not write %s", path, exc_info=True)
