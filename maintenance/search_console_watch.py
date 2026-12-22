#!/usr/bin/env python3
"""Weekly Search Console watch for every site we look after.

Runs with no agent and no model: Hermes cron executes this file by path on Mondays and
delivers its stdout to Telegram. For every property BigLobster's read-only service account
can see it compares the impressions of the last seven complete days with the average week
of the four before them, and warns at half or less.

It also leaves each rented site the list of its pages Google already shows, with the
searches they appear for (``google_pages.json`` in the rental's home, read by the agents
through ``bl_site_publish`` ``site_focus``), and keeps our own weekly record of every
site, first snapshot included, in ``<hermes home>/search-console/<host>.json``.

The key never leaves this process: rentals get the resulting list, not the credential
(``GSC_SERVICE_ACCOUNT_B64`` is in ``TENANT_EXCLUDE``, hermes_cli/fork_ext/env_pins.py).

An alert is a reason to look, not a diagnosis: Christmas, a Google update or a page that
stopped being news all look the same here. What this does not see: a site whose owner has
not added our account, and the last three days, which Google has not finished counting.

WHY A SCRIPT RUN BY PATH: the cron sandbox forbids ``python -c`` and this folder is not a
package: `.venv/bin/python maintenance/search_console_watch.py`.

Exit codes: 0 with or without alerts (they are the message). 1 only when it could not read
Search Console at all, so Hermes alerts "watchdog script failed".
"""

import importlib.util
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parents[1]

LAG_DAYS = 3
BASELINE_WEEKS = 4
ALERT_RATIO = 0.5
# Below this the average week is noise: a new site going from 12 impressions to 5 is not a drop.
MIN_WEEKLY_IMPRESSIONS = 50
PAGES_DAYS = 90
MAX_PAGES = 50
MAX_QUERIES = 5
QUERY_ROWS = 5000
GOOGLE_FILE = "google_pages.json"  # tools/site_adapters/writing_pace.py reads it
HISTORY_WEEKS = 104
_HOST = re.compile(r"^[a-z0-9.-]{1,253}$")


@dataclass
class Week:
    """One site's last seven days against its usual week."""

    impressions: int
    clicks: int
    usual_impressions: float
    end: date

    @property
    def enough(self) -> bool:
        return self.usual_impressions >= MIN_WEEKLY_IMPRESSIONS

    @property
    def dropped(self) -> bool:
        return self.enough and self.impressions <= self.usual_impressions * ALERT_RATIO


def host_of(url: str) -> str:
    """The bare host of a site URL or a Search Console property (``sc-domain:`` included)."""
    if url.startswith("sc-domain:"):
        host = url.removeprefix("sc-domain:")
    else:
        host = urlparse(url if "://" in url else f"https://{url}").hostname or ""
    host = host.lower().removeprefix("www.")
    return host if _HOST.match(host) else ""


def _rows(request, prop: str, start: date, end: date, dimensions: list[str], limit: int) -> list[dict]:
    answer = request("POST", f"/sites/{quote(prop, safe='')}/searchAnalytics/query", {
        "startDate": start.isoformat(), "endDate": end.isoformat(),
        "dimensions": dimensions, "rowLimit": limit, "type": "web",
    })
    return answer.get("rows") or []


def properties(request) -> dict[str, str]:
    """``{host: property}`` for everything the account can read; a domain property wins."""
    found: dict[str, str] = {}
    for entry in request("GET", "/sites").get("siteEntry") or []:
        prop = str(entry.get("siteUrl") or "")
        host = host_of(prop)
        if not host or entry.get("permissionLevel") == "siteUnverifiedUser":
            continue
        if host not in found or prop.startswith("sc-domain:"):
            found[host] = prop
    return found


def measure(request, prop: str, today: date) -> Week:
    """The last complete week against the average of the four before it."""
    end = today - timedelta(days=LAG_DAYS)
    week_start = end - timedelta(days=6)
    start = week_start - timedelta(days=7 * BASELINE_WEEKS)
    now_impressions = now_clicks = before = 0
    for row in _rows(request, prop, start, end, ["date"], 100):
        day = date.fromisoformat(row["keys"][0])
        if day >= week_start:
            now_impressions += int(row.get("impressions") or 0)
            now_clicks += int(row.get("clicks") or 0)
        else:
            before += int(row.get("impressions") or 0)
    return Week(now_impressions, now_clicks, before / BASELINE_WEEKS, end)


def google_pages(request, prop: str, today: date) -> dict:
    """The site's pages Google shows, most seen first, each with its main searches."""
    end = today - timedelta(days=LAG_DAYS)
    start = end - timedelta(days=PAGES_DAYS - 1)
    pages: list[dict] = [{"url": row["keys"][0], "impressions": int(row.get("impressions") or 0),
                          "clicks": int(row.get("clicks") or 0), "searches": []}
                         for row in _rows(request, prop, start, end, ["page"], MAX_PAGES)]
    by_url = {page["url"]: page for page in pages}
    for row in _rows(request, prop, start, end, ["page", "query"], QUERY_ROWS):
        url, query = row["keys"]
        page = by_url.get(url)
        if page and len(page["searches"]) < MAX_QUERIES:
            page["searches"].append(" ".join(str(query).split())[:120])
    return {"from": start.isoformat(), "to": end.isoformat(), "pages": pages}


def rentals(root: Path) -> tuple[dict[str, Path], list[str]]:
    """``({host: profile home}, shared hosts)`` from each profile's ``BL_SITE_URL``.

    A rental can edit its own ``.env``, so a host two profiles claim gets no list at all:
    otherwise one client's agent could name another's site and read its searches.
    """
    homes: dict[str, list[Path]] = {}
    folder = root / "profiles"
    for home in sorted(folder.iterdir()) if folder.is_dir() else []:
        try:
            lines = (home / ".env").read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for line in lines:
            key, _, value = line.partition("=")
            host = host_of(value.strip().strip("'\"")) if key.strip() == "BL_SITE_URL" else ""
            if host:
                homes.setdefault(host, []).append(home)
                break
    return ({host: found[0] for host, found in homes.items() if len(found) == 1},
            sorted(host for host, found in homes.items() if len(found) > 1))


def write_json(path: Path, data: dict) -> None:
    """Replace ``path`` whole. The rename replaces a symlink a tenant may have planted there
    instead of writing through it."""
    fd, tmp = tempfile.mkstemp(prefix=".search-console.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def remember(root: Path, host: str, week: Week, pages: dict) -> bool:
    """Add the week to our own record of the site; True the first time we see it.

    The first record keeps the pages too: the starting point to compare a client against."""
    folder = root / "search-console"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / f"{host}.json"
    try:
        data: dict = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        data = {}
    history: list[dict] = data.get("weeks") or []
    first = "first" not in data
    row = {"week_end": week.end.isoformat(), "impressions": week.impressions, "clicks": week.clicks}
    if first:
        data = {"first": {**row, "usual_impressions": round(week.usual_impressions), "pages": pages}, "weeks": []}
    weeks = [old for old in history if old.get("week_end") != row["week_end"]]
    data["weeks"] = [*weeks, row][-HISTORY_WEEKS:]
    write_json(path, data)
    return first


def _number(value: float) -> str:
    return f"{round(value):,}".replace(",", ".")


def _reason(error: Exception) -> str:
    """A short cause for the message: never the body Google answered."""
    found = re.search(r"\b(4\d\d|5\d\d)\b", str(error))
    return f"error {found.group(1)}" if found else type(error).__name__


def run(request, root: Path, today: date) -> str:
    """Check every site and return the Telegram message."""
    seen = properties(request)
    homes, shared = rentals(root)
    drops, quiet, failed, new, fine = [], [], [], [], 0
    for host, prop in sorted(seen.items()):
        try:
            week = measure(request, prop, today)
            pages = google_pages(request, prop, today)
            if host in homes:
                write_json(homes[host] / GOOGLE_FILE, {"measured_at": today.isoformat(), **pages})
            if remember(root, host, week, pages):
                new.append(host)
        except (RuntimeError, OSError, KeyError, ValueError) as error:  # requests' errors are OSError
            failed.append(f"{host} ({_reason(error)})")
            continue
        if week.dropped:
            percent = round(100 * (1 - week.impressions / week.usual_impressions))
            drops.append(f"• {host}: {_number(week.impressions)} impresiones en la semana hasta el "
                         f"{week.end:%d/%m}, frente a {_number(week.usual_impressions)} de media (−{percent} %)")
        elif week.enough:
            fine += 1
        else:
            quiet.append(host)
    missing = sorted(set(homes) - set(seen))
    lines = []
    if drops:
        lines += ["🔻 Caída en Google", *drops,
                  "Conviene mirarlo esta semana. Puede ser Navidad o un cambio de Google: el aviso no dice la causa."]
    else:
        lines.append(f"✅ Google, semana en orden: {fine} de {len(seen)} webs con visibilidad normal y ninguna caída.")
    if quiet:
        lines.append("Con muy pocos datos para comparar: " + ", ".join(quiet))
    if new:
        lines.append("Primera medición guardada: " + ", ".join(new))
    if missing:
        lines.append("Clientes sin acceso a Search Console: " + ", ".join(missing))
    if shared:
        lines.append("⚠️ Web asignada a más de un perfil, sin lista de páginas: " + ", ".join(shared))
    if failed:
        lines.append("⚠️ No se pudo leer: " + ", ".join(failed))
    return "\n".join(lines)


def search_console():
    """The read-only request function of our own Search Console server, loaded by path: one
    place holds the credential code (``optional-mcps/gsc/server.py``, not a package)."""
    spec = importlib.util.spec_from_file_location("gsc_server", ROOT / "optional-mcps" / "gsc" / "server.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("optional-mcps/gsc/server.py is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._request


def main() -> int:
    root = Path(os.environ.get("HERMES_HOME") or "/opt/data")
    try:
        message = run(search_console(), root, datetime.now(UTC).date())
    except (RuntimeError, OSError) as error:
        print(f"⚠️ La revisión semanal de Search Console no pudo empezar ({_reason(error)}).")
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
