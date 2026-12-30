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
their own site; articles, from the site or, ours, from its feeds; what the AI cost and whether each
site answered, from the hourly watcher's history. Two come on their own: chats, from the lead bot (``chats.py``), and the visits of
biglobster.top, from its web (``visits.py``).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, NamedTuple

from cron.fork_ext.run_days import DAY_ZONE
from hermes_cli.bl_metrics import sources, store
from hermes_cli.profile_env import load_env_file

_log = logging.getLogger(__name__)

EVERY_HOURS = 6
MARK = ".last-run"
USER_AGENT = "BigLobster-Metrics/1.0"


def _reason(error: Exception) -> str:
    """A short cause. Never the text of an error, which could quote an address or a key."""
    return str(error) if isinstance(error, sources.SourceError) else type(error).__name__


class Project:
    """One host's file, open while its sources answer."""

    def __init__(self, home: Path, host: str, today: date, now: datetime) -> None:
        self.file, self.today, self.now, self.drop = store.path(home, host), today, now, store.oldest(host, today)
        self.data = store.read(self.file)

    def take(self, source: str, read: Callable[[], Any], keep_highest: bool = False) -> bool:
        """Store what ``read`` gives, daily figures alone or with followers; False when it gave nothing."""
        note = self.data.setdefault("sources", {}).setdefault(source, {})
        try:
            found = read()
            series, followers = found if isinstance(found, tuple) else (found, {})
            store.add(self.data, "series", series, self.drop, keep_highest)
            store.add(self.data, "followers", followers, self.drop)
        except sources.NotCounted:
            del self.data["sources"][source]
            return False
        except Exception as error:  # health: allow BLE001 -- one source down must not cost the others
            _log.warning("metrics: %s of %s failed: %s", source, self.file.stem, _reason(error))
            note["error"] = _reason(error)
            return False
        note.update(at=self.now.isoformat(), error="")
        return True

    def daily(self, source: str, read: Callable[[], Any]) -> None:
        """``take`` for what costs many requests: once a day, again sooner only if it failed."""
        note = self.data.get("sources", {}).get(source, {})
        if note.get("error") or not str(note.get("at") or "").startswith(f"{self.now:%Y-%m-%d}"):
            self.take(source, read)

    def google(self, account: Account) -> None:
        self.take("google", lambda: account.days(self.today))
        clicks = self.data.get("series", {}).get("google_clicks")
        if clicks:
            self.daily("google_tables", lambda: self._google_tables(account, date.fromisoformat(min(clicks)), date.fromisoformat(max(clicks))))

    def _google_tables(self, account: Account, first: date, last: date) -> sources.Series:
        for name, period, rows in account.tables(self.file.stem, first, last, self.data.get("google_settled", "")):
            store.add_table(self.data, name, period, rows, self.drop)
        self.data["google_settled"] = f"{last:%Y-%m}"
        return {}

    def visits(self, get: Callable[[str], Any]) -> sources.Series:
        days = sources.visits(get)
        store.add_daily(self.data, "pages", {day: found.pages for day, found in days.items() if found.pages}, self.today, self.drop)
        series: sources.Series = {}
        for day, found in days.items():
            for name, count in found.series.items():
                series.setdefault(name, {})[day] = count
        return series

    def articles(self, found: tuple[dict, sources.Series]) -> sources.Series:
        self.data["articles"], series = found
        return series

    def products(self, get: Callable[[str], Any]) -> sources.Series:
        counted = set(self.data.get("orders_opened", []))
        found, read = sources.products(get, self.today, counted)
        kept = self.data.setdefault("daily", {}).setdefault("products", {})
        for day, by_name in found.items():
            kept[day] = {name: figures for name, *figures in store.add_up([kept.get(day, {}), by_name])}
        for day in [day for day in kept if day <= self.drop]:
            del kept[day]
        self.data["orders_opened"] = sorted(counted | read)
        return {}

    def posts(self, found: dict[str, dict]) -> sources.Series:
        """A post too old to be read again keeps its last figures."""
        kept = self.data.setdefault("posts", {})
        for link, row in found.items():
            kept[link] = {**kept.get(link, {}), **row}
        return {}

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


class Account(NamedTuple):
    """One site as Search Console gives it to one of our accounts, or to its owner's permission."""

    request: Callable[..., dict]
    prop: str
    rows: Callable[..., list[dict]]

    def days(self, today: date) -> sources.Series:
        return sources.google(self.request, self.prop, today, self.rows)

    def tables(self, host: str, first: date, last: date, settled: str) -> Iterator[tuple[str, str, list[list]]]:
        return sources.google_tables(self.request, self.prop, self.rows, host, first, last, settled)


def _google(home: Path) -> dict[str, Account]:
    from maintenance import search_console_watch as watch

    accounts = watch.sources(home, sorted(watch.rentals(home)[0]))
    if not accounts:
        return {}
    seen, _failed = watch.readable(accounts)
    return {host: Account(request, prop, watch._rows) for host, (request, prop) in seen.items()}


def _fetch(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as answer:
        return answer.read()


def _own_sources(project: Project, home: Path) -> None:
    team = load_env_file(home / "profiles" / "team" / ".env")
    user, password = team.get("PROSPECTOR_GMAIL_USER"), team.get("PROSPECTOR_GMAIL_APP_PASSWORD")
    if user and password:
        project.take("notices", lambda: sources.own_notices(user, password, project.today), keep_highest=True)
    project.take("articles", lambda: project.articles(sources.own_articles(_fetch, project.today)))
    from plugins.shorts.social import meta, youtube

    if meta.configured():
        project.take("meta", lambda: sources.meta(project.today))
        project.daily("meta_posts", lambda: project.posts(sources.meta_posts()))
    if youtube.configured():
        project.take("youtube", lambda: sources.youtube(project.today))
        project.daily("youtube_videos", lambda: project.posts(sources.youtube_videos(project.today)))


def _site_sources(project: Project, env: Mapping[str, str]) -> None:
    url, password = (str(env.get(k) or "").strip() for k in ("BL_SITE_URL", "BL_SITE_PANEL_PASSWORD"))
    key = os.environ.get("BL_SITE_AUTOMATION_KEY", "").strip()  # ours: no rental's .env holds it
    if not password:
        return

    def get(path: str) -> Any:
        return _site_reader(url.rstrip("/"), password, key)(path)

    if project.take("site", lambda: sources.site(get, project.today), keep_highest=True):
        project.take("products", lambda: project.products(get))
        project.daily("articles", lambda: project.articles(sources.site_articles(get, project.today)))
    project.take("visits", lambda: project.visits(get))


def collect(home: Path, now: datetime) -> None:
    from hermes_cli.bl_control import customers
    from hermes_cli.bl_control_days import noted
    from maintenance.search_console_watch import rentals

    today = now.astimezone(DAY_ZONE).date()
    homes, _shared = rentals(home)
    watched, tenants = noted(home), {customer.profile for customer in customers(home)}
    try:
        google = _google(home)
    except Exception as error:  # health: allow BLE001 -- Google down must not cost the rest
        _log.warning("metrics: Search Console failed: %s", _reason(error))
        google = None
    # Only our site and the customers of today: Google may still show us the site of one who left.
    for host in sorted({store.OWN_HOST, *homes}):
        try:
            project = Project(home, host, today, now)
        except (OSError, ValueError):
            _log.warning("metrics: the file of %s cannot be read; left alone", host)
            continue
        if google is None:
            if "google" in project.data.get("sources", {}):
                project.data["sources"]["google"]["error"] = "Search Console no contestó"
        elif host in google:
            project.google(google[host])
        if host == store.OWN_HOST:
            _own_sources(project, home)
            project.take("watch", lambda: sources.watched(watched, store.OWN_HOST, lambda holder: holder not in tenants))
        else:
            _site_sources(project, load_env_file(homes[host] / ".env"))
            project.take("watch", lambda h=host: sources.watched(watched, h, lambda holder: holder == homes[h].name))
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
