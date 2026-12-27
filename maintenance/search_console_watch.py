#!/usr/bin/env python3
"""Weekly Search Console watch for every site we look after.

Runs with no agent and no model: Hermes cron executes this file by path on Mondays and
delivers its stdout to Telegram. For every property it can read it compares the impressions
of the last seven complete days with the average week of the four before them, and warns at
half or less.

Who it reads as (``sources``), all read-only: BigLobster's service account; the owner's own
Google accounts, once they sign in (``scripts/search_console_owner_link.py``); and each customer
who pressed «Dar permiso con Google», for their own site only (``tools/search_console_access.py``).

It also leaves each rented site the list of its pages Google already shows, with the
searches they appear for (``google_pages.json`` in the rental's home, read by the agents
through ``bl_site_publish`` ``site_focus``), and the codes of the products Google shows
(``google_products.json``: the Product Sheet Writer starts with those), and keeps our own weekly record of every
site, first snapshot included, in ``<hermes home>/search-console/<host>.json``.

For a rental with the SEO agent it judges each change that agent recorded
(``tools/seo_onsite.py``), once, 28 days later, against the rest of the site
(``tools/seo_learning.py``), and leaves the verdicts and the monthly totals in
``seo_results.json``: the agent never grades itself and the customer's e-mail quotes these.

No credential leaves this process: rentals get the resulting list, not the key
(``GSC_SERVICE_ACCOUNT_B64`` is in ``TENANT_EXCLUDE``, hermes_cli/fork_ext/env_pins.py).

An alert is a reason to look, not a diagnosis: Christmas, a Google update or a page that
stopped being news all look the same here. What this does not see: a site none of
those accounts can read, and the last three days, which Google has not finished counting.

WHY A SCRIPT RUN BY PATH: the cron sandbox forbids ``python -c`` and this folder is not a
package: `.venv/bin/python maintenance/search_console_watch.py`.

Exit codes: 0 with or without alerts (they are the message). 1 only when it could not read
Search Console at all, so Hermes alerts "watchdog script failed".
"""

import importlib.util
import json
import os
import re
import stat
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import search_console_access as access
from tools import seo_learning
from tools.seo_onsite import LEDGER_FILE, REDIRECCION, RESULTS_FILE
from tools.search_console_access import host_of, properties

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
PRODUCTS_FILE = "google_products.json"  # tools/bl_site_product_tool.py reads it
# A bl-site-package product page, /productos/<code>-<name>; not /productos/343/, a listing.
PRODUCT_PAGE = r"/productos/([0-9]+)-"
PRODUCT_ROWS = 25000  # Google answers by clicks, so all of them, to order by impressions
MAX_PRODUCTS = 1000
HISTORY_WEEKS = 104
SEO_MONTHS = 3  # whole months, besides the current one, in a rental's monthly totals
MAX_JUDGED = 25  # changes judged per site and run, one request each; the rest wait a week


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


def _rows(request, prop: str, start: date, end: date, dimensions: list[str], limit: int, page: str = "") -> list[dict]:
    """``page``: a regular expression the page's address must match."""
    body: dict = {"startDate": start.isoformat(), "endDate": end.isoformat(),
                  "dimensions": dimensions, "rowLimit": limit, "type": "web"}
    if page:
        body["dimensionFilterGroups"] = [{"filters": [
            {"dimension": "page", "operator": "includingRegex", "expression": page}]}]
    answer = request("POST", f"/sites/{quote(prop, safe='')}/searchAnalytics/query", body)
    return answer.get("rows") or []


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


def google_products(request, prop: str, today: date) -> list[str]:
    """The codes of the products Google shows, most seen first."""
    end = today - timedelta(days=LAG_DAYS)
    seen: Counter[str] = Counter()
    for row in _rows(request, prop, end - timedelta(days=PAGES_DAYS - 1), end, ["page"], PRODUCT_ROWS, PRODUCT_PAGE):
        found = re.search(PRODUCT_PAGE, row["keys"][0])
        if found:
            seen[found[1]] += int(row.get("impressions") or 0)
    return [sku for sku, _ in seen.most_common(MAX_PRODUCTS)]


def _own_file(path: Path) -> dict:
    """A JSON object from a rental's home; empty when missing, broken or not a plain file. A
    tenant can plant a symlink to another client's file, or a FIFO that would block this run."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="utf-8-sig") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def seo_changes(home: Path) -> list[tuple[str, date, str, str]]:
    """``(id, day, address, kind)`` of each change the rental's SEO agent recorded and that can be
    read. The tenant can write this file, so nothing in it is trusted beyond its shape."""
    found = []
    rows = _own_file(home / LEDGER_FILE).get("cambios")
    for row in rows if isinstance(rows, list) else []:
        try:
            found.append((str(row["id"])[:20], date.fromisoformat(row["fecha"]), str(row["url"])[:500], str(row["tipo"])[:20]))
        except (KeyError, TypeError, ValueError):
            continue
    return found


def _series(request, prop: str, start: date, end: date, page: str = "") -> dict[date, dict]:
    return {date.fromisoformat(row["keys"][0]): row for row in _rows(request, prop, start, end, ["date"], 1000, page)}


def _impressions(series: dict[date, dict]) -> dict[date, int]:
    return {day: int(row.get("impressions") or 0) for day, row in series.items()}


def _page_pattern(url: str) -> str:
    """The page with or without ``www.``, ``https`` and a final slash, as RE2."""
    path = re.escape(urlparse(url).path.rstrip("/"))
    return f"^https?://(www\\.)?{re.escape(host_of(url))}{path}/?$"


def seo_results(request, prop: str, host: str, home: Path, today: date) -> dict:
    """The verdict on every change old enough to have one, and the site's monthly totals."""
    changes = [c for c in seo_changes(home) if c[3] != REDIRECCION and host_of(c[2]) == host]
    known = _own_file(home / RESULTS_FILE).get("cambios")
    known = known if isinstance(known, dict) else {}
    verdicts = {number: known[number] for number, *_ in changes if isinstance(known.get(number), dict)}
    waiting = [c for c in changes if c[0] not in verdicts and seo_learning.ready(c[1], today)][:MAX_JUDGED]
    end = today - timedelta(days=LAG_DAYS)
    first_month = today.replace(day=1)
    for _ in range(SEO_MONTHS):
        first_month = (first_month - timedelta(days=1)).replace(day=1)
    margin = timedelta(days=seo_learning.WINDOW_DAYS)
    site = _series(request, prop, min([first_month, *(c[1] - margin for c in waiting)]), end)
    for number, day, url, _kind in waiting:
        page = _series(request, prop, day - margin, day + margin, _page_pattern(url))
        verdicts[number] = seo_learning.judge(_impressions(page), _impressions(site), day)
    months: dict[str, dict[str, int]] = {}
    for day, row in site.items():
        if day >= first_month:
            total = months.setdefault(day.isoformat()[:7], {"impresiones": 0, "clics": 0})
            total["impresiones"] += int(row.get("impressions") or 0)
            total["clics"] += int(row.get("clicks") or 0)
    return {"medido": end.isoformat(), "meses": months, "cambios": verdicts}


def seo_lines(homes: dict[str, Path], today: date) -> list[str]:
    """One line per rental whose SEO agent has a record: what it did and how it turned out."""
    lines = []
    for host, home in sorted(homes.items()):
        changes = seo_changes(home)
        if not (home / LEDGER_FILE).exists():
            continue
        recent = sum(day > today - timedelta(days=28) for _, day, _, _ in changes)
        verdicts = _own_file(home / RESULTS_FILE).get("cambios")
        found = [v.get("resultado") for v in verdicts.values() if isinstance(v, dict)] if isinstance(verdicts, dict) else []
        counts = [f"{found.count(key)} {label}" for key, label in (
            (seo_learning.MEJORA, "a mejor"), (seo_learning.EMPEORA, "a peor"), (seo_learning.NEUTRAL, "sin diferencia"),
            (seo_learning.SIN_DATOS, "sin datos suficientes")) if key in found]
        lines.append(f"• {host}: {recent} cambios en 28 días. Medidos: {', '.join(counts) or 'ninguno todavía'}")
    return lines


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
    if str(error) == "withdrawn":
        return "permiso retirado o caducado"
    found = re.search(r"\b(4\d\d|5\d\d)\b", str(error))
    return f"error {found.group(1)}" if found else type(error).__name__


def sources(root: Path, hosts: list[str]) -> list[tuple[str, Callable, str]]:
    """``(name, open, only host)`` for each account to read with, in the order they win a site.

    ``open()`` gives the request function. ``only host`` is "" for our own accounts and the
    customer's site for theirs: whatever else a customer's account holds is not ours to read."""
    found: list[tuple[str, Callable, str]] = []
    if os.environ.get("GSC_SERVICE_ACCOUNT_B64") or os.environ.get("GSC_SERVICE_ACCOUNT_JSON"):
        found.append(("cuenta de servicio", search_console, ""))
    own = access.owners(root)
    for name in (*own, *hosts):
        token = access.load(root, name)
        if token:
            label = name.replace(access.OWNER, "tu cuenta de Google").replace("-", " ") if name in own else name
            found.append((label, partial(access.reader, token), "" if name in own else name))
    return found


def readable(found: list[tuple[str, Callable, str]]) -> tuple[dict[str, tuple[Callable, str]], list[str]]:
    """``({host: (request, property)}, accounts that failed)``. Raises when none could be read."""
    sites: dict[str, tuple[Callable, str]] = {}
    failed = []
    for name, connect, only in found:
        if only and only in sites:
            continue  # one of our own accounts reads it already
        try:
            request = connect()
            seen = properties(request)
        except (RuntimeError, OSError, KeyError, ValueError) as error:
            failed.append(f"{name} ({_reason(error)})")
            continue
        for host, prop in seen.items():
            if not only or host == only:
                sites.setdefault(host, (request, prop))
    if len(failed) == len(found):
        raise RuntimeError(", ".join(failed) or "no account")
    return sites, failed


def run(found: list[tuple[str, Callable, str]], root: Path, today: date) -> str:
    """Check every site and return the Telegram message."""
    seen, closed = readable(found)
    homes, shared = rentals(root)
    drops, quiet, failed, new, fine = [], [], [], [], 0
    for host, (request, prop) in sorted(seen.items()):
        try:
            week = measure(request, prop, today)
            pages = google_pages(request, prop, today)
            if host in homes:
                write_json(homes[host] / GOOGLE_FILE, {"measured_at": today.isoformat(), **pages})
                if seo_changes(homes[host]):
                    write_json(homes[host] / RESULTS_FILE, seo_results(request, prop, host, homes[host], today))
                products = google_products(request, prop, today)
                if products:
                    write_json(homes[host] / PRODUCTS_FILE, {"measured_at": today.isoformat(), "skus": products})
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
    elif fine:
        lines.append(f"✅ Google, semana en orden: {fine} de {len(seen)} webs con visibilidad normal y ninguna caída.")
    else:
        lines.append("ℹ️ Google: ninguna web tiene todavía visibilidad suficiente para saber si sube o baja.")
    if quiet:
        lines.append("Con muy pocos datos para comparar: " + ", ".join(quiet))
    seo = seo_lines(homes, today)
    if seo:
        lines += ["Agente SEO en clientes", *seo]
    if new:
        lines.append("Primera medición guardada: " + ", ".join(new))
    if missing:
        lines.append("Clientes sin acceso a Search Console: " + ", ".join(missing))
    if shared:
        lines.append("⚠️ Web asignada a más de un perfil, sin lista de páginas: " + ", ".join(shared))
    if failed:
        lines.append("⚠️ No se pudo leer: " + ", ".join(failed))
    if closed:
        lines.append("⚠️ Cuentas que ya no dan acceso: " + ", ".join(closed))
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
        message = run(sources(root, sorted(rentals(root)[0])), root, datetime.now(UTC).date())
    except (RuntimeError, OSError) as error:
        print(f"⚠️ La revisión semanal de Search Console no pudo empezar ({_reason(error)}).")
        return 1
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
