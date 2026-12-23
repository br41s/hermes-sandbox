"""A customer who cancels: agents off at once, data deleted 30 days later, by hand (fork-owned).

The owner decided it on 2026-12-23: cancelling switches the agents off, Hermes speaks up again
after 30 days, and **nothing is deleted until the owner presses the button** on ``/bajas``.

1. **Cancelled.** BigLobster's shop posts ``/api/bl/order/cancelled`` (signed like the rental
   webhook) when Stripe ends the subscription; a customer set up by hand is started from ``/bajas``.
   The profile's jobs are paused, the lead bot stops answering for it and the phone receptionist's
   line is switched off. The website stays up: the terms promise it for 30 days. When the customer
   keeps another live order, only this order's jobs are paused and no deletion is planned.
2. **30 days.** The order sweep (``bl_connect/notices.py``) sends one Telegram message with the link.
3. **Confirmed.** ``bl_purge`` deletes what Hermes holds and the host runner (``ops/sites-runner.py``)
   deletes the hosted website, the Chatwoot account and the receptionist. Each part retries on its
   own; the case closes when all are done and leaves one line in the log: which profile and orders,
   when, and what went. That line is the proof of deletion; it holds no contact data.

Undo works until the button is pressed: exactly the jobs paused here are resumed. A customer with a
new order since then blocks the deletion until someone undoes the cancellation.

State: ``bl_offboarding.json``. A case is keyed by profile, or ``pedido:<order>`` for a paid order
that was cancelled before anybody connected it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from hermes_cli import bl_chat_registry, bl_purge, bl_site_ops
from hermes_cli import bl_rental_webhook as rental

_log = logging.getLogger(__name__)
router = APIRouter()

FILENAME = "bl_offboarding.json"
GRACE_DAYS = 30
# A job already running when the customer was switched off ends within the cron ceiling (30 min).
SETTLE_SECONDS = 45 * 60
MAX_ATTEMPTS = 3
LOG_KEPT = 500
PAUSE_REASON = "customer cancelled (/bajas)"
MAX_BODY_BYTES = 4096
_MADRID = ZoneInfo("Europe/Madrid")
_ORDER_RE = re.compile(r"^[A-Za-z0-9_-]{4,100}$")


class NotNow(ValueError):
    """The case is not in a state that allows this; the text is shown on ``/bajas``."""


def page_url() -> str:
    from hermes_cli.bl_connect.flow import base_url
    return f"{base_url()}/bajas"


def _date(ts: float) -> str:
    return datetime.fromtimestamp(ts, _MADRID).strftime("%d/%m/%Y")


def load() -> dict:
    """The state, for reading. A file that exists but cannot be read raises: an empty answer would
    hide a customer waiting for deletion, and a save would lose them."""
    state = rental._load_state(FILENAME)
    if not state and (rental._hermes_home() / FILENAME).exists():
        raise RuntimeError(f"{FILENAME} exists but could not be read")
    state.setdefault("cases", {})
    state.setdefault("cancelled", {})
    state.setdefault("log", [])
    return state


# ── the agents, off and on ──────────────────────────────────────────────────

@contextlib.contextmanager
def _store(profile: str):
    """The profile's own cron store."""
    from agent.runtime_scope import bind_profile_scope
    from cron.jobs import use_cron_store

    home = rental._hermes_home() / "profiles" / profile
    with bind_profile_scope(home, hydrate_secrets=False), use_cron_store(home):
        yield


def _pause(profile: str, only: Optional[set[str]] = None) -> list[str]:
    """Pause the profile's enabled jobs (``only`` these ids); the ids it paused."""
    from cron.jobs import list_jobs, pause_job

    if not (rental._hermes_home() / "profiles" / profile).is_dir():
        return []
    with _store(profile):
        ids = [j["id"] for j in list_jobs() if j.get("enabled", True) and (only is None or j["id"] in only)]
        for job_id in ids:
            pause_job(job_id, PAUSE_REASON, skip_missed=True)
    return ids


def _resume(profile: str, ids: list[str]) -> int:
    """Resume the jobs paused here that nobody touched since."""
    from cron.jobs import list_jobs, resume_job

    with _store(profile):
        mine = [j["id"] for j in list_jobs(include_disabled=True)
                if j["id"] in ids and j.get("paused_reason") == PAUSE_REASON]
        for job_id in mine:
            resume_job(job_id)
    return len(mine)


def _voice_tasks(target: dict, active: bool) -> list[dict]:
    return [_task("switch_voice", {**flow, "active": active}) for flow in target["voice_flows"]]


def _task(kind: str, params: dict) -> dict:
    return {"type": kind, "params": params, "status": "new", "attempts": 0}


# ── starting and undoing ────────────────────────────────────────────────────

def _live_orders(profile: str, cancelled: dict) -> list[str]:
    """The profile's orders that are set up and not cancelled."""
    return [oid for oid, o in rental._load_state(rental.ORDERS_FILENAME).items()
            if isinstance(o, dict) and oid not in cancelled and bl_purge.order_profile(o) == profile
            and o.get("status") in ("provisioned", "existing_profile")]


def _orders_of(profile: str) -> list[str]:
    return [oid for oid, o in rental._load_state(rental.ORDERS_FILENAME).items()
            if isinstance(o, dict) and bl_purge.order_profile(o) == profile]


def _name(target: dict) -> str:
    """The customer as the owner knows them: the order's client name, else the profile."""
    noticed = rental._load_state("bl_order_notices.json").get("orders") or {}
    names = [str((noticed.get(oid) or {}).get("client_name") or "") for oid in target["orders"]]
    return next((n for n in names if n), target["profile"].removeprefix("bl-") or target["orders"][0])


async def start(profile: str, order_id: str = "", *, by: str, now: Optional[int] = None) -> dict:
    """Switch the customer off and plan the deletion; the case. ``bl_purge.Refused`` when the profile
    is not a customer's. A customer already leaving keeps their date."""
    now = int(now if now is not None else time.time())
    key = profile or f"pedido:{order_id}"
    async with rental._state_lock:
        known = load()["cases"].get(key)
        if known:
            return known
        orders = {*_orders_of(profile), *([order_id] if order_id else [])} if profile else {order_id}
        target = bl_purge.target(profile, orders)
        if profile and not (rental._hermes_home() / "profiles" / profile).is_dir():
            raise bl_purge.Refused(f"There is no profile {profile}.")
    paused = await asyncio.to_thread(_pause, profile) if profile else []
    chats = await bl_chat_registry.set_enabled(profile, False) if profile else 0
    async with rental._state_lock:
        state = load()
        case = state["cases"][key] = {
            "profile": profile, "orders": target["orders"], "name": _name(target), "sites": target["sites"],
            "by": by, "started_at": now, "delete_at": now + GRACE_DAYS * 86400, "status": "grace",
            "paused": paused, "chats_off": chats, "tasks": _voice_tasks(target, False)}
        rental._save_state(FILENAME, state)
    await _run_tasks(key, now)
    return case


async def undo(key: str, *, now: Optional[int] = None) -> dict:
    """The customer stays: resume the jobs paused here, answer the chat and the phone again."""
    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        state = load()
        case = state["cases"].get(key)
        if not case or case["status"] != "grace":
            raise NotNow("Esta baja ya no se puede deshacer.")
        case["status"] = "undoing"  # so the delete button refuses meanwhile
        rental._save_state(FILENAME, state)
    profile, resumed = case["profile"], 0
    try:
        if profile:
            resumed = await asyncio.to_thread(_resume, profile, case["paused"])
            await bl_chat_registry.set_enabled(profile, True)
    except BaseException:
        async with rental._state_lock:
            state = load()
            state["cases"][key]["status"] = "grace"
            rental._save_state(FILENAME, state)
        raise
    async with rental._state_lock:
        state = load()
        state["cases"].pop(key, None)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        for task in _voice_tasks(bl_purge.target(profile, case["orders"]), True) if profile else []:
            bl_site_ops.queue_task(ops, task["type"], task["params"], now)
        rental._save_state(bl_site_ops.OPS_FILENAME, ops)
        rental._save_state(FILENAME, state)
    return {**case, "resumed": resumed}


async def cancelled(order_id: str, now: Optional[int] = None) -> dict[str, Any]:
    """One subscription ended. ``{"status": "scheduled" | "partial" | "unconnected" | "unknown" | "known"
    | "refused", ...}``; the owner is told once."""
    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        state = load()
        order = rental._load_state(rental.ORDERS_FILENAME).get(order_id)
        noticed = (rental._load_state("bl_order_notices.json").get("orders") or {}).get(order_id)
        if order_id in state["cancelled"]:
            return {"status": "known"}
        if order is None and noticed is None:
            return {"status": "unknown"}  # not recorded: the shop's mail tells the owner to do it by hand
        profile = bl_purge.order_profile(order or {})
        leaving = bool(profile) and profile in state["cases"]
        others = [oid for oid in _live_orders(profile, state["cancelled"]) if oid != order_id] if profile else []
    if leaving:
        return await _one_more(profile, order_id, now)
    if others:
        jobs = ((order or {}).get("result") or {}).get("jobs") or []
        ids = {str(j[k]) for j in jobs if isinstance(j, dict) for k in ("job_id", "first_run_job_id") if j.get(k)}
        paused = await asyncio.to_thread(_pause, profile, ids)
        await _mark_cancelled(order_id, now)
        rest = await asyncio.to_thread(_what_by_hand, order_id)
        await _tell(f"👋 Baja parcial de {profile} ({order_id}): {_agents(len(paused))}. Sigue teniendo otros "
                    f"pedidos activos, así que no se borra nada.{rest}")
        return {"status": "partial", "profile": profile}
    try:
        case = await start(profile, order_id, by="stripe", now=now)
    except bl_purge.Refused as exc:
        await _mark_cancelled(order_id, now)
        await _tell(f"⚠️ Baja del pedido {order_id}: no he tocado nada. {exc}")
        return {"status": "refused"}
    await _mark_cancelled(order_id, now)
    until = _date(case["delete_at"])
    if not profile:
        await _tell(f"👋 {case['name']} ha cancelado sin llegar a conectar su web ({order_id}). El {until} te "
                    f"pregunto si borro sus datos: {page_url()}")
        return {"status": "unconnected", "delete_at": case["delete_at"]}
    await _tell(f"👋 {case['name']} ha cancelado: {_agents(len(case['paused']))}. Los datos se guardan hasta el "
                f"{until} y ese día te pregunto si los borro. Para bajar la copia que le toca o deshacer la "
                f"baja: {page_url()}")
    return {"status": "scheduled", "profile": profile, "delete_at": case["delete_at"]}


async def _one_more(profile: str, order_id: str, now: int) -> dict[str, Any]:
    """An order cancelled of a customer already leaving (started by hand, or back and gone again):
    whatever it had running goes off too. One placed after the case began restarts the 30 days."""
    paused = await asyncio.to_thread(_pause, profile)
    await bl_chat_registry.set_enabled(profile, False)
    await _mark_cancelled(order_id, now)
    async with rental._state_lock:
        state = load()
        case = state["cases"].get(profile)
        if case and case["status"] == "grace":
            case["paused"] = sorted({*case["paused"], *paused})
            if order_id not in case["orders"]:
                case["orders"] = sorted([*case["orders"], order_id])
                case.update(started_at=now, delete_at=now + GRACE_DAYS * 86400)
                case["tasks"] = _voice_tasks(bl_purge.target(profile, case["orders"]), False)
                for mark in ("due_alerted", "returned_alerted", "voice_alerted"):
                    case.pop(mark, None)
            rental._save_state(FILENAME, state)
    return {"status": "scheduled", "profile": profile, "delete_at": (case or {}).get("delete_at", now)}


def _agents(n: int) -> str:
    return "1 agente apagado" if n == 1 else f"{n} agentes apagados"


def _what_by_hand(order_id: str) -> str:
    """The chat and the phone of a partly cancelled customer: their account may serve the other order."""
    names = [label for label, filename, key in (("el chat", "bl_chat_setup.json", "chats"),
                                                ("la recepcionista", "bl_voice_setup.json", "voices"))
             if order_id in (rental._load_state(filename).get(key) or {})]
    return f" Este pedido incluía {' y '.join(names)}: apágalo a mano." if names else ""


async def _mark_cancelled(order_id: str, now: int) -> None:
    async with rental._state_lock:
        state = load()
        state["cancelled"][order_id] = now
        rental._save_state(FILENAME, state)
        notices = rental._load_state("bl_order_notices.json")
        notice = (notices.get("orders") or {}).get(order_id)
        if notice and not notice.get("alerted_at"):  # no «finish connecting your site» to someone who left
            notice["alerted_at"] = now
            rental._save_state("bl_order_notices.json", notices)


async def _tell(text: str) -> None:
    await asyncio.to_thread(rental._notify_ceo, text)


# ── deleting ────────────────────────────────────────────────────────────────

def returned(case: dict, cancelled_orders: dict) -> list[str]:
    """The live orders this customer has placed since they cancelled."""
    return [oid for oid in _live_orders(case["profile"], cancelled_orders) if oid not in case["orders"]] \
        if case["profile"] else []


async def confirm(key: str, typed: str, now: Optional[int] = None) -> dict:
    """The owner's button: mark the case for deletion. ``NotNow`` with the reason otherwise. The work
    itself is ``work``, which the page starts and the sweep repeats."""
    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        state = load()
        case = state["cases"].get(key)
        if not case or case["status"] not in ("grace", "failed"):
            raise NotNow("Esta baja no está pendiente de borrar.")
        if typed.strip() != key:
            raise NotNow(f"No he borrado nada: para confirmar hay que escribir exactamente «{key}».")
        if now - case["started_at"] < SETTLE_SECONDS:
            raise NotNow("No he borrado nada: un agente puede estar terminando. Espera 45 minutos desde la baja.")
        new = returned(case, state["cancelled"])
        if new:
            raise NotNow(f"No he borrado nada: este cliente ha vuelto (pedido {', '.join(new)}). Deshaz la baja.")
        if case["status"] == "failed":  # try again what is left
            for task in case["tasks"]:
                if task["status"] == "failed":
                    task.update(status="new", attempts=0)
            case["local_attempts"] = 0
        else:
            target = bl_purge.target(case["profile"], case["orders"])
            case["target"] = target
            case["by_hand"] = by_hand(target)
            case["tasks"] = [*(_task("delete_site", i) for i in target["instances"]),
                             *(_task("delete_chat_account", {"account_id": a, "order_id": oid})
                               for a, oid in target["chat_accounts"].items()),
                             *(_task("delete_voice", {**flow, "profile": case["profile"]})
                               for flow in target["voice_flows"])]
        case.update(status="deleting", confirmed_at=now)
        case.pop("error", None)
        rental._save_state(FILENAME, state)
    return case


def by_hand(target: dict) -> list[str]:
    """What nothing here can delete, for the owner."""
    pooled = {bl_purge.host_of(i["site_url"]) for i in target["instances"]}
    out = []
    if target["profile"] and target["sites"] and not pooled:
        out.append(f"La web {', '.join(target['sites'])} no está en nuestro pool, así que no se toca. Si la "
                   "alojamos nosotros, bórrala en el servidor.")
    out += [f"La cuenta {a} de Chatwoot se creó a mano: bórrala allí." for a in target["registry"]
            if a not in target["chat_accounts"]]
    out += [f"Quita {d} del widget de Turnstile en Cloudflare." for d in target["domains"]]
    if target["sites"] or pooled:
        out.append("Si guardaste a mano copias de su web con otro nombre (en el servidor, /root/backups, o en tu "
                   "ordenador), bórralas.")
    if target["profile"]:
        out.append("El historial técnico de los agentes en Langfuse (proyecto de los alquileres) no se borra desde aquí.")
    return out


async def _run_tasks(key: str, now: int) -> None:
    """Queue the case's new runner tasks and read back the ones already queued."""
    async with rental._state_lock:
        state = load()
        case = state["cases"].get(key)
        if not case:
            return
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        for task in case["tasks"]:
            if task["status"] == "queued":
                outcome = bl_site_ops.task_outcome(ops, task["id"]) or {"status": "failed", "error": "the task was lost"}
                if outcome["status"] == "done":
                    task["status"] = "done"
                elif outcome["status"] == "failed":
                    task["error"] = str(outcome.get("error") or "failed")[:300]
                    task["status"] = "new" if task["attempts"] < MAX_ATTEMPTS else "failed"
            if task["status"] == "new":
                task["id"] = bl_site_ops.queue_task(ops, task["type"], task["params"], now)
                task["attempts"] += 1
                task["status"] = "queued"
        rental._save_state(bl_site_ops.OPS_FILENAME, ops)
        rental._save_state(FILENAME, state)


_working = asyncio.Lock()  # the button and the sweep must not delete one customer twice at once


async def work(key: str, now: Optional[int] = None) -> list[str]:
    """Take a confirmed deletion as far as it goes now; what the owner must hear."""
    now = int(now if now is not None else time.time())
    async with _working:
        case = load()["cases"].get(key)
        if not case or case["status"] != "deleting":
            return []
        await _run_tasks(key, now)
        error = ""
        if not case.get("local_done"):
            try:
                await bl_purge.apply(case["target"], "customer cancelled")
            except Exception as exc:  # health: allow BLE001 -- any failure is kept on the case and retried
                _log.exception("deleting %s in Hermes failed", key)
                error = f"Hermes: {type(exc).__name__}: {str(exc)[:200]}"
        async with rental._state_lock:
            state = load()
            case = state["cases"][key]
            if not case.get("local_done"):
                case["local_attempts"] = case.get("local_attempts", 0) + 1
                case["local_done"] = not error
            broken = [t for t in case["tasks"] if t["status"] == "failed"]
            out = []
            if (error and case["local_attempts"] >= MAX_ATTEMPTS) or broken:
                case["status"] = "failed"
                case["error"] = "; ".join([*([error] if error else []),
                                           *(f"{t['type']}: {t.get('error')}" for t in broken)])[:600]
                out.append(f"⚠️ El borrado de {case['name']} se ha quedado a medias: {case['error']}. "
                           f"Lo que falta se reintenta desde {page_url()}")
            elif case["local_done"] and all(t["status"] == "done" for t in case["tasks"]):
                _close(state, key, now)
                out.append(f"✅ Datos de {case['name']} borrados. El registro y el texto para confirmárselo al "
                           f"cliente están en {page_url()}")
            rental._save_state(FILENAME, state)
    return out


def _close(state: dict, key: str, now: int) -> None:
    """The case becomes one line of the log; its instances leave the pool's list."""
    case = state["cases"].pop(key)
    gone = {t["params"]["site_url"] for t in case["tasks"] if t["type"] == "delete_site"}
    if gone:
        pool = rental._load_state(rental.INSTANCES_FILENAME)
        pool["instances"] = [e for e in pool.get("instances") or []
                             if not (isinstance(e, dict) and e.get("site_url") in gone)]
        rental._save_state(rental.INSTANCES_FILENAME, pool)
    kinds = {t["type"] for t in case["tasks"]}
    what = [*(["perfil"] if case["profile"] else ["pedido"]), *(["web"] if "delete_site" in kinds else []),
            *(["chat"] if "delete_chat_account" in kinds else []), *(["teléfono"] if "delete_voice" in kinds else [])]
    state["log"] = [*state["log"], {
        "key": key, "orders": case["orders"], "cancelled_at": case["started_at"], "confirmed_at": case["confirmed_at"],
        "deleted_at": now, "what": what, "by_hand": case.get("by_hand") or []}][-LOG_KEPT:]


# ── the sweep (every 10 minutes, with the orders') ──────────────────────────

async def sweep(now: int) -> list[str]:
    """What the owner must hear, each once."""
    out = []
    for key, case in list(load()["cases"].items()):
        if case["status"] == "deleting":
            out += await work(key, now)
        elif case["status"] == "grace":
            out += await _watch(key, now)
    return out


async def _watch(key: str, now: int) -> list[str]:
    """A customer in their 30 days: the switched-off phone, a return, the date."""
    await _run_tasks(key, now)
    state = load()
    case = state["cases"].get(key)
    if not case:
        return []
    order = rental._load_state(rental.ORDERS_FILENAME).get(case["orders"][0]) if not case["profile"] else None
    profile = bl_purge.order_profile(order or {})
    if profile and (order or {}).get("status") == "provisioned":  # they connected after cancelling: switch it off
        async with rental._state_lock:
            state = load()
            state["cases"].pop(key, None)
            state["cancelled"].pop(case["orders"][0], None)
            rental._save_state(FILENAME, state)
        await cancelled(case["orders"][0], now)
        return []
    out, marks = [], {}
    new = returned(case, state["cancelled"])
    if new and not case.get("returned_alerted"):
        marks["returned_alerted"] = now
        out.append(f"🔁 {case['name']} canceló y ha vuelto (pedido {', '.join(new)}). Sus agentes de antes siguen "
                   f"apagados: deshaz la baja en {page_url()}")
    stuck = [t for t in case["tasks"] if t["status"] == "failed"]
    if stuck and not case.get("voice_alerted"):
        marks["voice_alerted"] = now
        out.append(f"⚠️ {case['name']} canceló, pero su recepcionista sigue contestando: {stuck[0].get('error')}. "
                   "Apágala a mano en Dograh.")
    if now >= case["delete_at"] and not new and not case.get("due_alerted"):
        marks["due_alerted"] = now
        out.append(f"🗑️ Hoy se cumplen {GRACE_DAYS} días desde que canceló {case['name']}. ¿Borro sus datos? "
                   f"Nada se borra hasta que lo confirmes aquí: {page_url()}")
    if marks:
        async with rental._state_lock:
            state = load()
            if key in state["cases"]:
                state["cases"][key].update(marks)
                rental._save_state(FILENAME, state)
    return out


# ── the shop's notice ───────────────────────────────────────────────────────

@router.post("/api/bl/order/cancelled")
async def order_cancelled(request: Request):
    """``{"order_id": "cs_…"}`` from BigLobster when Stripe ends a subscription, signed like the
    rental webhook. It only switches agents off; deleting takes the owner's button."""
    secret = os.environ.get(rental.SECRET_ENV_VAR, "").strip()
    raw = await request.body()
    if not secret or len(raw) > MAX_BODY_BYTES or rental._verify_signature(
            raw, request.headers.get(rental.SIGNATURE_HEADER, ""), request.headers.get(rental.TIMESTAMP_HEADER, ""), secret):
        return JSONResponse(status_code=401, content={"status": "refused"})
    try:
        order_id = json.loads(raw.decode("utf-8")).get("order_id")
    except (ValueError, UnicodeDecodeError, AttributeError):
        order_id = None
    if not isinstance(order_id, str) or not _ORDER_RE.match(order_id):
        return JSONResponse(status_code=400, content={"status": "bad_request"})
    return await cancelled(order_id)
