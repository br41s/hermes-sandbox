"""Pool restock through the host runner (fork-owned).

The blank bl-site-package instances a paid Site Launch claims are created on Coolify, and a
Coolify token can delete every app on the server, Hermes included. So it never enters Hermes:
a root-only runner on the host (``ops/sites-runner.py``, host cron every 5 minutes) holds it.
The runner asks what to do (``POST /api/bl/ops/pending``), does it, and reports back
(``POST /api/bl/ops/result``). Both are signed like the rental webhook, with a secret of their own
(``BL_OPS_RUNNER_SECRET``). Hermes owns the state: it decides when to restock, and registers an
instance only from a report on a task it handed out. The runner never writes Hermes's files.

Restock: fewer than ``POOL_TARGET_FREE`` free instances and fewer than ``POOL_CAP`` in all → one
``create_instance`` task at a time. The hourly order sweep (``bl_connect/notices.py``) asks
``alerts()`` what the CEO must hear, once each: the runner silent for 30 minutes, restock failed
twice in a row, the pool empty for over an hour, the cap reached with the pool short.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from hermes_cli import bl_rental_webhook as rental

SECRET_ENV_VAR = "BL_OPS_RUNNER_SECRET"
OPS_FILENAME = "bl_ops_state.json"
POOL_TARGET_FREE = 3
POOL_CAP = 10
TASK_TIMEOUT_SECONDS = 1800  # a task handed out and never reported counts as one failure
RUNNER_SILENT_SECONDS = 1800
POOL_EMPTY_ALERT_SECONDS = 3600
MAX_BODY_BYTES = 8192
# Only an address of the pool's own shape is registered, whatever the report says (D2).
POOL_URL_RE = re.compile(r"^https://s-[a-z0-9]{6}\.sites\.biglobster\.top$")

router = APIRouter()


def configured() -> bool:
    return bool(os.environ.get(SECRET_ENV_VAR, "").strip())


async def _signed_json(request: Request) -> Optional[dict]:
    """The body of a request signed with the runner's secret, or None."""
    secret = os.environ.get(SECRET_ENV_VAR, "").strip()
    if not secret or not request.headers.get("content-length", "").isdigit() \
            or int(request.headers["content-length"]) > MAX_BODY_BYTES:
        return None  # refused before the body is read
    raw = await request.body()
    if not secret or len(raw) > MAX_BODY_BYTES:
        return None
    if rental._verify_signature(raw, request.headers.get(rental.SIGNATURE_HEADER, ""),
                                request.headers.get(rental.TIMESTAMP_HEADER, ""), secret):
        return None
    try:
        body = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _pool_counts() -> tuple[int, int]:
    instances = rental._load_state(rental.INSTANCES_FILENAME).get("instances") or []
    entries = [e for e in instances if isinstance(e, dict)]
    return sum(1 for e in entries if e.get("status") == "free"), len(entries)


def _expire(ops: dict, now: int) -> None:
    """A task handed out and never reported becomes a failure, so restock can try again."""
    task = ops.get("task")
    if task and task.get("status") == "running" and now - task.get("handed_at", now) > TASK_TIMEOUT_SECONDS:
        task.update(status="failed", error="no report within 30 minutes")
        ops["failures"] = ops.get("failures", 0) + 1


@router.post("/api/bl/ops/pending")
async def ops_pending(request: Request):
    if await _signed_json(request) is None:
        return JSONResponse(status_code=401, content={"status": "refused"})
    now = int(time.time())
    async with rental._state_lock:
        ops = rental._load_state(OPS_FILENAME)
        ops["runner_seen_at"] = now
        _expire(ops, now)
        free, total = _pool_counts()
        task = ops.get("task") or {}
        tasks = []
        if task.get("status") != "running" and free < POOL_TARGET_FREE and total < POOL_CAP:
            task = ops["task"] = {"id": f"create-{now}-{secrets.token_hex(3)}", "type": "create_instance",
                                  "status": "running", "handed_at": now}
            tasks.append({"id": task["id"], "type": task["type"]})
        rental._save_state(OPS_FILENAME, ops)
    return {"tasks": tasks}


@router.post("/api/bl/ops/result")
async def ops_result(request: Request):
    body = await _signed_json(request)
    if body is None:
        return JSONResponse(status_code=401, content={"status": "refused"})
    now = int(time.time())
    async with rental._state_lock:
        ops = rental._load_state(OPS_FILENAME)
        ops["runner_seen_at"] = now
        task = ops.get("task") or {}
        if task.get("status") != "running" or body.get("id") != task.get("id"):
            rental._save_state(OPS_FILENAME, ops)
            return JSONResponse(status_code=409, content={"status": "unknown_task"})  # late, replayed or stale
        site_url = str(body.get("site_url") or "").rstrip("/")
        if body.get("ok") and POOL_URL_RE.match(site_url):
            state = rental._load_state(rental.INSTANCES_FILENAME)
            instances = state.setdefault("instances", [])
            if not any(isinstance(e, dict) and e.get("site_url") == site_url for e in instances):
                instances.append({"site_url": site_url, "status": "free", "created_at": now,
                                  "coolify_uuid": str(body.get("coolify_uuid") or "")})
                rental._save_state(rental.INSTANCES_FILENAME, state)
            task.update(status="done", site_url=site_url, done_at=now)
            ops["failures"] = 0
        else:
            error = str(body.get("error") or "")[:300] or f"not a pool address: {site_url!r}"
            task.update(status="failed", error=error, coolify_uuid=str(body.get("coolify_uuid") or ""), done_at=now)
            ops["failures"] = ops.get("failures", 0) + 1
        ops["task"] = task
        rental._save_state(OPS_FILENAME, ops)
    return {"status": "recorded"}


async def alerts(now: int) -> list[str]:
    """What the CEO must hear about the pool, each once until it clears. Empty while unconfigured."""
    if not configured():
        return []
    out = []
    async with rental._state_lock:
        ops = rental._load_state(OPS_FILENAME)
        _expire(ops, now)
        free, total = _pool_counts()

        def once(flag: str, condition: bool, text: str) -> None:
            if condition and not ops.get(flag):
                out.append(text)
                ops[flag] = now
            elif not condition:
                ops.pop(flag, None)

        seen = ops.get("runner_seen_at")
        once("runner_alerted", not seen or now - seen > RUNNER_SILENT_SECONDS,
             "⚠️ Sites runner: no check-in for 30 minutes, so the pool is not restocked. On the "
             "host: tail /var/log/bl-sites-runner.log and check root's crontab.")
        task = ops.get("task") or {}
        once("failure_alerted", ops.get("failures", 0) >= 2,
             f"⚠️ Pool restock failed {ops.get('failures', 0)} times in a row. Last: {task.get('error')} "
             f"(Coolify app {task.get('coolify_uuid') or '-'}).")
        if free == 0:
            ops.setdefault("empty_since", now)
        else:
            ops.pop("empty_since", None)
        once("empty_alerted", free == 0 and now - ops.get("empty_since", now) > POOL_EMPTY_ALERT_SECONDS,
             "⚠️ The Site Launch pool has been empty for over an hour: a paid order would bounce.")
        once("cap_alerted", free < POOL_TARGET_FREE and total >= POOL_CAP,
             f"⚠️ The pool reached its cap of {POOL_CAP} instances on this server with {free} free. "
             "Upgrade the server, or rent one for customers and keep this one for us (D5).")
        rental._save_state(OPS_FILENAME, ops)
    return out


def status() -> dict[str, Any]:
    """The pool and the runner at a glance (the owner panel reads it)."""
    free, total = _pool_counts()
    ops = rental._load_state(OPS_FILENAME)
    return {"free": free, "total": total, "runner_seen_at": ops.get("runner_seen_at"),
            "task": ops.get("task"), "failures": ops.get("failures", 0)}
