"""The phone receptionist («Ali»), turned on from the connect page (fork-owned).

Phase E2 of ``tasks/fase-e-autoservicio-plan.md``: a customer turns on their own receptionist with
no BigLobster intervention. An order whose link names ``ai-receptionist`` (in ``agents`` or in
``manual``) gets, once its profile exists:

1. ``create_voice_flow`` for the sites runner (``ops/sites-runner.py`` → ``ops/dograh_voice.py``):
   in Dograh, a Bearer credential with the receptionist's own webhook secret (made here), a
   provider connection with the customer's OpenRouter key (``sk-or-``: voice is paid on the
   customer's key, Brais 17/12/2026), copies of the template's tools, and the flow cloned from the
   template, realtime ``google/gemini-3.8-live``.
2. A Chatwoot account: the chat's, when the order has the Chat Assistant too (its record in
   ``chat.py``; this waits for its registry entry); else ``create_phone_inbox``, an account with only
   the «Teléfono» inbox.
3. The lead bot's registry entry with ``voiceWebhookSecret`` and ``voiceLive: false``: notes and
   notices go to BigLobster, not to the customer, until the test call passes.
4. The number, typed by the customer on the page (``set_number``): ``set_voice_number`` gives the
   customer a Twilio SIP user of their own (E3's ``/opt/voz/sip_clientes.py``) and routes that user
   in Dograh to the flow. Their public digits never route anything: Asterisk trusts Twilio by IP,
   so any Twilio account could dial them. The SIP password comes back once, through
   ``bl_site_ops``'s task secrets, and stays on the record only until the line is live: the page
   shows the TwiML with it while the customer sets up Twilio. The customer buys the number
   themselves, in their name; BigLobster never buys numbers for customers. Twilio only until
   Zadarma's IPs are open on the firewall (E3).
5. The test call: ``check_voice_test`` counts phone calls of 10 s or more on the flow since the
   number was set, when the customer presses the button and every 30 minutes. One is enough:
   ``voiceLive`` goes, the customer gets an e-mail and the CEO hears it.

On a bl-site site, the two e-mails that wait on or report the customer (the number, then the line
live) are also left as one notice in the customer's own panel (``chat.post_notice``), once each.

State: ``bl_voice_setup.json`` (0600, the rental webhook's lock), one record per order, moved every
10 minutes by the order sweep (``sweep``) and at once by the page. One runner task per record at a
time; a step that fails ``MAX_ATTEMPTS`` times leaves the record ``blocked`` (``retry`` in the pod
sends it on), any error counts toward an alert after two in a row. Nothing here logs a key or a
secret: the OpenRouter key goes from the profile's ``.env`` to the runner in the task, once.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import logging
import re
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

from hermes_cli import bl_chat_registry
from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops
from hermes_cli.bl_connect import chat, domain, flow, order_link

_log = logging.getLogger(__name__)

KEY = "ai-receptionist"
VOICE_FILENAME = "bl_voice_setup.json"
NUMBER_KINDS = ("forward", "twilio")  # Zadarma / SIP once its IPs are open on the firewall (E3)
SIP_HOST = "62.83.91.62"  # netcup-nue, Asterisk (voz/README.md)
AFTER_DIAL_URL = "https://wa.biglobster.top/voice/after-dial/"  # the lead bot, voicemail
MAX_ATTEMPTS = 3
ERRORS_TO_ALERT = 2
STUCK_DAYS = 14
TEST_CHECK_EVERY = 1800
_DONE = ("live", "blocked")
_E164_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")
# The step each status waits on, when no task is in flight: (task type, next status on done).
_STEP_TASKS = {"creating_flow": "create_voice_flow", "creating_inbox": "create_phone_inbox",
               "adding_number": "set_voice_number"}


def split(order: dict) -> tuple[dict, bool]:
    """``(order without ai-receptionist, whether it had it)``, as ``chat.split``."""
    agents, manual = list(order.get("agents") or []), order.get("manual")
    wanted = KEY in agents or (isinstance(manual, list) and KEY in manual)
    if not wanted:
        return order, False
    out = {**order, "agents": [a for a in agents if a != KEY]}
    if isinstance(manual, list):
        out["manual"] = [m for m in manual if m != KEY]
    return out, True


def normalize_number(raw: str) -> Optional[str]:
    """``+<digits>`` (E.164) from what a person types (spaces, dots, dashes, brackets, ``00``), or None."""
    text = re.sub(r"[\s.\-()/]", "", str(raw or ""))[:30]
    if text.startswith("00"):
        text = "+" + text[2:]
    return text if _E164_RE.match(text) else None


# ── the connect page ────────────────────────────────────────────────────────

async def request(order: dict, openrouter_key: Optional[str] = None, now: Optional[float] = None) -> None:
    """Record the order's receptionist and start it now if its profile exists. ``openrouter_key``:
    the one the page just asked for, when the profile has none."""
    order_id = order["order_id"]
    async with rental._state_lock:
        state = rental._load_state(VOICE_FILENAME)
        voices = state.setdefault("voices", {})
        if order_id not in voices:
            voices[order_id] = {
                "status": "waiting_order", "requested_at": int(now if now is not None else time.time()),
                "lang": flow._customer_lang(order), "company_name": str(order.get("client_name") or "")[:120],
                "email": flow._report_email(order) or "", "voice_webhook_secret": secrets.token_urlsafe(32),
                "attempts": 0, "errors": 0, "alerted": {}}
            if openrouter_key:
                voices[order_id]["openrouter_key"] = openrouter_key
            rental._save_state(VOICE_FILENAME, state)
    await sweep(now, only=order_id)


def after_dial_url(rec: dict) -> str:
    """Where Twilio asks what to do when the receptionist did not answer (voicemail). The token
    is derived, so the webhook secret stays out of the customer's Twilio; ``afterDialToken`` in
    ``scripts/whatsapp-lead-bot/src/registry.js`` makes the same one."""
    secret = str(rec.get("voice_webhook_secret") or "")
    if not secret:
        return ""
    token = hmac.new(secret.encode(), b"after-dial", hashlib.sha256).hexdigest()[:40]
    return f"{AFTER_DIAL_URL}{token}?l={'en' if rec.get('lang') == 'en' else 'es'}"


def facts(order_id: str) -> Optional[dict]:
    """What the done page shows about the order's receptionist. Caller holds the lock."""
    rec = (rental._load_state(VOICE_FILENAME).get("voices") or {}).get(order_id)
    if not rec:
        return None
    return {"status": rec.get("status", ""), "number": rec.get("number", ""), "number_kind": rec.get("number_kind", ""),
            "number_error": rec.get("number_error", ""), "test_checked_at": int(rec.get("test_checked_at") or 0),
            "test_pending": bool(rec.get("task_id")) and rec.get("task_kind") == "check_voice_test",
            "test_seen": bool(rec.get("test_seen")),
            # Shown while the customer sets up Twilio; dropped once the line is live.
            "sip_user": rec.get("sip_user", "") if rec.get("status") == "testing" else "",
            "sip_password": rec.get("sip_password", "") if rec.get("status") == "testing" else "",
            "after_dial_url": after_dial_url(rec) if rec.get("status") == "testing" else ""}


async def set_number(order_id: str, kind: str, number: str) -> Optional[str]:
    """The customer's number and how it reaches us; None, or ``bad_number`` / ``number_taken`` /
    ``not_ready``. Only while the receptionist waits for one, or answers WhatsApp calls alone."""
    clean = normalize_number(number)
    if kind not in NUMBER_KINDS or clean is None:
        return "bad_number"
    async with rental._state_lock:
        state = rental._load_state(VOICE_FILENAME)
        voices = state.get("voices") or {}
        rec = voices.get(order_id)
        only_whatsapp = rec and rec.get("number_kind") == "whatsapp" and rec.get("status") in ("testing", "live")
        if not rec or not (rec.get("status") == "needs_number" or only_whatsapp):
            return "not_ready"
        if any(other.get("number") == clean for oid, other in voices.items() if oid != order_id):
            return "number_taken"
        rec.update(number=clean, number_kind=kind, number_error="", status="adding_number", attempts=0)
        rental._save_state(VOICE_FILENAME, state)
    await sweep(only=order_id)
    return None


async def request_test(order_id: str) -> Optional[str]:
    """The customer says they made the test call: look for it now. None, or ``not_ready``."""
    async with rental._state_lock:
        state = rental._load_state(VOICE_FILENAME)
        rec = (state.get("voices") or {}).get(order_id)
        if not rec or rec.get("status") != "testing":
            return "not_ready"
        rec["test_requested"] = True
        rental._save_state(VOICE_FILENAME, state)
    await sweep(only=order_id)
    return None


# ── one round for one order ─────────────────────────────────────────────────

def _failed(rec: dict, error: str) -> None:
    rec["errors"] = rec.get("errors", 0) + 1
    rec["last_error"] = error[:300]


def _ok(rec: dict) -> None:
    rec.update(errors=0, last_error=None, attempts=0)


def _openrouter_key(rec: dict) -> str:
    return domain._profile_env(rec["profile"]).get("OPENROUTER_API_KEY") or rec.get("openrouter_key") or ""


def _task_params(rec: dict, order_id: str, task_type: str, now: int) -> Optional[dict]:
    """The runner task's parameters, or None (with the error on the record) when one is missing."""
    if task_type == "create_voice_flow":
        key = _openrouter_key(rec)
        if not key.startswith("sk-or-"):
            _failed(rec, f"profile {rec['profile']} has no OpenRouter key (sk-or-) for the receptionist")
            return None
        return {"order_id": order_id, "company_name": rec["company_name"] or rec["profile"], "lang": rec.get("lang"),
                "openrouter_key": key, "voice_webhook_secret": rec["voice_webhook_secret"]}
    if task_type == "create_phone_inbox":
        if not rec.get("email"):
            rec["email"] = domain._profile_env(rec["profile"]).get("MAINT_REPORT_EMAIL", "")
        if not rec["email"]:
            _failed(rec, "no e-mail address to invite to Chatwoot")
            return None
        return {"order_id": order_id, "company_name": rec["company_name"] or rec["profile"],
                "customer_email": rec["email"], "site_url": chat._site_url(rec)}
    if task_type == "set_voice_number":
        return {"workflow_id": rec["workflow_id"], "number": rec["number"], "profile": rec["profile"],
                "label": rec["company_name"] or rec["profile"]}
    return {"workflow_id": rec["workflow_id"], "since": rec["number_set_at"]}  # check_voice_test


def _flow_made(rec: dict, outcome: dict, _now: int) -> None:
    rec.update(workflow_id=outcome["workflow_id"], status="waiting_chat")  # _account decides


def _inbox_made(rec: dict, outcome: dict, _now: int) -> None:
    rec.update(account_id=outcome["account_id"], inbox_id=outcome["inbox_id"])


def _number_set(rec: dict, outcome: dict, now: int) -> None:
    rec.update(status="testing", number_set_at=now, phone_number_id=outcome["phone_number_id"],
               sip_user=outcome["sip_user"], sip_password=outcome["sip_password"],
               test_seen=False, test_checked_at=0)  # a WhatsApp test call says nothing of this number


def _test_checked(rec: dict, outcome: dict, now: int) -> None:
    rec.update(test_checked_at=now, test_seen=int(outcome.get("calls") or 0) > 0)


_ON_DONE = {"create_voice_flow": _flow_made, "create_phone_inbox": _inbox_made,
            "set_voice_number": _number_set, "check_voice_test": _test_checked}


def _settle(rec: dict, outcome: Optional[dict], now: int) -> None:
    """The in-flight task's outcome on the record; nothing while it is queued or running."""
    outcome = outcome or {}
    if outcome.get("status") in ("queued", "running"):
        return
    kind = rec.pop("task_kind", None)
    rec.pop("task_id", None)
    if outcome.get("status") == "done" and not (kind == "set_voice_number" and not outcome.get("sip_password")):
        if kind in _ON_DONE:
            _ON_DONE[kind](rec, outcome, now)
        _ok(rec)
        return
    error = str(outcome.get("error") or "the runner's task was lost")
    if outcome.get("status") == "done":
        error = "the SIP password was not kept for this order"
    _failed(rec, f"{kind}: {error}")
    if kind == "check_voice_test":
        return  # asked again in 30 minutes; never blocks the record
    if kind == "set_voice_number" and error.startswith("number_taken"):
        rec.update(status="needs_number", number_error="number_taken", number="", attempts=0)
        return
    rec["attempts"] = rec.get("attempts", 0) + 1
    if rec["attempts"] >= MAX_ATTEMPTS:
        rec.update(blocked_status=rec["status"], status="blocked")


async def _account(order_id: str, rec: dict, chat_rec: Optional[dict]) -> None:
    """After the flow: the registry entry on the chat's account, or on a «Teléfono»-only account."""
    if rec["status"] == "waiting_chat":
        if chat_rec is None:  # no Chat Assistant in this order
            rec["status"] = "creating_inbox"
            return
        if not (chat_rec.get("account_id") and (chat_rec.get("done") or {}).get("registry")):
            return  # its entry comes first; the chat's own alerts cover a stuck chat
        rec["account_id"] = chat_rec["account_id"]
        await bl_chat_registry.set_voice(rec["profile"], rec["account_id"],
                                         {"voiceWebhookSecret": rec["voice_webhook_secret"], "voiceLive": False})
    elif rec["status"] == "creating_inbox" and rec.get("account_id"):
        entry = {"siteUrl": chat._site_url(rec), "openrouterApiKey": _openrouter_key(rec),
                 "alertEmail": rec.get("email") or "", "companyName": rec.get("company_name") or "",
                 "enabled": True, "voiceWebhookSecret": rec["voice_webhook_secret"], "voiceLive": False}
        if rec.get("platform") == "wordpress":
            entry.update(knowledgeUrl=f"{flow.base_url()}/api/bl/knowledge?client={rec['profile']}",
                         knowledgeToken=await asyncio.to_thread(chat.knowledge_token, rec["profile"]))
        await bl_chat_registry.upsert(rec["profile"], rec["account_id"], entry)
    else:
        return
    rec.pop("openrouter_key", None)  # Dograh and the registry hold it now
    rec["status"] = "needs_number"
    _ok(rec)
    sent = await asyncio.to_thread(_mail_number, order_id, rec)  # the customer's turn: told, not left to find out
    if not sent.get("sent"):
        _failed(rec, f"number e-mail: {sent.get('error')}")


async def _go_live(rec: dict, now: int) -> list[str]:
    await bl_chat_registry.set_voice(rec["profile"], rec["account_id"], {"voiceLive": True})
    rec.pop("sip_password", None)  # in the customer's Twilio now; sip_clientes.py clave-nueva makes another
    rec.update(status="live", live_at=now)
    sent = await asyncio.to_thread(_mail_live, rec)
    if not sent.get("sent"):
        _failed(rec, f"live e-mail: {sent.get('error')}")
    return [f"✅ Phone receptionist live for {rec.get('company_name') or rec['profile']} on {rec['number']} "
            f"({rec['profile']})."]


def _queue_next(rec: dict, order_id: str, queue: list, now: int) -> None:
    """The step the record waits on, as one runner task (none while another is in flight)."""
    if rec.get("task_id") or rec["status"] in _DONE:
        return
    task_type = _STEP_TASKS.get(rec["status"])
    if rec["status"] == "testing":
        last = rec.get("test_queued_at") or rec.get("number_set_at") or now
        if not (rec.pop("test_requested", False) or now - last >= TEST_CHECK_EVERY):
            return
        task_type, rec["test_queued_at"] = "check_voice_test", now
    if task_type is None or (task_type == "create_phone_inbox" and rec.get("account_id")):
        return
    params = _task_params(rec, order_id, task_type, now)
    if params is not None:
        queue.append((task_type, params))
        rec["task_kind"] = task_type


async def _advance(order_id: str, rec: dict, site: Optional[dict], outcome: Optional[dict],
                   chat_rec: Optional[dict], now: int) -> dict:
    """One round for one order: ``{"record", "queue", "alerts"}``."""
    rec, queue, alerts = copy.deepcopy(rec), [], []
    if rec["status"] == "waiting_order" and site:
        rec.update(status="creating_flow", profile=site["profile"], site_url=site["site_url"], platform=site["platform"])
    if rec.get("task_id"):
        _settle(rec, outcome, now)
    if rec["status"] in ("waiting_chat", "creating_inbox") and not rec.get("task_id"):
        await _account(order_id, rec, chat_rec)
    if rec["status"] == "testing" and rec.get("test_seen") and not rec.get("task_id"):
        alerts += await _go_live(rec, now)
    if rec.get("platform") == "bl-site":
        await asyncio.to_thread(_panel_notices, order_id, rec, (site or {}).get("panel_password", ""))
    await asyncio.to_thread(_queue_next, rec, order_id, queue, now)
    return {"record": rec, "queue": queue, "alerts": alerts}


# ── e-mail and alerts ───────────────────────────────────────────────────────

_LIVE_MAIL = {
    "es": ("Tu recepcionista ya atiende el teléfono",
           "Hola:\n\nTu llamada de prueba ha llegado bien: desde ahora tu recepcionista atiende las llamadas del "
           "{number}.\n\nDespués de cada llamada te llega por correo una nota con quién llamó, qué quería y, si lo "
           "hay, el pedido.\n\nSi algo no te encaja, responde a este correo.\n\nBigLobster\n"),
    "en": ("Your receptionist is now answering the phone",
           "Hi,\n\nYour test call came through: from now on your receptionist answers calls to {number}.\n\n"
           "After each call you'll get an e-mail note with who called, what they wanted and, if there is one, "
           "the order.\n\nIf anything doesn't look right, reply to this e-mail.\n\nBigLobster\n"),
}


_NUMBER_MAIL = {
    "es": ("Tu recepcionista está lista: falta tu número",
           "Hola:\n\nTu recepcionista ya está preparada. Solo falta conectarle tu número de teléfono: el número lo "
           "contratas tú, a tu nombre, en Twilio, y la página te dice paso a paso qué poner.\n\n{link}\n\n"
           "BigLobster\n"),
    "en": ("Your receptionist is ready: it needs your number",
           "Hi,\n\nYour receptionist is ready. All that's left is connecting your phone number: you buy the number "
           "yourself, in your name, from Twilio, and the page tells you step by step what to enter.\n\n{link}\n\n"
           "BigLobster\n"),
}
# The same two moments in the customer's panel: (title, text).
_NUMBER_NOTICE = {
    "es": ("Tu recepcionista está lista: falta tu número",
           "Conecta tu número de teléfono y haz la llamada de prueba en la página de tu pedido. El número lo "
           "contratas tú, a tu nombre, en Twilio; la página te dice paso a paso qué poner."),
    "en": ("Your receptionist is ready: it needs your number",
           "Connect your phone number and make the test call on your order's page. You buy the number yourself, "
           "in your name, from Twilio; the page tells you step by step what to enter."),
}
_LIVE_NOTICE = {
    "es": ("Tu recepcionista ya atiende el teléfono",
           "Atiende las llamadas del {number}. Después de cada llamada te llega por correo una nota con quién "
           "llamó y qué quería."),
    "en": ("Your receptionist is now answering the phone",
           "It answers calls to {number}. After each call you'll get an e-mail note with who called and what "
           "they wanted."),
}
_NO_LINK = {"es": "Abre de nuevo el enlace del correo de tu pedido para conectarlo.",
            "en": "Open the link in your order e-mail again to connect it."}
NUMBER_LINK_DAYS = 14


def _number_link(order_id: str) -> Optional[str]:
    """A fresh link to the order's connect page, where the number is typed; None without one."""
    from hermes_cli.bl_connect import notices  # health: allow PLC0415 -- notices imports this module

    token = ((rental._load_state(notices.NOTICES_FILENAME).get("orders") or {}).get(order_id) or {}).get("token")
    try:
        renewed = order_link.renew(token, int(time.time()) + NUMBER_LINK_DAYS * 86400) if token else None
    except RuntimeError:  # no signing secret
        renewed = None
    return f"{flow.base_url()}/conectar?{urlencode({'o': renewed})}" if renewed else None


def _mail_number(order_id: str, rec: dict) -> dict:
    """The e-mail that the receptionist waits on the customer's number, with a fresh order link."""
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    lang = "en" if rec.get("lang") == "en" else "es"
    subject, body = _NUMBER_MAIL[lang]
    return maintenance_mail.send(rec.get("email"), subject, body.format(link=_number_link(order_id) or _NO_LINK[lang]))


def _panel_notices(order_id: str, rec: dict, panel_password: str) -> None:
    """What the e-mails say, in the customer's own bl-site panel too: the number it waits on, then the
    line live. Once each (``done``); the site keeps one notice per key, so «live» replaces the other."""
    done, lang = rec.setdefault("done", {}), "en" if rec.get("lang") == "en" else "es"
    if rec["status"] == "needs_number" and not done.get("number_notice"):
        chat.post_notice(rec, KEY, "warning", *_NUMBER_NOTICE[lang], link=_number_link(order_id) or "",
                         panel_password=panel_password)
        done["number_notice"] = True
    elif rec["status"] == "live" and not done.get("live_notice"):
        title, text = _LIVE_NOTICE[lang]
        chat.post_notice(rec, KEY, "success", title, text.format(number=rec.get("number", "")),
                         panel_password=panel_password)
        done["live_notice"] = True


def _mail_live(rec: dict) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = _LIVE_MAIL["en" if rec.get("lang") == "en" else "es"]
    return maintenance_mail.send(rec.get("email"), subject, body.format(number=rec.get("number", "")))


def _alerts(order_id: str, rec: dict, now: int) -> list[str]:
    out, alerted = [], rec.setdefault("alerted", {})
    who = (f"Phone receptionist for {rec.get('company_name') or order_id} "
           f"({rec.get('profile') or 'no profile yet'}, order {order_id})")

    def once(flag: str, condition: bool, text: str) -> None:
        if condition and not alerted.get(flag):
            out.append(text)
            alerted[flag] = now
        elif not condition:
            alerted.pop(flag, None)

    once("errors", rec.get("errors", 0) >= ERRORS_TO_ALERT,
         f"⚠️ {who}: {rec.get('errors')} errors in a row. Last: {rec.get('last_error')}")
    once("blocked", rec.get("status") == "blocked",
         f"⚠️ {who}: step {rec.get('blocked_status')} failed {MAX_ATTEMPTS} times; left alone. Once fixed: "
         f"scripts/bl_voice_retry.py {order_id} in the pod. Not ready within 48 h of the order: refund the "
         "receptionist's part on the MoR (the customer was told so).")
    once("stuck", rec.get("status") != "live" and now - rec.get("requested_at", now) > STUCK_DAYS * 86400,
         f"⚠️ {who}: not live {STUCK_DAYS} days after the order ({rec.get('status')}). "
         f"Write to {rec.get('email') or 'the customer'}.")
    return out


# ── the sweep ───────────────────────────────────────────────────────────────

_sweep_lock = asyncio.Lock()


async def sweep(now: Optional[float] = None, only: Optional[str] = None) -> list[str]:
    """Move every unfinished receptionist one step (or ``only`` one order's); the CEO's alerts."""
    async with _sweep_lock:
        return await _sweep(int(now if now is not None else time.time()), only)


async def _sweep(now: int, only: Optional[str]) -> list[str]:
    async with rental._state_lock:
        state = rental._load_state(VOICE_FILENAME)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        chats = rental._load_state(chat.CHAT_FILENAME).get("chats") or {}
        todo = []
        for order_id, rec in (state.get("voices") or {}).items():
            if rec.get("status") in _DONE or (only and order_id != only):
                continue
            task_id = rec.get("task_id")
            outcome = copy.deepcopy(bl_site_ops.task_outcome(ops, task_id)) if task_id else None
            if outcome and outcome.get("status") == "done" and bl_site_ops.task_secret(ops, task_id):
                outcome["sip_password"] = bl_site_ops.task_secret(ops, task_id)  # set_voice_number's
            todo.append((order_id, copy.deepcopy(rec), chat._order_profile(order_id), outcome,
                         copy.deepcopy(chats.get(order_id))))
    results = await asyncio.gather(*(_advance(*args, now) for args in todo), return_exceptions=True)
    alerts = []
    async with rental._state_lock:  # merged into a fresh read
        state = rental._load_state(VOICE_FILENAME)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        voices = state.setdefault("voices", {})
        for (order_id, before, _site, _outcome, _chat), result in zip(todo, results):
            if isinstance(result, BaseException):
                _log.error("receptionist set-up failed for order %s", order_id, exc_info=result)
                rec, queue = copy.deepcopy(before), []
                _failed(rec, f"the sweep failed on this receptionist: {type(result).__name__}: {str(result)[:200]}")
            else:
                rec, queue = result["record"], result["queue"]
                alerts += result["alerts"]
            current = voices.get(order_id) or {}
            if current.get("status") != before.get("status") or current.get("number") != before.get("number"):
                continue  # the page moved it meanwhile (a number, a test): its own sweep takes it
            if before.get("task_id") and rec.get("task_id") != before["task_id"]:
                bl_site_ops.drop_task_secret(ops, before["task_id"])  # settled: on the record now, if anywhere
            if current.get("test_requested") and rec.get("status") == "testing" and not queue:
                rec["test_requested"] = True  # pressed during this round: kept for the next
            for task_type, params in queue:
                rec["task_id"] = bl_site_ops.queue_task(ops, task_type, params, now)
            alerts += _alerts(order_id, rec, now)
            voices[order_id] = rec
        if todo:
            rental._save_state(bl_site_ops.OPS_FILENAME, ops)
            rental._save_state(VOICE_FILENAME, state)
    return alerts


async def catch_up(order_id: str) -> None:
    """The page's read: settle at once a runner task that finished since the last sweep, so a customer
    who reopens the page does not wait for the 10-minute sweep. Nothing to settle, nothing runs."""
    async with rental._state_lock:
        rec = (rental._load_state(VOICE_FILENAME).get("voices") or {}).get(order_id)
        if not rec or rec.get("status") in _DONE:
            return
        if not rec.get("task_id"):  # waiting on the order's profile or on the chat: may move on now
            outcome = {"status": "done"} if rec.get("status") in ("waiting_order", "waiting_chat") else None
        else:
            outcome = bl_site_ops.task_outcome(rental._load_state(bl_site_ops.OPS_FILENAME), str(rec["task_id"]))
    if outcome and outcome.get("status") in ("done", "failed"):
        await sweep(only=order_id)


async def retry(order_id: str) -> bool:
    """A ``blocked`` receptionist back to the step it failed on, its count from zero
    (``scripts/bl_voice_retry.py``)."""
    async with rental._state_lock:
        state = rental._load_state(VOICE_FILENAME)
        rec = (state.get("voices") or {}).get(order_id)
        if not rec or rec.get("status") != "blocked":
            return False
        rec.update(status=rec.pop("blocked_status", None) or "creating_flow", attempts=0, errors=0, last_error=None)
        rec.get("alerted", {}).pop("blocked", None)
        rental._save_state(VOICE_FILENAME, state)
    await sweep(only=order_id)
    return True
