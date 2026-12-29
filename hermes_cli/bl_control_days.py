"""What each of the last days was like, for the bars of ``/control`` (fork-owned, read-only).

A bar has six looks, and two of them mean «nothing to say»: ``idle`` is a day we know had no run,
``none`` a day nobody wrote down. Neither is ever painted green. ``part`` is a day that
was fine as far as anyone wrote down: a site with only its daily check, a group with only some of its agents.

Runs come from each store's own ledger, and past what it still holds from the watcher's
``incidents/history.json``, which also has the incidents, the hourly look at each site and the
spend. A customer's site comes from the daily check in their profile. That file is inside a
rented profile, whose agent can write it: only dates, booleans and known names are used.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import stat
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Optional
from urllib.parse import urlparse

from cron.fork_ext.run_days import RunDays, Tally, local_day, run_days, stores

_log = logging.getLogger(__name__)

DAYS = 30
SITE_FILE = "bl_site_health_history.json"  # tools/bl_site_health_tool.py
_SITE_FILE_MAX = 4_000_000
_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")
_WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")


class Cell(NamedTuple):
    day: date
    kind: str  # ok, part, warn, bad, idle, none
    words: str


class History(NamedTuple):
    days: list[date]  # oldest first, today last
    runs: dict[str, dict[date, Tally]]  # by store; a day missing here was not written down
    unreadable: list[str]  # the stores whose ledger cannot be read
    noted: dict[date, dict]  # the watcher's days
    partial: dict[str, set[date]] = {}  # by group: the days when only some of its stores wrote theirs down


def day_words(day: date) -> str:
    return f"{_WEEKDAYS[day.weekday()]} {day:%d/%m}"


def failed(tally: Counter) -> int:
    return tally["failed"] + tally["unknown"]


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def noted(home: Path) -> dict[date, dict]:
    try:
        days = _dict(json.loads((home / "incidents" / "history.json").read_text(encoding="utf-8-sig"))["days"])
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError):
        _log.warning("Could not read the watcher's history", exc_info=True)
        return {}
    found = {}
    for day, facts in days.items():
        try:
            found[date.fromisoformat(day)] = _dict(facts)
        except ValueError:
            continue
    return found


def load(home: Path, now: float) -> History:
    today = local_day(now)
    days = [today - timedelta(days=n) for n in range(DAYS - 1, -1, -1)]
    watched = noted(home)
    runs, unreadable = {}, []
    for name, store in stores(home):
        kept = {day: {job: Counter(counts) for job, counts in _dict(_dict(facts.get("runs")).get(name)).items()}
                for day, facts in watched.items() if name in _dict(facts.get("runs"))}
        try:
            live = run_days(store)
        except sqlite3.Error:
            _log.warning("Could not read the runs of %s", name, exc_info=True)
            unreadable.append(name)
            live = RunDays(None, {})
        if live.since:
            kept |= {day: live.days.get(day, {}) for day in days if day >= live.since}
        runs[name] = kept
    return History(days, runs, unreadable, watched)


def grouped(history: History, stores_of: dict[str, tuple[str, ...]], owner: Callable[[str, str], str]) -> History:
    """The same days with ``runs`` by group; ``owner(store, job)`` says whose a job is."""
    runs: dict[str, dict[date, Tally]] = {group: {} for group in stores_of}
    for store, by_day in history.runs.items():
        for day, tallies in by_day.items():
            for group, members in stores_of.items():
                if store in members:
                    runs[group].setdefault(day, {})
            for job, tally in tallies.items():
                runs.setdefault(owner(store, job), {}).setdefault(day, {})[job] = tally
    partial = {group: {day for day in runs[group] if any(day not in history.runs[m] for m in members if m in history.runs)}
               for group, members in stores_of.items()}
    unreadable = [group for group, members in stores_of.items() if any(m in history.unreadable for m in members)]
    return history._replace(runs=runs, partial=partial, unreadable=unreadable)


# ── runs ────────────────────────────────────────────────────────────────────

def _run_cell(day: date, tally: Optional[Counter]) -> Cell:
    if tally is None:
        return Cell(day, "none", "sin datos guardados")
    good, wrong, missed = tally["completed"], failed(tally), tally["missed"]
    if not good + wrong + missed:
        busy = tally["claimed"] + tally["running"]
        return Cell(day, "ok" if busy else "idle", "trabajando" if busy else "sin ejecuciones")
    words = f"{good} bien, {wrong} mal" + (f", {missed} sin salir" if missed else "")
    kind = "bad" if wrong and wrong >= good else "warn" if wrong or missed else "ok"
    return Cell(day, kind, words)


def run_cells(history: History, store: str, job_id: Optional[str] = None) -> list[Cell]:
    """A store's days or a group's, or one agent's."""
    kept = history.runs.get(store, {})
    cells = []
    for day in history.days:
        tallies = kept.get(day)
        if tallies is not None:
            tallies = sum(tallies.values() if job_id is None else [tallies.get(job_id, Counter())], Counter())
        cell = _run_cell(day, tallies)
        if job_id is None and tallies is not None and day in history.partial.get(store, ()):
            cell = Cell(day, "part" if cell.kind == "ok" else "none" if cell.kind == "idle" else cell.kind,
                        f"{cell.words}; faltan los datos de parte de sus agentes")
        cells.append(cell)
    return cells


def run_share(history: History, store: str, job_id: Optional[str] = None) -> Optional[float]:
    """How many of the runs in the window ended well, 0 to 1; None without runs."""
    good = wrong = 0
    for day in history.days:
        for job, tally in history.runs.get(store, {}).get(day, {}).items():
            if job_id in (None, job):
                good, wrong = good + tally["completed"], wrong + failed(tally)
    return good / (good + wrong) if good + wrong else None


# ── incidents, sites and spend, from the watcher ────────────────────────────

def incidents_on(history: History, day: date) -> Optional[list[dict]]:
    """None when no sweep ran that day."""
    facts = history.noted.get(day, {})
    return [i for i in _dict(facts.get("incidents")).values() if isinstance(i, dict)] if facts.get("sweeps") else None


def incident_cells(history: History) -> list[Cell]:
    cells = []
    for day in history.days:
        found = incidents_on(history, day)
        if found is None:
            cells.append(Cell(day, "none", "sin datos guardados"))
        else:
            words = "1 incidencia" if len(found) == 1 else f"{len(found)} incidencias" if found else "sin incidencias"
            cells.append(Cell(day, "warn" if found else "ok", words))
    return cells


def watched_sites(history: History) -> list[str]:
    return sorted({name for day in history.days for name in _dict(history.noted.get(day, {}).get("sites"))}, key=str.lower)


def watched_as(history: History, url: str) -> str:
    """What the hourly look calls the site at ``url``; empty when it does not look at it."""
    try:
        host = (urlparse(url).hostname or "").removeprefix("www.")
    except ValueError:  # a profile's own .env can hold anything
        return ""
    return next((name for day in reversed(history.days) for name, site in _dict(history.noted.get(day, {}).get("sites")).items()
                 if host and _dict(site).get("host") == host), "")


def watched_cells(history: History, names: Iterable[str]) -> list[Cell]:
    """The hourly look at one site, or at several together."""
    names, cells = list(names), []
    for day in history.days:
        sites = _dict(history.noted.get(day, {}).get("sites"))
        looks = {n: (int(sites[n].get("checked") or 0), int(sites[n].get("down") or 0)) for n in names if n in sites}
        checked, down = (sum(pair[i] for pair in looks.values()) for i in (0, 1))
        if not checked:
            cells.append(Cell(day, "none", "sin datos guardados"))
            continue
        fallen = [n for n, (_all, wrong) in looks.items() if wrong]
        long = any(wrong * 4 >= total for total, wrong in looks.values() if wrong)
        words = f"{down} de {checked} revisiones sin respuesta" if down else f"{checked} revisiones, todas bien"
        if fallen and len(names) > 1:
            words += f": {', '.join(fallen[:3])}" + (f" y {len(fallen) - 3} más" if len(fallen) > 3 else "")
        cells.append(Cell(day, "bad" if long else "warn" if down else "ok", words))
    return cells


def spend_on(history: History, day: date) -> Optional[dict[str, float]]:
    """``{key holder: dollars}``; None when nobody wrote it down."""
    spend = history.noted.get(day, {}).get("spend")
    return {str(k): float(v) for k, v in spend.items() if isinstance(v, (int, float))} if isinstance(spend, dict) else None


# ── a customer's site, from its own daily check ─────────────────────────────

def _site_file(profile: Path) -> dict:
    path = profile / SITE_FILE
    try:
        info = path.lstat()  # never a link: the tenant could point it anywhere
        if not stat.S_ISREG(info.st_mode) or info.st_size > _SITE_FILE_MAX:
            return {}
        return _dict(json.loads(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, RecursionError):
        return {}


def _rows(data: dict, key: str) -> list[dict]:
    rows = data.get(key)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


_WORSE = ("none", "part", "ok", "warn", "bad")


def site_cells(history: History, profile: Path, probed_as: str = "") -> list[Cell]:
    """The daily check, and with ``probed_as`` the hourly look at the same site too."""
    daily = _daily_cells(history, profile)
    if not probed_as:
        return daily
    cells = []
    for check, look in zip(daily, watched_cells(history, [probed_as]), strict=True):
        if look.kind == "none":
            cells.append(check)
        elif check.kind in ("none", "part"):  # the hourly look says more
            cells.append(look)
        else:
            cells.append(Cell(check.day, max(check.kind, look.kind, key=_WORSE.index), f"{check.words}; {look.words}"))
    return cells


def _daily_cells(history: History, profile: Path) -> list[Cell]:
    data = _site_file(profile)
    up: dict[date, bool] = {}
    wrong: dict[date, set[str]] = {}
    for run in _rows(data, "runs"):
        try:
            day = local_day(datetime.fromisoformat(str(run.get("at"))).timestamp())
        except (ValueError, OverflowError, OSError):
            continue
        up[day] = up.get(day, True) and run.get("all_up") is True
    for key in ("daily_tests", "daily_critical"):
        for row in _rows(data, key):
            names = row.get("failed")
            if row.get("status", "done") != "done" or not isinstance(names, list):
                continue
            try:
                day = date.fromisoformat(str(row.get("date")))
            except ValueError:
                continue
            wrong.setdefault(day, set()).update(n for n in names if isinstance(n, str) and _NAME.fullmatch(n))
    cells = []
    for day in history.days:
        if day not in up and day not in wrong:
            cells.append(Cell(day, "none", "sin revisión"))
        elif up.get(day) is False:
            cells.append(Cell(day, "bad", "alguna página no respondió"))
        elif names := sorted(wrong.get(day, ())):
            cells.append(Cell(day, "warn", "falló " + ", ".join(n.replace("_", " ") for n in names[:4])))
        else:
            cells.append(Cell(day, "part", "bien en la revisión diaria; el resto del día no consta"))
    return cells
