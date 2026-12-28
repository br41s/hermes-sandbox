"""A paid order between checkout and the end of ``/conectar`` (fork-owned).

BigLobster posts the order's signed connect token when the customer pays
(``POST /api/bl/order/notify``), so Hermes knows of an order whose link is never opened, or is
opened and abandoned. The token is its own authentication: the same HMAC the page checks, keyed
on ``BL_RENTAL_WEBHOOK_SECRET``; posting it twice records the order once.

What the CEO hears goes to Telegram at once, through ``bl_rental_webhook._notify_ceo`` (e-mail
fallback; Brais, 2026-12-20): ``record`` sends one "🔔 Pedido nuevo" the first time it sees an
order (the shop's notice, or the first visit to a link whose notice never arrived), and each sweep
sends its alerts in one message the moment they are due.

A no-agent cron job every 10 minutes (``scripts/bl_order_sweep.py``) calls
``POST /api/bl/order/sweep``, signed like the rental webhook. Nothing here depends on the cadence:
every alert is marked once in its own state (an order open after 7 days or whose link expired, a
reminder that did not leave, the domain, chat, receptionist and pool alerts), and a step that
raises is heard once until a round runs it cleanly. The customer-domain step (``domain.sweep``)
rides the same call because it wants a DNS check every 10 minutes. The work runs here, in the
dashboard, because it e-mails: the customer gets a reminder at 24 h and at 72 h
(``tools/maintenance_mail.py``, whose password no script ever sees). The 09:00 Madrid digest goes
to ``agent.log`` only, and the script prints nothing, so a quiet round says nothing (until
2026-12-20 the job posted to Telegram every 10 minutes).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from hermes_cli import bl_offboarding, bl_site_ops
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, knowledge, order_link, pending, voice, whatsapp
from hermes_cli.bl_connect.flow import base_url

_log = logging.getLogger(__name__)

NOTICES_FILENAME = "bl_order_notices.json"
REMINDER_HOURS = (24, 72)
ALERT_DAYS = 7
DIGEST_HOUR = 9
DIGEST_TZ = ZoneInfo("Europe/Madrid")
MAX_BODY_BYTES = 8192
# An order record in one of these states needs no reminder: done, handed to us, failed (its own
# alert already went out) or being provisioned right now (``_settled``: not by a run that died). A Site Launch we finish by hand
# carries ``pending``.
_SETTLED = ("provisioned", "existing_profile", "failed", "in_progress")

# A rehearsal's link is minted by hand (``scripts/bl_connect_link.py``) under one of these names;
# the shop's orders carry their Stripe session (``cs_…``).
REHEARSAL_PREFIXES = ("prueba-", "test-", "canary-")

router = APIRouter()


def is_rehearsal(order_id: str) -> bool:
    """One of our own tests: nobody paid, so it is never shown or alerted as a paid order."""
    return order_id.lower().startswith(REHEARSAL_PREFIXES)


def _settled(record: dict, now: Optional[float] = None) -> bool:
    if not record.get("pending") and rental.stale_claim(record, time.time() if now is None else now):
        return False  # Hermes stopped while setting it up on the page: the customer has to press again
    return record.get("status") in _SETTLED or bool(record.get("pending"))


async def record(order: dict, token: str, *, opened: bool = False) -> bool:
    """Store a paid order once; True when it was new. ``opened`` stamps the link's first visit.

    The connect page calls it with ``opened`` on every verified visit, so an order whose notice
    never arrived (the shop's call failed) is still followed from the moment the link is opened.
    """
    now = int(time.time())
    async with rental._state_lock:
        state = rental._load_state(NOTICES_FILENAME)
        notices = state.setdefault("orders", {})
        entry = notices.get(order["order_id"])
        new = entry is None
        if new:
            entry = notices[order["order_id"]] = {
                "received_at": now, "token": token, "client_name": str(order.get("client_name") or ""),
                "email": str(order.get("email") or ""), "lang": "en" if order.get("lang") == "en" else "es",
                "agents": list(order.get("agents") or []), "site_launch": bool(order.get("site_launch")),
                "exp": int(order["exp"]), "reminded": []}
        stamp = opened and not entry.get("opened_at")
        if stamp:
            entry["opened_at"] = now
        if new or stamp:
            rental._save_state(NOTICES_FILENAME, state)
    if new:  # outside the lock: the Telegram call takes a moment
        await asyncio.to_thread(rental._notify_ceo, new_order_text(order, opened=opened))
    return new


def new_order_text(order: dict, *, opened: bool = False) -> str:
    """The CEO's one message for a new order."""
    what = ", ".join(order.get("agents") or []) or "web"
    if order.get("site_launch") and order.get("agents"):
        what = f"web + {what}"
    lines = [f"🔔 Pedido nuevo: {order.get('client_name') or '?'}",
             f"{what} · {order.get('email') or 'sin email'} · {order['order_id']}"]
    if opened:
        lines.append("(Hermes lo ve al abrir el cliente el enlace: el aviso de la tienda no llegó.)")
    return "\n".join(lines)


@router.post("/api/bl/order/notify")
async def order_notify(request: Request):
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"status": "refused"})
    try:
        token = json.loads(raw.decode("utf-8")).get("token")
    except (ValueError, UnicodeDecodeError, AttributeError):
        token = None
    order = order_link.verify(token) if isinstance(token, str) else None
    if order is None or not isinstance(token, str):  # unsigned, tampered, expired, or no secret configured: never say which
        return JSONResponse(status_code=401, content={"status": "refused"})
    new = await record(order, token)
    return {"status": "recorded" if new else "known", "order_id": order["order_id"]}


@router.post("/api/bl/order/sweep")
async def order_sweep(request: Request):
    if not request.headers.get(rental.SIGNATURE_HEADER) or not request.headers.get(rental.TIMESTAMP_HEADER):
        return JSONResponse(status_code=401, content={"status": "refused"})
    secret = os.environ.get(rental.SECRET_ENV_VAR, "").strip()
    if not secret:
        return JSONResponse(status_code=503, content={"status": "not_configured"})
    raw = await request.body()
    reason = rental._verify_signature(raw[:MAX_BODY_BYTES], request.headers.get(rental.SIGNATURE_HEADER, ""),
                                      request.headers.get(rental.TIMESTAMP_HEADER, ""), secret)
    if reason or len(raw) > MAX_BODY_BYTES:
        return JSONResponse(status_code=401, content={"status": "refused"})
    return await sweep()


# ── the sweep ───────────────────────────────────────────────────────────────

_REMINDER = {
    "es": ("Tus agentes de BigLobster te esperan",
           "Hola, {name}:\n\nTu pedido está pagado, pero tus agentes aún no trabajan: falta {step}. Son unos "
           "minutos desde este enlace:\n\n{link}\n\nEl enlace vale hasta el {until}. Si algo no te funciona, "
           "responde a este correo y lo hacemos contigo.\n\nBigLobster"),
    "en": ("Your BigLobster agents are waiting",
           "Hi {name},\n\nYour order is paid, but your agents are not working yet: {step} is still to do. It "
           "takes a few minutes from this link:\n\n{link}\n\nThe link works until {until}. If anything does "
           "not work for you, reply to this e-mail and we'll do it with you.\n\nBigLobster"),
}
_STEP = {"es": ("conectar tu web", "contarnos cómo quieres tu web"),
         "en": ("connecting your site", "telling us how you want your website")}
# A Site Launch sold on its own has no agents to wait: the reminder speaks of the website.
_REMINDER_ALONE = {
    "es": ("Tu web de BigLobster te espera",
           "Hola, {name}:\n\nTu pedido está pagado, pero tu web aún no está en marcha: falta {step}. Son unos "
           "minutos desde este enlace:\n\n{link}\n\nEl enlace vale hasta el {until}. Si algo no te funciona, "
           "responde a este correo y lo hacemos contigo.\n\nBigLobster"),
    "en": ("Your BigLobster website is waiting",
           "Hi {name},\n\nYour order is paid, but your website is not up yet: {step} is still to do. It "
           "takes a few minutes from this link:\n\n{link}\n\nThe link works until {until}. If anything does "
           "not work for you, reply to this e-mail and we'll do it with you.\n\nBigLobster"),
}


def _send_reminder(notice: dict) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a reminder is due

    lang = "en" if notice.get("lang") == "en" else "es"
    alone = notice.get("site_launch") and not [a for a in notice.get("agents") or [] if a != "site-setup"]
    subject, body = (_REMINDER_ALONE if alone else _REMINDER)[lang]
    until = datetime.fromtimestamp(notice["exp"], DIGEST_TZ).strftime("%d/%m/%Y")
    text = body.format(name=notice.get("client_name") or "", step=_STEP[lang][bool(notice.get("site_launch"))],
                       link=f"{base_url()}/conectar?o={notice['token']}", until=until)
    return maintenance_mail.send(notice["email"], subject, text)


def _who(order_id: str, notice: dict) -> str:
    return f"{notice.get('client_name') or '?'} ({order_id}, {', '.join(notice.get('agents') or []) or 'website'})"


def _digest(notices: dict, orders: dict, now: int) -> Optional[str]:
    """The last 24 hours of orders, for the CEO; None when nothing happened."""
    since = now - 86400

    def stamped(record: dict, key: str) -> bool:
        return int(record.get(key) or 0) >= since

    received = [(oid, n) for oid, n in notices.items() if n.get("received_at", 0) >= since]
    done = [(oid, r) for oid, r in orders.items() if r.get("status") == "provisioned" and stamped(r, "provisioned_at")]
    handed = [(oid, r) for oid, r in orders.items() if r.get("status") == "existing_profile" and stamped(r, "at")]
    failed = [(oid, r) for oid, r in orders.items() if r.get("status") == "failed" and stamped(r, "failed_at")]
    if not (received or done or handed or failed):
        return None
    still = [(oid, n) for oid, n in notices.items() if not _settled(orders.get(oid) or {}, now)]
    lines = [f"📋 Orders, last 24 h: {len(received)} paid, {len(done)} live, {len(handed)} handed to us, "
             f"{len(failed)} failed, {len(still)} waiting for the customer"]
    for oid, r in done:
        result = r.get("result") or {}
        how = "added to existing profile" if result.get("added_to_existing") else "new profile"
        lines.append(f"✅ {result.get('profile') or oid} · {result.get('site_url') or ''} · {how}")
    lines += [f"🧩 {r.get('profile')} · {oid} · {r.get('reason') or 'by hand'}" for oid, r in handed]
    lines += [f"⚠️ {oid} · {r.get('code')}" + (" · refund due" if r.get("refund_due") else
                                                " · retrying" if r.get("pending") else "") for oid, r in failed]
    for oid, n in still:
        days = (now - n.get("received_at", now)) // 86400
        seen = "link opened" if n.get("opened_at") else "link not opened"
        lines.append(f"⏳ {_who(oid, n)} · {seen} · day {days}")
    return "\n".join(lines)


async def once(order_id: str, key: str) -> bool:
    """True the first time ``key`` is seen for ``order_id``: a CEO notice the page can reach on
    every visit (a refund for part of an order) goes once."""
    async with rental._state_lock:
        state = rental._load_state(NOTICES_FILENAME)
        seen = state.setdefault("once", {}).setdefault(order_id, [])
        if key in seen:
            return False
        seen.append(key)
        rental._save_state(NOTICES_FILENAME, state)
    return True


async def renewal_due(order_id: str, every: int, now: Optional[float] = None) -> bool:
    """True, and stamped, when no new link was e-mailed for ``order_id`` in the last ``every``
    seconds: the expired page's button cannot be used to flood the customer's inbox."""
    now = int(time.time() if now is None else now)
    async with rental._state_lock:
        state = rental._load_state(NOTICES_FILENAME)
        renewed = state.setdefault("renewed", {})
        if now - int(renewed.get(order_id) or 0) < every:
            return False
        renewed[order_id] = now
        rental._save_state(NOTICES_FILENAME, state)
    return True


def order_email(order_id: str) -> str:
    """The customer's address as the shop's notice gave it ('' when none came)."""
    return str(((rental._load_state(NOTICES_FILENAME).get("orders") or {}).get(order_id) or {}).get("email") or "")


async def sweep(now: Optional[float] = None) -> dict[str, Any]:
    """Send what is due and return ``{"alerts": [...], "digest": str | None, "reminders_sent": n}``."""
    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        state = rental._load_state(NOTICES_FILENAME)
        orders = rental._load_state(rental.ORDERS_FILENAME)
    notices = state.get("orders", {})
    alerts, changes, due = [], {}, []
    for order_id, notice in notices.items():
        if _settled(orders.get(order_id) or {}, now) or notice.get("alerted_at"):
            continue
        age = now - notice.get("received_at", now)
        if age >= ALERT_DAYS * 86400 or notice.get("exp", 0) <= now:
            if is_rehearsal(order_id):
                continue
            why = "its link expired" if notice.get("exp", 0) <= now else f"still open after {ALERT_DAYS} days"
            seen = "opened, not finished" if notice.get("opened_at") else "never opened"
            alerts.append(f"⚠️ Paid order {_who(order_id, notice)}: {why} ({seen}). Write to "
                          f"{notice.get('email') or 'the customer'} or refund.")
            changes[order_id] = {"alerted_at": now}
            continue
        hours = [h for h in REMINDER_HOURS if age >= h * 3600 and h not in notice.get("reminded", [])]
        if hours and notice.get("email"):
            due.append((order_id, notice, hours))
    alerts += await bl_site_ops.alerts(now)  # the pool and its runner ride the same job
    failing = {}  # a step that raised this round: alerted once until a round runs it cleanly
    for step, label, run in (
            ("domain", "The customer-domain step", lambda: domain.sweep(now)),  # wants it every 10 minutes
            ("pending", "The pending-order retry", lambda: pending.sweep(now)),  # before chat and voice, which
            ("chat", "The Chat Assistant set-up", lambda: chat.sweep(now)),     # wait on the order's profile
            ("voice", "The phone receptionist set-up", lambda: voice.sweep(now)),
            ("knowledge", "The assistants' reading keys", knowledge.sweep),  # after both write their entries
            ("whatsapp", "The WhatsApp set-up", lambda: whatsapp.sweep(now)),
            ("offboarding", "The customer offboarding step", lambda: bl_offboarding.sweep(now)),
            ("redeploy", "The pool redeploy step", lambda: bl_site_ops.redeploy_sweep(now)),
            ("pool_cleanup", "The pool cleanup step", lambda: bl_site_ops.cleanup_sweep(now))):
        try:
            alerts += await run()
        except Exception as exc:  # health: allow BLE001 -- the rest of the order sweep must run; logged with its traceback
            _log.exception("order sweep step %s failed", step)
            failing[step] = (f"⚠️ {label} failed ({type(exc).__name__}: {str(exc)[:200]}); the rest of the order "
                             "sweep ran. Details in agent.log. You hear again only once it has recovered and fails anew.")
    known = state.get("failing_steps") or {}
    alerts += [text for step, text in failing.items() if step not in known]
    sent = 0
    for order_id, notice, hours in due:  # outside the lock: SMTP takes seconds
        result = await asyncio.to_thread(_send_reminder, notice)
        sent += bool(result.get("sent"))
        if not result.get("sent"):  # marked anyway: one alert, not one an hour
            alerts.append(f"⚠️ The {hours[-1]} h reminder to {notice['email']} ({order_id}) did not leave: "
                          f"{result.get('error')} {result.get('detail') or ''}".rstrip())
        changes[order_id] = {"reminded": sorted(set(notice.get("reminded", [])) | set(hours))}
    local = datetime.fromtimestamp(now, DIGEST_TZ)
    today = local.strftime("%Y-%m-%d")
    digest = None
    if local.hour == DIGEST_HOUR and state.get("digest_on") != today:
        digest = _digest(notices, orders, now)
    async with rental._state_lock:  # merged into a fresh read: a notice may have arrived meanwhile
        current = rental._load_state(NOTICES_FILENAME)
        for order_id, fields in changes.items():
            if order_id in current.get("orders", {}):
                current["orders"][order_id].update(fields)
        if local.hour == DIGEST_HOUR:
            current["digest_on"] = today
        steps_changed = set(failing) != set(known)
        if steps_changed:
            current["failing_steps"] = {step: known.get(step, now) for step in failing}
        if changes or steps_changed or local.hour == DIGEST_HOUR:
            rental._save_state(NOTICES_FILENAME, current)
    if alerts:  # each is marked once, so a stuck order or a broken step is heard once, at once
        await asyncio.to_thread(rental._notify_ceo, "\n\n".join(alerts))
    if digest:  # the daily summary stays out of Telegram
        _log.info("order sweep digest: %s", digest)
    return {"alerts": alerts, "digest": digest, "reminders_sent": sent}
