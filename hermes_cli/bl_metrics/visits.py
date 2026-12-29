"""The visits of biglobster.top, as its own web counts them (fork-owned).

That web has no database: its process adds up two totals a day (``src/visits.js`` there) and reports
them every few minutes to ``POST /api/bl/visits``, signed like the shop's other notices with
``BL_RENTAL_WEBHOOK_SECRET``. The signature is the boundary; the route only stores counts. What comes
is always the running total of one process, under an id it picks at start: the last one of each id
counts and the ids are added up, so a repeated report changes nothing and a restart loses nothing.

    {"instance": "9f…", "days": {"2026-12-28": {"visits": 3, "pageviews": 8, …}}}

What a day holds is in ``counter.py``. A customer's site keeps its own count; ``sources.visits`` reads it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cron.fork_ext.run_days import DAY_ZONE
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_metrics import counter, store
from hermes_constants import get_hermes_home

_log = logging.getLogger(__name__)

router = APIRouter()
VISITS_PATH = "/api/bl/visits"
MAX_BODY_BYTES = 256 * 1024
OPEN_DAYS = 8  # one more than src/visits.js keeps; an older day is closed and keeps its sum
_INSTANCE = re.compile(r"[0-9a-f]{16}")
_lock = threading.Lock()  # two processes of the web overlap during its deploys


def _parsed(body: Any) -> tuple[str, dict[str, counter.Day]]:
    """The process and its totals; ``ValueError`` when any of it is not what the web sends."""
    instance, days = body["instance"], body["days"]
    if not isinstance(instance, str) or not _INSTANCE.fullmatch(instance) or not isinstance(days, dict) or len(days) > OPEN_DAYS:
        raise ValueError("report")
    return instance, {date.fromisoformat(day).isoformat(): counter.read_day(counts) for day, counts in days.items()}


def _store(instance: str, days: dict[str, counter.Day], now: datetime) -> None:
    today = now.astimezone(DAY_ZONE).date()
    oldest, newest = (today - timedelta(days=OPEN_DAYS - 1)).isoformat(), today.isoformat()
    file, drop = store.path(get_hermes_home(), store.OWN_HOST, store.VISITS), store.oldest(store.OWN_HOST, today)
    with _lock:
        data = store.read(file)
        kept = {day: by_id for day, by_id in data.get("instances", {}).items() if day >= oldest}
        for day, counts in days.items():
            if oldest <= day <= newest:
                kept.setdefault(day, {})[instance] = {**counts.series, "pages": counts.pages}
        data["instances"] = kept
        series: dict[str, Counter[str]] = {}
        for day, by_id in kept.items():
            for counts in by_id.values():
                for name, count in counts.items():
                    if name != "pages":
                        series.setdefault(name, Counter())[day] += count
        store.add(data, "series", series, drop)
        pages = {day: {path: times for path, *times in store.add_up(counts.get("pages", {}) for counts in by_id.values())}
                 for day, by_id in kept.items()}
        store.add_daily(data, "pages", {day: by_path for day, by_path in pages.items() if by_path}, today, drop)
        data["sources"] = {"visits": {"at": now.isoformat(), "error": ""}}
        store.save(file, data)


@router.post(VISITS_PATH)
async def own_visits(request: Request):
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={"status": "too_large"})
    secret = os.environ.get(rental.SECRET_ENV_VAR, "").strip()
    if not secret or rental._verify_signature(
            raw, request.headers.get(rental.SIGNATURE_HEADER, ""), request.headers.get(rental.TIMESTAMP_HEADER, ""), secret):
        return JSONResponse(status_code=401, content={"status": "refused"})
    try:
        instance, days = _parsed(json.loads(raw))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return JSONResponse(status_code=400, content={"status": "invalid"})
    try:
        await asyncio.to_thread(_store, instance, days, datetime.now(UTC))
    except (OSError, ValueError):
        _log.exception("visits could not be stored")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(content={"status": "ok"})
