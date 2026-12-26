"""What Website Maintenance found and nobody read; ``sweep()`` calls :func:`rental_health_incidents`.

Every rental job delivers ``local``, so a line «for BigLobster» in a rental's report reaches
nobody. In December 2026 one customer's daily e-mail failed and their contact form test failed
on 4 of 7 days, and both were only found by opening the files by hand. The check already writes
each result to ``<profile>/bl_site_health_history.json``; this reads it, with no model and no
request to the customer's site, and raises a brief when:

- the last e-mail to the customer did not go out;
- a daily test that fails today also failed on another of the last ``TEST_DAYS`` days. One
  failure alone is not raised: the check already e-mails that one to the operator.

The id carries the ISO week, so a fault that lasts is repeated once a week, not once a day.
The file is inside a rented profile's own home, so the agent there can write it: only names and
dates in a known shape are copied into the brief, never its free text.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from incidents.common import Incident, _now

HISTORY_FILE = "bl_site_health_history.json"  # tools/bl_site_health_tool.py
TEST_KEYS = ("daily_tests", "daily_critical")  # bl-site and WordPress
TEST_DAYS = 7
FRESH_DAYS = 3  # older than this, the job is not running: another signal's business
_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")


def _day(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _entries(history: dict, key: str) -> list[dict]:
    rows = history.get(key)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _names(failed: Any) -> list[str]:
    return [n for n in failed if isinstance(n, str) and _NAME.fullmatch(n)] if isinstance(failed, list) else []


def _mail_problem(history: dict, today: date) -> Optional[str]:
    mails = _entries(history, "customer_emails")
    last = mails[-1] if mails else {}
    sent_on = _day(last.get("at"))
    if last.get("status") not in ("failed", "not_attempted") or not sent_on:
        return None
    if today - sent_on > timedelta(days=FRESH_DAYS):
        return None
    return f"the customer's e-mail of {sent_on} did not go out ({last['status']})"


def _failing_tests(history: dict, today: date) -> dict[str, list[date]]:
    """Each test that fails in the newest result, with the recent days on which it failed."""
    out: dict[str, list[date]] = {}
    for key in TEST_KEYS:
        days = sorted(((day, _names(row.get("failed"))) for row in _entries(history, key)
                       if row.get("status") == "done" and (day := _day(row.get("date")))
                       and today - day <= timedelta(days=TEST_DAYS)), key=lambda item: item[0])
        if not days or today - days[-1][0] > timedelta(days=FRESH_DAYS):
            continue
        for name in days[-1][1]:
            failed_on = [day for day, failed in days if name in failed]
            if len(failed_on) >= 2:
                out[name] = failed_on
    return out


def rental_health_incidents(*, home: Optional[Path] = None,
                            now: Optional[datetime] = None) -> list[Incident]:
    now = now or _now()
    if home is None:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    try:
        leaving = json.loads((home / "bl_offboarding.json").read_text(encoding="utf-8-sig")).get("cases") or {}
    except (OSError, ValueError, AttributeError):
        leaving = {}
    today = now.date()
    year, week, _weekday = today.isocalendar()
    out: list[Incident] = []
    for path in sorted((home / "profiles").glob(f"*/{HISTORY_FILE}")):
        profile = path.parent.name
        if profile in leaving or path.is_symlink():
            continue
        try:
            history = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(history, dict):
            continue
        found = {}
        if mail := _mail_problem(history, today):
            found["mail"] = mail
        for name, days in _failing_tests(history, today).items():
            found[f"test-{name}"] = (f"the daily test «{name}» fails, on {len(days)} days of the last "
                                     f"{TEST_DAYS} ({', '.join(map(str, days))})")
        out += [Incident(
            id=f"rental-health:{profile}:{what}:{year}-W{week:02d}",
            kind="rental_health",
            title=f"{profile}: {problem}",
            detail="Found by Website Maintenance on the customer's site. The customer may not know.",
            handoff=(f"in the Hermes container: `cat {path}` for every result, and the newest file of "
                     f"the Website Maintenance job in {path.parent}/cron/output for the error text"),
        ) for what, problem in found.items()]
    return out
