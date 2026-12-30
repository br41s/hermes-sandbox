"""Pool restock through the host runner (fork-owned).

The blank bl-site-package instances a paid Site Launch claims are created on Coolify, and a
Coolify token can delete every app on the server, Hermes included. So it never enters Hermes:
a root-only runner on the host (``ops/sites-runner.py``, host cron every 5 minutes) holds it.
The runner asks what to do (``POST /api/bl/ops/pending``), does it, and reports back
(``POST /api/bl/ops/result``). Both are signed like the rental webhook, with a secret of their own
(``BL_OPS_RUNNER_SECRET``). Hermes owns the state: it decides when to restock, and registers an
instance only from a report on a task it handed out. The runner never writes Hermes's files.

Restock: fewer than ``POOL_TARGET_FREE`` free instances and fewer than ``POOL_CAP`` in all → one
``create_instance`` task at a time. Other work for the runner is queued by the code that owns it
(``queue_task``: the customer-domain step's ``add_domain`` and ``set_turnstile``,
``bl_connect/domain.py``; the Chat Assistant's ``create_chat_inbox``, ``bl_connect/chat.py``), handed
out before any restock, still one task at a time; its owner reads the outcome back with
``task_outcome``. A report may carry one secret (the chat's Agent Bot token): it is kept apart, in
``secrets`` of this 0600 file, never in the task, so ``status()`` and ``/estado`` never show it, and its
owner takes it with ``task_secret`` and drops it with ``drop_task_secret`` once stored elsewhere. The order sweep (``bl_connect/notices.py``) asks
``alerts()`` what the CEO must hear, once each: the runner silent for 30 minutes, restock failed
twice in a row, the pool empty for over an hour, the cap reached with the pool short.

Release follow-up (``redeploy_sweep``, same order sweep): pool apps have auto-deploy off, so a free
instance kept the version it was built on (1.38.1 while ``main`` was 1.39.0, 2026-12-16). Once the
reference (the canary, ``REFERENCE_URL``) runs ``main``'s version and answers set up, each FREE
instance on an older version gets one ``redeploy_app`` task, once per version. Versions come from the
host's Coolify snapshot (``ops/coolify-apps-snapshot.sh``: each app's last finished commit) and that
commit's ``package.json`` on GitHub; a blank site shows its version to nobody. Claimed and broken
instances are never touched: a customer's site follows bl-site-package's release by hand.

Cleanup (``cleanup_sweep``, same order sweep): the instance of a purged rehearsal is deleted by the
runner, and an instance out of the pool leaves the list once its Coolify app is gone. Until 2026-12-27
nothing did either: two rehearsals' apps were deleted by hand and their entries stayed as ``broken``,
counting towards ``POOL_CAP`` and reported down every day.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
import urllib.request
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_package_version import read_package_json

SECRET_ENV_VAR = "BL_OPS_RUNNER_SECRET"
OPS_FILENAME = "bl_ops_state.json"
POOL_TARGET_FREE = 3
POOL_CAP = 10
TASK_TIMEOUT_SECONDS = 1800  # a task handed out and never reported counts as one failure
RUNNER_SILENT_SECONDS = 1800
POOL_EMPTY_ALERT_SECONDS = 3600
MAX_BODY_BYTES = 8192
QUEUED_TYPES = ("add_domain", "set_turnstile", "create_chat_inbox", "redeploy_app", "create_phone_inbox",
                "create_voice_flow", "set_voice_number", "check_voice_test", "connect_whatsapp",
                # A customer who cancelled (bl_offboarding.py): the last three delete.
                "switch_voice", "delete_site", "delete_chat_account", "delete_voice")
# What a queued task's report may add to the task, by type, each checked; anything else is dropped.
_RESULT_FIELDS = {"create_chat_inbox": {
    "account_id": re.compile(r"^[1-9][0-9]{0,11}$"), "inbox_id": re.compile(r"^[1-9][0-9]{0,11}$"),
    "website_token": re.compile(r"^[A-Za-z0-9]{10,64}$"),
    "base_url": re.compile(r"^https://[a-z0-9.-]+(:[0-9]{2,5})?$")},  # Chatwoot's public origin, for the widget
    # The receptionist (bl_connect/voice.py): its Chatwoot account, its Dograh flow, its number, its test call.
    "create_phone_inbox": {"account_id": re.compile(r"^[1-9][0-9]{0,11}$"), "inbox_id": re.compile(r"^[1-9][0-9]{0,11}$")},
    "create_voice_flow": {"workflow_id": re.compile(r"^[1-9][0-9]{0,11}$")},
    "set_voice_number": {"phone_number_id": re.compile(r"^[1-9][0-9]{0,11}$"),
                         "sip_user": re.compile(r"^ali[a-z0-9]{8,40}$")},  # E3's sip_clientes.py
    "check_voice_test": {"calls": re.compile(r"^[0-9]{1,6}$")},
    # The customer's WhatsApp number (bl_connect/whatsapp.py): its inbox, and what became of its calls.
    "connect_whatsapp": {"inbox_id": re.compile(r"^[1-9][0-9]{0,11}$"), "number": re.compile(r"^\+[1-9][0-9]{7,14}$"),
                         "calls": re.compile(r"^(live|skipped|limit|unavailable|failed)$"),
                         "base_url": re.compile(r"^https://[a-z0-9.-]+(:[0-9]{2,5})?$")}}
# Fields a report may leave out: the runner on the server is updated by hand, so it can be older.
_OPTIONAL_FIELDS = {"connect_whatsapp": {"app_id": re.compile(r"^([1-9][0-9]{5,24})?$")}}  # their Meta app
# Kept in ``secrets``, never in the task: the chat's Agent Bot token, the receptionist's SIP password,
# the word Meta's webhook check expects from the customer's WhatsApp inbox.
_SECRET_RESULT = {"create_chat_inbox": "agent_bot_token", "set_voice_number": "sip_password",
                  "connect_whatsapp": "verify_token"}
_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
FINISHED_KEPT = 50  # finished queued tasks kept for their owner to read
# A queued task's secrets (the bot URL carries one; the receptionist's task carries the customer's
# OpenRouter key and its webhook secret; the WhatsApp one, their Meta token) wait in the queue, go to the runner once, then are dropped.
_NEVER_STORED = ("secret", "bot_webhook_url", "openrouter_key", "voice_webhook_secret", "whatsapp_token")
# Only an address of the pool's own shape is registered, whatever the report says (D2).
POOL_URL_RE = re.compile(r"^https://s-[a-z0-9]{6}\.sites\.biglobster\.top$")
# The release gate: bl-site-package's RELEASE.md tests every change on the canary first.
REFERENCE_URL = "https://cliente.biglobster.top"
REFERENCE_APP = "s-he6wun"  # its Coolify app (a claimed pool instance that auto-deploys main)
SNAPSHOT_FILENAME = "incidents/coolify-apps.json"  # written by the host every 10 minutes
SNAPSHOT_MAX_AGE_SECONDS = 3600
PACKAGE_JSON_URL = "https://raw.githubusercontent.com/br41s/bl-site-package/{ref}/package.json"
DELETE_RETRY_SECONDS = 6 * 3600  # a failed deletion is told once and tried again this often
_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")
_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_version_at_commit: dict[str, str] = {}  # a commit's package.json never changes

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
    # One being redeployed counts as free: it comes back, or goes broken and restock replaces it.
    return sum(1 for e in entries if e.get("status") in ("free", "updating")), len(entries)


def _expire(ops: dict, now: int) -> None:
    """A task handed out and never reported becomes a failure, so restock can try again."""
    task = ops.get("task")
    if task and task.get("status") == "running" and now - task.get("handed_at", now) > TASK_TIMEOUT_SECONDS:
        task.update(status="failed", error="no report within 30 minutes", done_at=now)
        if task.get("type") in QUEUED_TYPES:
            _keep_finished(ops, task)
        else:
            ops["failures"] = ops.get("failures", 0) + 1
            ops["restock_error"] = task["error"]


def _keep_finished(ops: dict, task: dict) -> None:
    finished = ops.setdefault("finished", {})
    finished[task["id"]] = {k: v for k, v in task.items() if k != "params"}
    for old in sorted(finished, key=lambda i: finished[i].get("done_at", 0))[:-FINISHED_KEPT]:
        finished.pop(old)
        (ops.get("secrets") or {}).pop(old, None)


def _record_result(ops: dict, task: dict, body: dict) -> None:
    """A queued task's report: its own checked fields on the task, its one secret apart."""
    ok = body.get("ok") is True
    for key, pattern in {**_RESULT_FIELDS.get(task["type"], {}), **_OPTIONAL_FIELDS.get(task["type"], {})}.items():
        value = "" if body.get(key) is None else str(body.get(key))  # a count of 0 is a value
        if ok and pattern.match(value):
            task[key] = value
    secret_key = _SECRET_RESULT.get(task["type"])
    secret = str(body.get(secret_key) or "") if secret_key else ""
    if ok and secret_key and _SECRET_RE.match(secret):
        ops.setdefault("secrets", {})[task["id"]] = secret
    if ok and (any(k not in task for k in _RESULT_FIELDS.get(task["type"], {}))
               or (secret_key and task["id"] not in ops.get("secrets", {}))):
        task.update(status="failed", error="the report lacked a field this task returns")
        (ops.get("secrets") or {}).pop(task["id"], None)  # a failed task keeps no secret


def task_secret(ops: dict, task_id: str) -> Optional[str]:
    """The secret a finished task reported (``create_chat_inbox``'s Agent Bot token), or None."""
    return (ops.get("secrets") or {}).get(task_id)


def drop_task_secret(ops: dict, task_id: str) -> None:
    """Forget it once its owner stored it where it belongs. The caller holds the lock and saves."""
    (ops.get("secrets") or {}).pop(task_id, None)


def queue_task(ops: dict, task_type: str, params: dict, now: int) -> str:
    """Queue one runner task behind the running one; its id. The caller holds ``rental._state_lock``,
    loaded ``ops`` from ``OPS_FILENAME`` and saves it."""
    if task_type not in QUEUED_TYPES:
        raise ValueError(f"not a queued task type: {task_type}")
    task_id = f"{task_type}-{now}-{secrets.token_hex(3)}"
    ops.setdefault("queue", []).append({"id": task_id, "type": task_type, "params": params, "queued_at": now})
    return task_id


def task_outcome(ops: dict, task_id: str) -> Optional[dict]:
    """``{"status": "queued" | "running" | "done" | "failed", ...}`` for a queued task; None when
    this file no longer knows it (lost, or long finished): its owner queues it again."""
    if any(t.get("id") == task_id for t in ops.get("queue") or []):
        return {"status": "queued"}
    task = ops.get("task") or {}
    if task.get("id") == task_id:
        return {k: v for k, v in task.items() if k != "params"}
    return (ops.get("finished") or {}).get(task_id)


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
        queue = ops.get("queue") or []
        if task.get("status") != "running" and queue:  # a customer waits on these: before restock
            nxt = queue.pop(0)
            params = nxt.get("params") or {}
            ops["task"] = {"id": nxt["id"], "type": nxt["type"], "status": "running", "handed_at": now,
                           "params": {k: v for k, v in params.items() if k not in _NEVER_STORED}}
            tasks.append({**params, "id": nxt["id"], "type": nxt["type"]})
        elif task.get("status") != "running" and free < POOL_TARGET_FREE and total < POOL_CAP:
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
        if task.get("type") in QUEUED_TYPES:  # its owner reads the outcome (task_outcome)
            fqdn = body["fqdn"] if isinstance(body.get("fqdn"), list) else []
            task.update(status="done" if body.get("ok") is True else "failed", done_at=now,
                        error=None if body.get("ok") is True else str(body.get("error") or "failed")[:300],
                        coolify_uuid=str(body.get("coolify_uuid") or "")[:64], fqdn=[str(d)[:300] for d in fqdn[:10]])
            _record_result(ops, task, body)
            if body.get("ok") is not True and body.get("untouched") is True:
                task["untouched"] = True  # the runner changed nothing: the target is as it was
            _keep_finished(ops, task)
            ops["task"] = task
            rental._save_state(OPS_FILENAME, ops)
            return {"status": "recorded"}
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
            ops["restock_error"], ops["restock_uuid"] = error, task["coolify_uuid"]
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
        last = ops.get("task") or {}  # a state file from before queued tasks kept the error there
        once("failure_alerted", ops.get("failures", 0) >= 2,
             f"⚠️ Pool restock failed {ops.get('failures', 0)} times in a row. Last: "
             f"{ops.get('restock_error') or last.get('error')} "
             f"(Coolify app {ops.get('restock_uuid') or last.get('coolify_uuid') or '-'}).")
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
            "task": {k: v for k, v in (ops.get("task") or {}).items() if k != "params"} or None,
            "queued": len(ops.get("queue") or []), "failures": ops.get("failures", 0)}


# ── the free pool follows a release that passed on the reference ──────────


def _package_version(ref: str) -> Optional[str]:
    """bl-site-package's version at ``ref`` (``main`` or a commit), or None when unreadable."""
    if ref in _version_at_commit:
        return _version_at_commit[ref]
    package = read_package_json(ref)
    if package is None:  # no token that can read it: works while the repo is public
        try:
            with urllib.request.urlopen(PACKAGE_JSON_URL.format(ref=ref), timeout=15) as resp:
                package = json.loads(resp.read(65536))
        except (OSError, ValueError):
            return None
    version = package.get("version") if isinstance(package, dict) else None
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        return None
    if ref != "main":
        _version_at_commit[ref] = version
    return version


def _snapshot(now: int) -> Optional[tuple[float, list[dict]]]:
    """When the host took its Coolify snapshot, and the apps in it; None when missing or over an hour old."""
    snapshot = rental._load_state(SNAPSHOT_FILENAME)
    try:
        generated = datetime.fromisoformat(str(snapshot.get("generated_at"))).timestamp()
    except ValueError:
        return None
    if abs(now - generated) > SNAPSHOT_MAX_AGE_SECONDS:  # a stamp from the future is no fresher
        return None
    apps = snapshot.get("apps")
    return generated, [a for a in apps if isinstance(a, dict)] if isinstance(apps, list) else []


def _snapshot_apps(now: int) -> Optional[dict[str, dict]]:
    """Coolify's apps by name from the host's snapshot; None when it cannot be trusted.
    A name two apps share is left out: neither can be told from the other."""
    snapshot = _snapshot(now)
    if snapshot is None:
        return None
    by_name: dict[str, list] = {}
    for app in snapshot[1]:
        if app.get("name"):
            by_name.setdefault(str(app["name"]), []).append(app)
    return {name: apps[0] for name, apps in by_name.items() if len(apps) == 1}


def _deployed_version(app: Optional[dict]) -> Optional[str]:
    """The version an app runs (its last finished deployment's commit, read on GitHub); None while a
    deployment is queued, running or failed after it, and when unreadable."""
    if not app or app.get("last_status") != "finished":
        return None
    commit = str(app.get("deployed_commit") or "")
    return _package_version(commit) if _COMMIT_RE.match(commit) else None


def _release_gate(apps: dict[str, dict]) -> Optional[str]:
    """``main``'s version once the reference runs it and answers set up; else None. Blocking."""
    latest = _package_version("main")
    if latest is None or _deployed_version(apps.get(REFERENCE_APP)) != latest:
        return None
    status = rental._setup_status(REFERENCE_URL)
    return latest if status is not None and status["configured"] is True else None


def _outdated_free(apps: dict[str, dict], latest: str) -> list[str]:
    """The free instances that run an older version than ``latest`` and were not sent to it yet.
    An unreadable version is never counted. Blocking."""
    out = []
    for entry in rental._load_state(rental.INSTANCES_FILENAME).get("instances") or []:
        if not isinstance(entry, dict):
            continue
        site = str(entry.get("site_url") or "")
        if entry.get("status") == "free" and POOL_URL_RE.match(site) \
                and entry.get("redeploy_version") != latest:
            version = _deployed_version(apps.get(site.removeprefix("https://").split(".")[0]))
            if version is not None and version != latest:
                out.append(site)
    return out


def _settle_redeploys(ops: dict, state: dict, now: int) -> tuple[bool, list[str]]:
    """Each ``updating`` instance whose redeploy ended goes back to free, or out of the pool when the
    runner touched it and it did not come back blank. ``(changed, alerts)``."""
    changed, out = False, []
    for entry in state.get("instances") or []:
        if not isinstance(entry, dict) or entry.get("status") != "updating":
            continue
        outcome = task_outcome(ops, str(entry.get("redeploy_task") or "")) or {}
        if outcome.get("status") in ("queued", "running"):
            continue
        changed = True
        entry.pop("redeploy_task", None)
        site, version = entry.get("site_url"), entry.get("redeploy_version")
        error = outcome.get("error") or "the runner's task was lost"
        if outcome.get("status") == "done":
            entry.update(status="free", redeployed_at=now)
        elif outcome.get("untouched"):  # kept on its version (redeploy_version stays: once per version)
            entry["status"] = "free"
            out.append(f"⚠️ Pool instance {site} was not redeployed to v{version}: {error}. Nothing changed "
                       "on it, so it stays free on its old version until the next release passes on the "
                       "reference.")
        else:
            reason = f"redeploy to v{version} failed: {error}"[:300]
            entry.update(status="broken", broken_at=now, broken_reason=reason)
            out.append(f"⚠️ Pool instance {site}: {reason}. It is out of the pool (status broken in "
                       f"{rental.INSTANCES_FILENAME}) and restock replaces it; look at its Coolify app "
                       "before deleting it.")
    return changed, out


async def redeploy_sweep(now: int) -> list[str]:
    """Bring the free pool to a release that passed on the reference; what the CEO must hear.

    While its task is queued or running an instance is ``updating``, not ``free``: an order claims
    only ``free`` (``_claim_instance``), so nobody gets a site mid-rebuild. The pre-claim probe would
    not do: an instance that does not answer is still handed to the order, which then fails. One
    instance at a time, so the rest of the pool stays claimable while it rebuilds.
    """
    if not configured():
        return []
    async with rental._state_lock:
        ops = rental._load_state(OPS_FILENAME)
        state = rental._load_state(rental.INSTANCES_FILENAME)
        _expire(ops, now)
        changed, out = _settle_redeploys(ops, state, now)
        if changed:
            rental._save_state(OPS_FILENAME, ops)
            rental._save_state(rental.INSTANCES_FILENAME, state)
    apps = _snapshot_apps(now)
    if apps is None:
        return out  # app_drift raises the stale snapshot
    latest = await asyncio.to_thread(_release_gate, apps)
    outdated = await asyncio.to_thread(_outdated_free, apps, latest) if latest else []
    if not outdated:
        return out
    async with rental._state_lock:  # re-read: an order may have claimed one meanwhile
        ops = rental._load_state(OPS_FILENAME)
        state = rental._load_state(rental.INSTANCES_FILENAME)
        entries = [e for e in state.get("instances") or [] if isinstance(e, dict)]
        if any(e.get("status") == "updating" for e in entries):
            return out  # the next one goes once this one is back
        entry = next((e for e in entries if e.get("site_url") in outdated and e.get("status") == "free"
                      and e.get("redeploy_version") != latest), None)
        if entry is not None:
            task_id = queue_task(ops, "redeploy_app", {"site_url": entry["site_url"], "version": latest}, now)
            entry.update(status="updating", redeploy_version=latest, redeploy_task=task_id)
            rental._save_state(OPS_FILENAME, ops)
            rental._save_state(rental.INSTANCES_FILENAME, state)
    return out


# ── instances out of the pool leave the list ──────────────────────────────


def _app_name(entry: dict) -> str:
    return str(entry.get("site_url") or "").removeprefix("https://").split(".")[0]


def _left_coolify(entry: dict, generated: float, apps: list[dict]) -> bool:
    """Whether an instance already out of the pool when the snapshot was taken has no app in it. The
    reference must be there: a snapshot without it is not a list of our apps."""
    out_at = entry.get(f"{entry.get('status')}_at")
    if not isinstance(out_at, (int, float)) or out_at >= generated:
        return False
    names, uuids = {a.get("name") for a in apps}, {a.get("uuid") for a in apps}
    return REFERENCE_APP in names and _app_name(entry) not in names \
        and (not entry.get("coolify_uuid") or entry["coolify_uuid"] not in uuids)


async def cleanup_sweep(now: int) -> list[str]:
    """Delete the retired instances marked ``delete_app`` and forget those whose app is gone; what
    the CEO must hear.

    Only a purged rehearsal carries the mark. A ``broken`` instance is a fault to look at, and its
    app is never deleted here; a customer's goes through ``/bajas``, which queues its own deletion.
    """
    if not configured():
        return []
    out: list[str] = []
    snapshot = _snapshot(now)
    async with rental._state_lock:
        ops = rental._load_state(OPS_FILENAME)
        state = rental._load_state(rental.INSTANCES_FILENAME)
        _expire(ops, now)
        kept, changed = [], False
        for entry in state.get("instances") or []:
            if not isinstance(entry, dict) or entry.get("status") not in ("broken", "retired"):
                kept.append(entry)
                continue
            outcome = task_outcome(ops, str(entry.get("delete_task") or "")) or {}
            if outcome.get("status") in ("queued", "running"):
                kept.append(entry)
                continue
            if outcome.get("status") == "done" or (snapshot and _left_coolify(entry, *snapshot)):
                changed = True  # its app is gone: so is the entry
                continue
            kept.append(entry)
            if not entry.get("delete_app") or entry["status"] != "retired":
                continue
            error = ""
            if entry.pop("delete_task", None):
                changed = True
                entry["delete_failed_at"] = now
                error = str(outcome.get("error") or "the runner's task was lost")
            elif now - entry.get("delete_failed_at", 0) >= DELETE_RETRY_SECONDS:
                uuids = {str(a.get("uuid") or "") for a in (snapshot[1] if snapshot else [])
                         if a.get("name") == _app_name(entry)} - {""}
                uuid = entry.get("coolify_uuid") or (uuids.pop() if len(uuids) == 1 else "")
                if uuid:  # an instance registered by hand has none of its own
                    changed = True
                    entry["delete_task"] = queue_task(
                        ops, "delete_site", {"site_url": entry["site_url"], "coolify_uuid": uuid}, now)
                elif snapshot:
                    changed = True
                    entry["delete_failed_at"] = now
                    error = "its Coolify app cannot be told from the snapshot"
            if error and not entry.get("delete_alerted"):
                entry["delete_alerted"] = now
                out.append(f"⚠️ Pool instance {entry['site_url']}, of a purged test order, was not deleted: "
                           f"{error}. It is tried again every {DELETE_RETRY_SECONDS // 3600} hours; or delete its "
                           "app in Coolify and its entry goes by itself.")
        if changed:
            state["instances"] = kept
            rental._save_state(OPS_FILENAME, ops)
            rental._save_state(rental.INSTANCES_FILENAME, state)
    return out
