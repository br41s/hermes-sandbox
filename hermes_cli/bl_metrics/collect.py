"""Collect every project's daily figures: ``python -m hermes_cli.bl_metrics.collect`` (fork-owned).

No agent and no model. The hourly watcher's script (``incident_sweep.sh``, §5c of
``03-biglobster-config``) runs it after the sweep with ``--if-due``, so it works at most every
``EVERY_HOURS`` and needs no job of its own. It prints nothing on stdout, which is the watcher's
message to Telegram; what went wrong is in ``project-metrics/last-run.log``. Each source fails on its own: what it could not read stays as it was, and the
page says so.

Where each figure comes from: Google clicks, from the accounts the weekly Search Console watch
reads with; forms and orders of a customer, from their site's panel with that profile's own
password; BigLobster's, from the notices its web e-mails (counted by a script, never read by an
agent); its networks, with the keys of the main store; a customer's visits, from the counter of
their own site. Two come on their own: chats, from the lead bot (``chats.py``), and the visits of
biglobster.top, from its web (``visits.py``).
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from cron.fork_ext.run_days import DAY_ZONE
from hermes_cli.bl_metrics import sources, store
from hermes_cli.profile_env import load_env_file

_log = logging.getLogger(__name__)

OWN_HOST = "biglobster.top"
EVERY_HOURS = 6
MARK = ".last-run"


def _reason(error: Exception) -> str:
    """A short cause. Never the text of an error, which could quote an address or a key."""
    return str(error) if isinstance(error, sources.SourceError) else type(error).__name__


class Project:
    """One host's file, open while its sources answer."""

    def __init__(self, home: Path, host: str, today: date, now: datetime) -> None:
        self.file, self.today, self.now = store.path(home, host), today, now
        self.data = store.read(self.file)

    def take(self, source: str, read: Callable[[], Any], keep_highest: bool = False) -> None:
        note = self.data.setdefault("sources", {}).setdefault(source, {})
        try:
            found = read()
            series, followers = found if isinstance(found, tuple) else (found, {})
            store.add(self.data, "series", series, self.today, keep_highest)
            store.add(self.data, "followers", followers, self.today)
        except sources.NotCounted:
            del self.data["sources"][source]
            return
        except Exception as error:  # health: allow BLE001 -- one source down must not cost the others
            _log.warning("metrics: %s of %s failed: %s", source, self.file.stem, _reason(error))
            note["error"] = _reason(error)
            return
        note.update(at=self.now.isoformat(), error="")

    def save(self) -> None:
        store.save(self.file, self.data)


def _site_reader(url: str, password: str, key: str) -> Callable[[str], Any]:
    """Signed-in reads of a customer's site, with the panel password of their own profile."""
    from tools.bl_site_client import cached_token, request_json
    from tools.site_adapters.public_net import block_reason

    if not url.startswith("https://") or block_reason(url, must_resolve=True):
        raise sources.SourceError("la dirección de su web no vale")  # a rental can edit its own .env

    def login() -> str:
        answer = request_json("POST", f"{url}/api/auth/login", body={"password": password},
                              headers={"X-Automation-Key": key} if key else None)
        return str(answer["token"])

    return lambda path: request_json("GET", f"{url}{path}", token=cached_token(url, login), timeout=30)


def _google(home: Path) -> dict[str, Callable[[date], sources.Series]]:
    """``{host: read}`` for every site one of our Google accounts, or its owner's permission, can see."""
    from maintenance import search_console_watch as watch

    accounts = watch.sources(home, sorted(watch.rentals(home)[0]))
    if not accounts:
        return {}
    seen, _failed = watch.readable(accounts)
    return {host: lambda today, r=request, p=prop: sources.google(r, p, today, watch._rows)
            for host, (request, prop) in seen.items()}


def _own_sources(project: Project, home: Path) -> None:
    team = load_env_file(home / "profiles" / "team" / ".env")
    user, password = team.get("PROSPECTOR_GMAIL_USER"), team.get("PROSPECTOR_GMAIL_APP_PASSWORD")
    if user and password:
        project.take("notices", lambda: sources.own_notices(user, password, project.today), keep_highest=True)
    from plugins.shorts.social import meta, youtube

    if meta.configured():
        project.take("meta", lambda: sources.meta(project.today))
    if youtube.configured():
        project.take("youtube", lambda: sources.youtube(project.today))


def collect(home: Path, now: datetime) -> None:
    from maintenance.search_console_watch import rentals

    today = now.astimezone(DAY_ZONE).date()
    homes, _shared = rentals(home)
    try:
        google = _google(home)
    except Exception as error:  # health: allow BLE001 -- Google down must not cost the rest
        _log.warning("metrics: Search Console failed: %s", _reason(error))
        google = None
    # Only our site and the customers of today: Google may still show us the site of one who left.
    for host in sorted({OWN_HOST, *homes}):
        try:
            project = Project(home, host, today, now)
        except (OSError, ValueError):
            _log.warning("metrics: the file of %s cannot be read; left alone", host)
            continue
        if google is None:
            if "google" in project.data.get("sources", {}):
                project.data["sources"]["google"]["error"] = "Search Console no contestó"
        elif host in google:
            project.take("google", lambda read=google[host]: read(today))
        if host == OWN_HOST:
            _own_sources(project, home)
        elif host in homes:
            env = load_env_file(homes[host] / ".env")
            url, password, key = (str(env.get(k) or "").strip() for k in
                                  ("BL_SITE_URL", "BL_SITE_PANEL_PASSWORD", "BL_SITE_AUTOMATION_KEY"))
            if password:
                project.take("site", lambda u=url.rstrip("/"), p=password, k=key: sources.site(_site_reader(u, p, k), today),
                             keep_highest=True)
                project.take("visits", lambda u=url.rstrip("/"), p=password, k=key: sources.visits(_site_reader(u, p, k)))
        project.save()


def due(home: Path, now: float) -> bool:
    try:
        return now - (home / store.FOLDER / MARK).stat().st_mtime >= EVERY_HOURS * 3600 - 300
    except OSError:
        return True


def main(argv: list[str] | None = None) -> int:
    from hermes_constants import get_hermes_home

    parser = argparse.ArgumentParser(prog="python -m hermes_cli.bl_metrics.collect")
    parser.add_argument("--if-due", action="store_true", help=f"do nothing if it ran less than {EVERY_HOURS} h ago")
    args = parser.parse_args(argv)
    home = get_hermes_home()
    if args.if_due and not due(home, time.time()):
        return 0
    mark = home / store.FOLDER / MARK
    mark.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mark.touch()  # before the work: a run that hangs is not tried again every hour
    logging.basicConfig(filename=mark.with_name("last-run.log"), filemode="w", encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        collect(home, datetime.now(UTC))
    except Exception:  # health: allow BLE001 -- nobody reads this process's output; the log keeps the traceback
        _log.exception("metrics: the collection stopped halfway")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
