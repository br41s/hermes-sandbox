"""How many conversations each chat had a day, as the lead bot counts them (fork-owned).

The bot (``scripts/whatsapp-lead-bot/src/stats.js``) is the only one that can read Chatwoot, so it
reports every few hours: ``POST /api/bl/chat/stats``. The route is public and its signature is the
boundary, with the registry's own secret (``BL_CHAT_REGISTRY_SECRET``): ``X-BL-Chat-Signature``
over ``"<t>.POST.<path>.<sha256 of the body>"``. Counts by day and channel only.

    {"accounts": [{"site": "https://x.com", "days": {"2026-12-27": {"web": 3, "whatsapp": 1}}}]}
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cron.fork_ext.run_days import DAY_ZONE
from hermes_cli import bl_chat_registry as registry
from hermes_cli.bl_metrics import store
from hermes_cli.bl_purge import host_of
from hermes_constants import get_hermes_home

_log = logging.getLogger(__name__)

router = APIRouter()
STATS_PATH = "/api/bl/chat/stats"
MAX_BODY_BYTES = 256 * 1024
MAX_DAYS = 60
CHANNELS = ("web", "whatsapp", "facebook", "instagram", "other")


def _parsed(body: Any) -> dict[str, dict[str, dict[str, int]]]:
    """``{host: {series: {day: count}}}``; ``ValueError`` when any of it is not what the bot sends."""
    accounts = body.get("accounts") if isinstance(body, dict) else None
    if not isinstance(accounts, list):
        raise ValueError("accounts")
    found: dict[str, dict[str, dict[str, int]]] = {}
    for account in accounts:
        host, days = host_of(str(account["site"])), account["days"]
        if not host or not isinstance(days, dict) or len(days) > MAX_DAYS:
            raise ValueError("account")
        series = found.setdefault(host, {})
        for day, counts in days.items():
            date.fromisoformat(day)
            for channel in CHANNELS:
                count = counts.get(channel, 0)
                if type(count) is not int or not 0 <= count < 10**6:
                    raise ValueError("count")
                by_day = series.setdefault(f"chats_{channel}", {})
                by_day[day] = by_day.get(day, 0) + count  # two accounts may serve one site
    return found


def _store(found: dict[str, dict[str, dict[str, int]]], now: datetime) -> None:
    home, today = get_hermes_home(), now.astimezone(DAY_ZONE).date()
    for host, series in found.items():
        file = store.path(home, host, store.CHATS)
        data = store.read(file)
        store.add(data, "series", series, store.oldest(host, today))
        data["sources"] = {"chats": {"at": now.isoformat(), "error": ""}}
        store.save(file, data)


@router.post(STATS_PATH)
async def chat_stats(request: Request):
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            return JSONResponse(status_code=413, content={"status": "too_large"})
    signed = f"POST.{STATS_PATH}.{hashlib.sha256(raw).hexdigest()}"
    if not registry._signature_ok(request.headers.get(registry.SIGNATURE_HEADER, ""), registry._secret(), time.time(), signed):
        return JSONResponse(status_code=401, content={"status": "refused"})
    try:
        found = _parsed(json.loads(raw))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return JSONResponse(status_code=400, content={"status": "invalid"})
    try:
        await asyncio.to_thread(_store, found, datetime.now(UTC))
    except (OSError, ValueError):
        _log.exception("chat stats could not be stored")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(content={"status": "ok"})
