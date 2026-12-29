"""Where the daily figures of each project are kept: one file per site host (fork-owned).

``<home>/project-metrics/<host>.json``, written by ``collect.py``; ``chats/<host>.json``, written when
the lead bot reports (``chats.py``); and ``visits/<host>.json``, when our own web does (``visits.py``).
Separate files because different processes write them.

    {"series": {"orders": {"2026-12-27": 2, "2026-12-28": 0}},
     "followers": {"instagram": {"2026-12-28": 120}},
     "sources": {"site": {"at": "2026-12-28T10:00:00+00:00", "error": ""}},
     "daily": {"pages": {"2026-12-28": {"/": [12]}}, "products": {"2026-12-28": {"Mesa": [2, 9000]}}},
     "tables": {"pages": {"2026-11": [["/", 310]]}, "google_queries": {"recent": [["mesas", 4, 90, 7.2]]}},
     "posts": {"https://…": {"red": "instagram", "fecha": "2026-12-20", "alcance": 90}},
     "articles": {"https://…": {"titulo": "…", "fecha": "2026-12-20"}}}

``daily`` is what each day was made of; ``tables`` the same already added up for a month, or for the
last 30 days (``recent``) when it comes that way from Google.

A day a source answered for is written even when it is 0. A day absent from a series is a day nobody
counted, which the page shows as «sin datos», never as 0. Only counts, money and what is public (our
posts, articles, pages, product names) or already without a person (Google's searches): no name,
address or text of a customer ever gets here.

Brais, 2026-12-29: the history of biglobster.top is kept for good, a customer's ``KEEP_DAYS``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping

FOLDER = "project-metrics"
CHATS = "chats"
VISITS = "visits"
PARTS = ("", CHATS, VISITS)
OWN_HOST = "biglobster.top"
KEEP_DAYS = 400  # a customer's; ours has no end
DAILY_DAYS = 70  # so this month and the last one can always be added up again
MONTH_ROWS = 200
RECENT = "recent"
KINDS = ("series", "followers", "sources", "daily", "tables", "posts", "articles")
_HOST = re.compile(r"[a-z0-9.-]{1,253}")


def path(home: Path, host: str, part: str = "") -> Path:
    if not _HOST.fullmatch(host):
        raise ValueError(f"not a host: {host!r}")
    return home / FOLDER / part / f"{host}.json"


def files(home: Path, host: str) -> list[Path]:
    return [path(home, host, part) for part in PARTS]


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def read(file: Path) -> dict:
    """The file; ``{}`` when it is not there. Raises ``ValueError`` or ``OSError`` when it cannot be read."""
    try:
        data = json.loads(file.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{file.name} is not an object")
    return data


def load(home: Path, host: str) -> dict:
    """The files of a project as one."""
    merged: dict[str, dict] = {kind: {} for kind in KINDS}
    for file in files(home, host):
        data = read(file)
        for key, into in merged.items():
            into.update(_dict(data.get(key)))
    return merged


def hosts(home: Path) -> list[str]:
    folder = home / FOLDER
    return sorted({f.stem for where in (folder / part for part in PARTS) if where.is_dir() for f in where.glob("*.json")
                   if _HOST.fullmatch(f.stem)})


def save(file: Path, data: dict) -> None:
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{file.name}.", suffix=".tmp", dir=file.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def oldest(host: str, today: date) -> str:
    """Days up to this one are let go; "" when none ever is."""
    return "" if host == OWN_HOST else (today - timedelta(days=KEEP_DAYS)).isoformat()


def add(data: dict, kind: str, found: Mapping[str, Mapping[str, float]], drop: str, keep_highest: bool = False) -> None:
    """Put ``{name: {day: figure}}`` into ``data[kind]``; a day counted again is replaced and those up to ``drop`` go.

    ``keep_highest``: a customer may delete a message or an order from their panel, which must not
    lower what already happened."""
    kinds = data.setdefault(kind, {})
    for name, by_day in found.items():
        kept = _dict(kinds.get(name))
        for day, value in by_day.items():
            kept[day] = max(value, kept.get(day, 0)) if keep_highest else value
        kinds[name] = {day: kept[day] for day in sorted(kept) if day > drop}


def add_table(data: dict, name: str, period: str, rows: list[list], drop: str) -> None:
    """The rows of a month (``2026-12``) or of ``RECENT``. A month goes when all its days would."""
    kept = data.setdefault("tables", {}).setdefault(name, {})
    kept[period] = rows
    for month in [m for m in kept if m != RECENT and m < drop[:7]]:
        del kept[month]


def add_up(days: Iterable[Mapping[str, list]]) -> list[list]:
    """``[[label, figure, …], …]`` of several days together, the first figure deciding the order."""
    found: dict[str, list] = {}
    for by_label in days:
        for label, figures in by_label.items():
            found[label] = [a + b for a, b in zip(found.get(label, [0] * len(figures)), figures, strict=True)]
    return sorted(([label, *figures] for label, figures in found.items()), key=lambda row: (-row[1], row[0]))


def add_daily(data: dict, name: str, found: Mapping[str, Mapping[str, list]], today: date, drop: str) -> None:
    """What each day was made of. Past ``DAILY_DAYS`` only each month's table is left."""
    days = data.setdefault("daily", {}).setdefault(name, {})
    days.update(found)
    first = (today - timedelta(days=DAILY_DAYS)).isoformat()
    # A month is added up while all its days are here; after that its table stays as it is.
    for month in {day[:7] for day in days if f"{day[:7]}-01" >= first or day[:7] not in data.get("tables", {}).get(name, {})}:
        add_table(data, name, month, add_up(by_label for day, by_label in days.items() if day[:7] == month)[:MONTH_ROWS], drop)
    for day in [day for day in days if day < first]:
        del days[day]
