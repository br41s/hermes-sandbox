"""Paid orders the connect page could not finish at once, finished without anyone (fork-owned).

BigLobster sells software through a Merchant of Record: nothing is set up by hand. When
provisioning fails on the page (the Site Launch pool is empty, a site did not answer, a run
crashed), the order record keeps what the customer gave (``pending``, ``connect_order``,
``connect_inputs``) and the order sweep (``notices.sweep``, every 10 minutes) tries again every
``RETRY_EVERY``. The page reloads itself and moves on once the order is done; the customer gets
an e-mail either way.

Past ``GIVE_UP_AFTER`` the order is ``refund_due``: the customer is told by e-mail and on the
page that the payment comes back, and the CEO is told to refund it on the MoR. Code never moves
a payment.

``pending_since`` (the first failure) starts the 48 hours, ``last_try_at`` the 30 minutes and
``attempts`` counts them; they survive ``provision_order`` rewriting the record on each try
(``site_launch.provision`` carries them).

A retry cut short by a restart leaves its claim (``in_progress``) behind; once that is older than
``rental.STALE_IN_PROGRESS_SECONDS`` the order counts as waiting again (``_waiting``).

The CEO hears of a pending order twice: when it first fails (``first_failure``) and when it is
given up. A retry that fails again is quiet; one that succeeds says so in the sweep's alerts.

``connect_inputs`` of a Site Launch order are ``site_launch.provision``'s; of a connected site,
``site`` (``url``, ``platform``, ``add_to``), ``wp``, ``panel_password``, ``openrouter_key``,
``publish_mode`` and ``runs_per_week``. They hold secrets: the orders file is 0600 and drops
them when the order is provisioned (the record is replaced) or given up.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import flow

_log = logging.getLogger(__name__)

RETRY_EVERY = 30 * 60
GIVE_UP_AFTER = 48 * 3600


def _lang(order: dict) -> str:
    return "en" if order.get("lang") == "en" else "es"


def _first_article(jobs: Optional[list]) -> bool:
    return any(job.get("first_run_job_id") for job in jobs or [])


# ── keeping an order ────────────────────────────────────────────────────────

async def keep(order: dict, inputs: dict, code: str, detail: str, now: Optional[float] = None) -> bool:
    """Record a failed order with what the customer gave, for the sweep to finish it.

    Returns True on its first failure (the caller tells the CEO once), False on a later one.
    An order provisioned meanwhile is left alone.
    """
    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        entry = orders.get(order["order_id"]) or {}
        if entry.get("status") == "provisioned":
            return False
        first = not entry.get("pending_since")
        entry.update(status="failed", code=code, detail=detail, pending=True, connect_order=order,
                     connect_inputs=inputs, failed_at=entry.get("failed_at") or now, last_try_at=now,
                     pending_since=entry.get("pending_since") or now, attempts=int(entry.get("attempts") or 0) + 1,
                     slug=order.get("slug"), via="connect")
        if order.get("site_launch"):
            entry["site_launch"] = True
        orders[order["order_id"]] = entry
        rental._save_state(rental.ORDERS_FILENAME, orders)
    return first


def first_failure(order: dict, code: str, detail: str, what: str) -> None:
    """The one CEO notice of a newly pending order."""
    rental._notify_ceo(f"⚠️ Connect: order {order['order_id']} ({order['client_name']}) {what} could not be "
                       f"finished on the page and will be retried every {RETRY_EVERY // 60} minutes for "
                       f"{GIVE_UP_AFTER // 3600} hours, then refunded.\nCode: {code}\n{detail}")


# ── finishing a connected site (the page and the retry) ─────────────────────

def _done(order: dict, inputs: dict) -> dict:
    site = inputs["site"]
    if not order["agents"]:  # the Chat Assistant or the receptionist alone
        return {"site_url": site["url"], "publish_mode": "", "runs_per_week": 0,
                "platform": site.get("platform"), "chat_only": True}
    mode = inputs.get("publish_mode") or "draft"
    if site.get("add_to"):  # the profile's own mode: its running agents publish that way
        mode = "draft" if flow.profile_has_key(site["add_to"], "SITE_PUBLISH_MODE") else "live"
    return {"site_url": site["url"], "publish_mode": mode, "runs_per_week": inputs["runs_per_week"],
            "platform": site.get("platform")}


def _finish_site_now(order: dict, inputs: dict) -> dict[str, Any]:
    session = {key: inputs.get(key) for key in ("site", "wp", "panel_password", "openrouter_key", "topics")}
    runs = inputs["runs_per_week"]
    if inputs["site"].get("add_to"):
        code, detail, result = flow.add_site_agents(order, session, runs)
    else:
        code, detail, result = flow.provision_site(order, session, inputs.get("publish_mode") or "draft", runs)
    if code:
        return {"status": "failed", "code": code, "detail": detail}
    assert result is not None  # both return a result whenever they return no code
    return {"status": "provisioned", "result": result}


async def finish_site(order: dict, inputs: dict) -> dict[str, Any]:
    """Provision a connected site's order, or add its agents to the site's profile; the caller
    holds the order's claim. Records a success.

    Returns ``{"status": "provisioned", "done", "dropped"}`` (``dropped``: agents the profile
    could not take, each with its code, refunded), ``{"status": "refused", "code"}`` for a refusal
    only the customer can fix (``not_owner``), or ``{"status": "failed", "code", "detail"}``.
    """
    outcome = await asyncio.to_thread(_finish_site_now, order, inputs)
    if outcome["status"] == "failed":
        if outcome["code"] == "not_owner":
            return {"status": "refused", "code": "not_owner"}
        return outcome
    result = outcome["result"]
    done = await asyncio.to_thread(_done, order, inputs)
    dropped = dict(result.get("dropped") or {})
    record = {"order_id": order["order_id"], "profile": result["profile"], **done, "jobs": result["jobs"]}
    if inputs["site"].get("add_to"):
        record["added_to_existing"] = True
    if dropped:
        record["dropped"] = dropped
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        orders[order["order_id"]] = {"status": "provisioned", "provisioned_at": int(time.time()),
                                     "via": "connect", "result": record}
        rental._save_state(rental.ORDERS_FILENAME, orders)
    if dropped:
        refund_part(order, dropped)
        done["dropped"] = dropped
    done["first_article"] = _first_article(result["jobs"])
    return {"status": "provisioned", "done": done, "dropped": dropped}


# ── refunds (the CEO moves the money on the MoR; code never does) ───────────

_WHY = {"already_present": "already runs on the site (paid twice)",
        "site_setup_on_live_site": "builds a blank site, and this site is already live",
        "exclusive_agents": "would race the page fill already done on this site",
        "needs_old_site": "needs an old site to read from",
        "unsupported": "does not run on this platform yet",
        "manual": "is not set up by the connect page"}


def refund_part(order: dict, agents: dict[str, str]) -> None:
    """Tell the CEO to refund the part of an order for ``agents`` (agent → code)."""
    lines = "\n".join(f"· {agent}: {_WHY.get(code, code)}" for agent, code in agents.items())
    rental._notify_ceo(f"💸 Refund on the MoR: order {order['order_id']} ({order['client_name']}), the part for:\n"
                       f"{lines}\nThe customer was told on the page that this part is refunded.")


# ── the sweep ───────────────────────────────────────────────────────────────

_GIVE_UP_MAIL = {
    "es": ("Te devolvemos el pago de tu pedido",
           "Hola, {name}:\n\nNo hemos conseguido poner en marcha tu pedido en 48 horas, así que te devolvemos "
           "el pago. Te llega en los próximos días por el mismo medio con el que pagaste; no tienes que hacer "
           "nada.\n\nSentimos las molestias.\n\nBigLobster\n"),
    "en": ("We are refunding your order",
           "Hi {name},\n\nWe couldn't get your order running within 48 hours, so we are refunding it. The money "
           "reaches you in the next few days through the payment method you used; there's nothing you need to "
           "do.\n\nSorry for the trouble.\n\nBigLobster\n"),
}
_READY_MAIL = {
    "es": ("Tus agentes ya están en marcha",
           "Hola, {name}:\n\nTu pedido ya está en marcha en {site}. Si vuelves a abrir el enlace de tu pedido, "
           "verás los detalles.\n\nBigLobster\n"),
    "en": ("Your agents are now running",
           "Hi {name},\n\nYour order is now running on {site}. Open your order link again to see the "
           "details.\n\nBigLobster\n"),
}


def _mail(order: dict, which: dict, **fields: str) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = which[_lang(order)]
    return maintenance_mail.send(flow._report_email(order), subject,
                                 body.format(name=order.get("client_name", ""), **fields))


def _waiting(entry: dict, now: float) -> bool:
    """A pending order no run holds: failed, or claimed by a retry that Hermes stopped in the middle of."""
    if not entry.get("pending"):
        return False
    return entry.get("status") == "failed" or rental.stale_claim(entry, now)


async def _claim(order_id: str, now: int) -> bool:
    """Claim a pending order for one retry, keeping its record; False when it is not to be run."""
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        entry = orders.get(order_id) or {}
        if not _waiting(entry, now):
            return False
        orders[order_id] = {**entry, "status": "in_progress", "started_at": now}
        rental._save_state(rental.ORDERS_FILENAME, orders)
    return True


async def retry(order_id: str, now: Optional[float] = None) -> dict[str, Any]:
    """Provision a pending order again from what the customer gave on the page."""
    from hermes_cli.bl_connect import site_launch  # health: allow PLC0415 -- site_launch keeps its failures here

    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        entry = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    if entry.get("status") == "provisioned":
        return {"status": "provisioned", "payload": entry.get("result") or {}, "replay": True}
    if not entry.get("pending") or not entry.get("connect_order") or not entry.get("connect_inputs"):
        return {"status": "failed", "code": "not_pending", "detail": f"{order_id} is not a pending connect order"}
    order, inputs = entry["connect_order"], entry["connect_inputs"]
    if site_launch.is_site_launch(order):  # provision_order claims it, and keeps a failure here again
        return await site_launch.provision(order, inputs, quiet=True)
    if not await _claim(order_id, now):
        return {"status": "in_progress"}
    try:
        outcome = await finish_site(order, inputs)
    except Exception as exc:  # health: allow BLE001 -- a crash must leave the order pending, never claimed
        _log.exception("connect: retrying order %s crashed", order_id)
        outcome = {"status": "failed", "code": "internal", "detail": f"{type(exc).__name__}: {exc}"}
    if outcome["status"] != "provisioned":  # a refusal only the customer can fix waits for them, as a failure
        await keep(order, inputs, outcome.get("code") or "internal", outcome.get("detail") or "", now)
        return {"status": "failed", "code": outcome.get("code"), "detail": outcome.get("detail")}
    await asyncio.to_thread(_mail, order, _READY_MAIL, site=inputs["site"]["url"])
    return {"status": "provisioned", "payload": outcome["done"], "replay": False}


async def _give_up(order_id: str, entry: dict, now: int) -> Optional[str]:
    order = entry["connect_order"]
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        current = orders.get(order_id) or {}
        if not _waiting(current, now):
            return None
        current.update(status="failed", pending=False, refund_due=True, refund_due_at=now)
        current.pop("connect_inputs", None)  # the customer's secrets go with the order's last chance
        orders[order_id] = current
        rental._save_state(rental.ORDERS_FILENAME, orders)
    sent = await asyncio.to_thread(_mail, order, _GIVE_UP_MAIL)
    mailed = "the customer was e-mailed" if sent.get("sent") else f"the e-mail to the customer failed ({sent.get('error')})"
    return (f"💸 Refund on the MoR: order {order_id} ({order.get('client_name')}) could not be provisioned in "
            f"{GIVE_UP_AFTER // 3600} hours ({entry.get('attempts', 0)} attempts, last code {entry.get('code')}); "
            f"{mailed}. Refund it in full.")


async def sweep(now: Optional[float] = None) -> list[str]:
    """Retry what is due and give up what is past ``GIVE_UP_AFTER``; the CEO's alerts."""
    now = int(now if now is not None else time.time())
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
    due = [(order_id, entry) for order_id, entry in orders.items()
           if isinstance(entry, dict) and _waiting(entry, now)
           and entry.get("connect_order") and entry.get("connect_inputs")]
    alerts = []
    for order_id, entry in due:  # one at a time: a retry provisions a profile
        if now - int(entry.get("pending_since") or entry.get("failed_at") or now) >= GIVE_UP_AFTER:
            alert = await _give_up(order_id, entry, now)
            if alert:
                alerts.append(alert)
            continue
        if now - int(entry.get("last_try_at") or 0) < RETRY_EVERY:
            continue
        outcome = await retry(order_id, now)
        if outcome["status"] == "provisioned" and not outcome.get("replay"):
            alerts.append(f"✅ Connect: order {order_id} ({entry['connect_order'].get('client_name')}) was "
                          f"provisioned on an automatic retry ({int(entry.get('attempts') or 0) + 1} attempts).")
    return alerts
