"""The customer's own WhatsApp number, connected from the connect page (fork-owned).

Messages go to the Chat Assistant and calls to the phone receptionist, whichever of the two the
customer has. The number, its Meta app and its bill are the customer's: they create the app, and give
the page two ids and a permanent token (``whatsapp_page.py`` tells them how). One runner task does the
rest (``connect_whatsapp``, ``ops/sites-runner.py``): the number's inbox in the customer's Chatwoot
account, where the lead bot already answers every inbox its Agent Bot is on, and, with the
receptionist, the number's calls over SIP to the voice Asterisk (``voz/README.md``).

A receptionist-only customer gets the inbox too: once a number is on Meta's Cloud API it stops working
in the WhatsApp app, so without it the messages people send would reach nobody.

The services count by profile, not by order: a customer who bought the chat first and the receptionist
later has one number, and connecting it again adds the calls to the inbox it already has.

Every customer uses their own Meta app and account (Brais, 2026-12-25): never one of BigLobster's, which
would reach other businesses' accounts and need Tech Provider status (``WHATSAPP-BOT-PLAN.md``).

Off until ``BL_WHATSAPP_CONNECT``, on ``/control/ajustes`` or in the service env, where it is a list: ``on`` offers messages and calls to every
customer, ``messages`` only the messages, and an order id both to that order (to try it on one of ours).
The calls need the voice server's set-up first (``voz/README.md``).

State: ``bl_whatsapp_setup.json`` (0600, the rental webhook's lock), one record per customer, moved by
the order sweep and at once by the page. The token is never on the record: it waits in the runner's
queue, is handed out once and lives in the customer's Chatwoot inbox. So nothing here retries: a
failure is shown on the page and mailed, and the customer pastes the token again.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Optional

from hermes_cli import bl_owner_settings, bl_site_ops
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, voice

WHATSAPP_FILENAME = "bl_whatsapp_setup.json"
KIND = "whatsapp"  # the receptionist's ``number_kind`` when WhatsApp is how calls reach it
_META_ID_RE = re.compile(r"^[1-9][0-9]{5,24}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{40,600}$")
_VOICE_READY = ("needs_number", "adding_number", "testing", "live")
# What the runner's error starts with when the customer can fix it; anything else is ours.
_CUSTOMER_ERRORS = ("token", "ids", "number_taken")


def _offered(order_id: str) -> str:
    """What this order is offered: ``all``, ``messages`` or nothing. The service's value: the connect
    page runs in no profile's scope."""
    values = re.findall(r"[^\s,]+", bl_owner_settings.service_value("BL_WHATSAPP_CONNECT"))
    words = {value.lower() for value in values}
    return "all" if "on" in words or order_id in values else "messages" if "messages" in words else ""


def enabled(order_id: str) -> bool:
    return bool(_offered(order_id))


def _offered_services(order_id: str) -> Optional[dict]:
    """``_services`` of what this order is offered. Caller holds the lock."""
    offered = _offered(order_id)
    return _services(order_id, calls=offered == "all") if offered else None


def _services(order_id: str, calls: bool = True) -> Optional[dict]:
    """The customer's chat and receptionist, whichever order each came in: ``{"profile", "account_id",
    "account_order", "chat", "voice", "workflow_id", "company_name", "email", "lang"}``. None while one is
    still being set up, or when neither is ready. Without ``calls`` the receptionist does not count.
    Caller holds the lock."""
    site = chat._order_profile(order_id)
    if not site:
        return None
    found: dict[str, tuple[str, dict]] = {}
    stores = (("chat", chat.CHAT_FILENAME, "chats"), ("voice", voice.VOICE_FILENAME, "voices"))
    for name, filename, key in stores if calls else stores[:1]:
        for oid, rec in (rental._load_state(filename).get(key) or {}).items():
            if rec.get("status") == "blocked" or (chat._order_profile(oid) or {}).get("profile") != site["profile"]:
                continue
            ready = bool((rec.get("done") or {}).get("registry")) if name == "chat" else (
                rec.get("status") in _VOICE_READY and bool(rec.get("workflow_id")))
            if not ready or not rec.get("account_id"):
                return None
            found[name] = (oid, rec)
    if not found:
        return None
    owner, rec = found.get("chat") or found["voice"]
    return {"profile": site["profile"], "account_id": str(rec["account_id"]), "account_order": owner,
            "chat": "chat" in found, "voice": "voice" in found,
            "workflow_id": str(found["voice"][1]["workflow_id"]) if "voice" in found else "",
            "company_name": rec.get("company_name") or site["profile"], "email": rec.get("email") or "",
            "lang": "en" if rec.get("lang") == "en" else "es"}


def _of_profile(numbers: dict, profile: str) -> tuple[Optional[str], dict]:
    return next(((oid, rec) for oid, rec in numbers.items() if rec.get("profile") == profile), (None, {}))


def facts(order_id: str) -> Optional[dict]:
    """What the page shows: the services the number would serve and where it stands. None until they
    are ready. Caller holds the lock."""
    services = _offered_services(order_id)
    if not services:
        return None
    _, rec = _of_profile(rental._load_state(WHATSAPP_FILENAME).get("numbers") or {}, services["profile"])
    return {"chat": services["chat"], "voice": services["voice"],
            **{k: str(rec.get(k) or "") for k in ("status", "error", "number", "calls", "callback_url", "verify_token", "app_id")}}


async def connect(order_id: str, phone_number_id: str, waba_id: str, token: str) -> Optional[str]:
    """What the customer typed, to the runner. None, or ``bad_ids`` / ``bad_token`` / ``taken`` /
    ``not_ready``."""
    phone_number_id, waba_id, token = phone_number_id.strip(), waba_id.strip(), token.strip()
    if not _META_ID_RE.match(phone_number_id) or not _META_ID_RE.match(waba_id) or phone_number_id == waba_id:
        return "bad_ids"
    if not _TOKEN_RE.match(token):
        return "bad_token"
    now = int(time.time())
    async with rental._state_lock:
        services = _offered_services(order_id)
        if not services:
            return "not_ready"
        state = rental._load_state(WHATSAPP_FILENAME)
        numbers = state.setdefault("numbers", {})
        key, rec = _of_profile(numbers, services["profile"])
        if rec.get("status") == "connecting":
            return "not_ready"
        if any(other.get("phone_number_id") == phone_number_id and oid != key for oid, other in numbers.items()):
            return "taken"
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        task_id = bl_site_ops.queue_task(ops, "connect_whatsapp", {
            "order_id": services["account_order"], "account_id": services["account_id"],
            "company_name": services["company_name"], "profile": services["profile"],
            "phone_number_id": phone_number_id, "waba_id": waba_id, "whatsapp_token": token,
            "workflow_id": services["workflow_id"]}, now)
        numbers[key or order_id] = {**rec, "status": "connecting", "error": "", "profile": services["profile"],
                                    "phone_number_id": phone_number_id, "waba_id": waba_id, "task_id": task_id,
                                    "requested_at": now}
        rental._save_state(bl_site_ops.OPS_FILENAME, ops)
        rental._save_state(WHATSAPP_FILENAME, state)
    return None


def _calls_live(services: Optional[dict], number: str, now: int) -> None:
    """A receptionist still without a number has one now: on to the test call, as with a phone number.
    One with its own phone number keeps it, and answers both. Caller holds the lock."""
    if not services:
        return
    state = rental._load_state(voice.VOICE_FILENAME)
    for rec in (state.get("voices") or {}).values():
        if rec.get("profile") != services["profile"] or str(rec.get("workflow_id")) != services["workflow_id"]:
            continue
        if rec.get("status") == "needs_number":
            rec.update(status="testing", number=number, number_kind=KIND, number_error="", number_set_at=now, attempts=0)
        elif rec.get("number_kind") == KIND:
            rec["number"] = number
        else:
            continue
        rental._save_state(voice.VOICE_FILENAME, state)


def _settle(rec: dict, outcome: dict, verify_token: str, services: Optional[dict], now: int) -> list[str]:
    """A finished task on the record; the CEO's alerts."""
    rec.pop("task_id", None)
    who = f"WhatsApp of {(services or {}).get('company_name') or rec['profile']} ({rec['profile']})"
    if outcome.get("status") != "done":
        error = str(outcome.get("error") or "the runner's task was lost")
        kind = error.split(":", 1)[0]
        rec.update(status="failed", error=kind if kind in _CUSTOMER_ERRORS else "failed")
        return [] if rec["error"] in ("token", "ids") else [f"⚠️ {who} was not connected: {error}"]
    rec.update(status="connected", error="", number=outcome["number"], calls=outcome["calls"],
               inbox_id=outcome["inbox_id"], app_id=outcome.get("app_id") or "", verify_token=verify_token, connected_at=now,
               callback_url=f"{outcome['base_url']}/webhooks/whatsapp/{outcome['number']}")
    if rec["calls"] == "live":
        _calls_live(services, rec["number"], now)
    if rec["calls"] in ("failed", "unavailable"):
        return [f"⚠️ {who}: messages connected on {rec['number']}, calls {rec['calls']}. "
                "The reason is in /var/log/bl-sites-runner.log on the server."]
    return [f"✅ {who} connected on {rec['number']} (calls: {rec['calls']})."]


async def sweep(now: Optional[float] = None, only: Optional[str] = None) -> list[str]:
    """Settle every number whose task finished (or ``only`` that order's customer's); the CEO's alerts."""
    now = int(now if now is not None else time.time())
    alerts: list[str] = []
    mails: list[tuple[str, dict, Any]] = []
    async with rental._state_lock:
        state = rental._load_state(WHATSAPP_FILENAME)
        numbers = state.get("numbers") or {}
        waiting = {oid: rec for oid, rec in numbers.items() if rec.get("status") == "connecting"}
        if only:
            profile = (chat._order_profile(only) or {}).get("profile")
            waiting = {oid: rec for oid, rec in waiting.items() if rec.get("profile") == profile}
        if not waiting:
            return []
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        for order_id, rec in waiting.items():
            task_id = str(rec.get("task_id") or "")
            outcome = bl_site_ops.task_outcome(ops, task_id) or {}
            if outcome.get("status") in ("queued", "running"):
                continue
            services = _services(order_id)
            alerts += _settle(rec, outcome, bl_site_ops.task_secret(ops, task_id) or "", services, now)
            bl_site_ops.drop_task_secret(ops, task_id)
            mails.append((order_id, dict(rec), services))
        if mails:
            rental._save_state(bl_site_ops.OPS_FILENAME, ops)
            rental._save_state(WHATSAPP_FILENAME, state)
    for order_id, rec, services in mails:
        sent = await asyncio.to_thread(_mail, order_id, rec, services or {})
        if not sent.get("sent"):
            alerts.append(f"⚠️ The WhatsApp e-mail of {rec['profile']} did not leave: {sent.get('error')}")
    return alerts


_MAIL = {
    "es": {"connected": ("Tu WhatsApp está conectado: falta terminar en Meta",
                         "Hola:\n\nYa hemos conectado el WhatsApp {number}. Queda terminar en tu app de Meta: "
                         "la página te dice qué pulsar, con los enlaces, y cómo probarlo.\n\n{link}\n\nBigLobster\n"),
           "failed": ("No hemos podido conectar tu WhatsApp",
                      "Hola:\n\nNo hemos podido conectar tu WhatsApp. La página te dice qué ha pasado y te deja "
                      "volver a intentarlo.\n\n{link}\n\nBigLobster\n")},
    "en": {"connected": ("Your WhatsApp is connected: finish at Meta",
                         "Hi,\n\nWe've connected the WhatsApp number {number}. What's left is in your Meta app: "
                         "the page tells you what to press, with the links, and how to test it.\n\n{link}\n\nBigLobster\n"),
           "failed": ("We couldn't connect your WhatsApp",
                      "Hi,\n\nWe couldn't connect your WhatsApp. The page tells you what happened and lets you try "
                      "again.\n\n{link}\n\nBigLobster\n")},
}


def _mail(order_id: str, rec: dict, services: dict) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    lang = services.get("lang") or "es"
    to = services.get("email") or domain._profile_env(rec["profile"]).get("MAINT_REPORT_EMAIL", "")
    subject, body = _MAIL[lang][rec["status"]]
    return maintenance_mail.send(to, subject, body.format(
        number=rec.get("number", ""), link=voice._number_link(order_id) or voice._NO_LINK[lang]))
