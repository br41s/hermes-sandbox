"""Where the daily figures of each project are kept: one file per site host (fork-owned).

``<home>/project-metrics/<host>.json``, written by ``collect.py``; ``chats/<host>.json``, written when
the lead bot reports (``chats.py``); and ``visits/<host>.json``, when our own web does (``visits.py``).
Separate files because different processes write them.

    {"series": {"orders": {"2026-12-27": 2, "2026-12-28": 0}},
     "followers": {"instagram": {"2026-12-28": 120}},
     "sources": {"site": {"at": "2026-12-28T10:00:00+00:00", "error": ""}}}

A day a source answered for is written even when it is 0. A day absent from a series is a day nobody
counted, which the page shows as «sin datos», never as 0. Only counts and money: no name, address or
text of a customer ever gets here.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

FOLDER = "project-metrics"
CHATS = "chats"
VISITS = "visits"
PARTS = ("", CHATS, VISITS)
KEEP_DAYS = 400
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
    merged: dict[str, dict] = {"series": {}, "followers": {}, "sources": {}}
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


def add(data: dict, kind: str, found: Mapping[str, Mapping[str, float]], today: date, keep_highest: bool = False) -> None:
    """Put ``{name: {day: figure}}`` into ``data[kind]``; a day counted again is replaced.

    ``keep_highest``: a customer may delete a message or an order from their panel, which must not
    lower what already happened."""
    oldest = (today - timedelta(days=KEEP_DAYS)).isoformat()
    kinds = data.setdefault(kind, {})
    for name, by_day in found.items():
        kept = _dict(kinds.get(name))
        for day, value in by_day.items():
            kept[day] = max(value, kept.get(day, 0)) if keep_highest else value
        kinds[name] = {day: kept[day] for day in sorted(kept) if day > oldest}
