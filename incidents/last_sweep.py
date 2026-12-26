"""``last-sweep.json``: every incident one sweep found, for the owner's ``/estado`` and
``/control`` pages.

The sweep's own state keeps only the ids it already alerted on (dedup), so without this file
nothing records what is wrong right now. ``hermes_cli/bl_status.py`` and ``bl_control.py`` read it.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Sequence

logger = logging.getLogger(__name__)


_KEY_FIELDS = ("limit", "limit_remaining", "limit_reset", "usage_daily", "usage_weekly", "usage_monthly")


def _spend(records: list[tuple]) -> list[dict]:
    """Each OpenRouter key's figures by who holds it, never the key nor OpenRouter's label for it."""
    out = []
    for holders, data in records:
        row: dict = {"holders": list(holders), "answered": isinstance(data, dict)}
        if isinstance(data, dict):
            row.update({f: data.get(f) for f in _KEY_FIELDS})
        elif data is not None:
            row["refused"] = data
        out.append(row)
    return out


def write_last_sweep(path: Path, now: datetime, incidents: list, dependency_alerts: int,
                     openrouter: Sequence[tuple] = ()) -> None:
    """Every incident this sweep found (not only new ones), for the owner's /estado page.
    Written atomically; a failure is logged and never breaks the sweep."""
    try:
        payload = {
            "at": now.isoformat(),
            "incidents": [
                {
                    f: (str(getattr(i, f, "") or "")[:600] if f == "detail" else str(getattr(i, f, "") or ""))
                    for f in ("id", "kind", "title", "detail", "handoff")
                }
                for i in incidents
            ],
            "dependency_alerts": dependency_alerts,
            "openrouter": _spend(list(openrouter)),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, ensure_ascii=False)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception:
        logger.warning("Could not write %s", path, exc_info=True)
