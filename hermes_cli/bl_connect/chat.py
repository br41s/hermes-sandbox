"""The Chat Assistant, set up from the connect page (fork-owned).

``tasks/site-launch-step8-chat-design.md`` ("Provisioning"). An order whose link names
``chat-assistant`` (in ``agents`` or in ``manual``) gets, once its profile exists:

1. ``create_chat_inbox`` for the sites runner (``ops/sites-runner.py``, Contract 3): the customer's
   Chatwoot account, its Agent Bot pointed at the lead bot with a secret of its own
   (``webhookSecret``, made here), and the site's website inbox. Chatwoot e-mails the customer the
   invite to their inbox. The report's Agent Bot token arrives in ``bl_site_ops``'s ``secrets``.
2. The lead bot's registry entry (``bl_chat_registry.upsert``, Contract 1), with the profile's
   OpenRouter key. A WordPress site also gets ``CHAT_KNOWLEDGE_TOKEN`` in its profile's ``.env`` and
   the entry's ``knowledgeUrl`` / ``knowledgeToken`` (``ops/chat-assistant-wordpress.md``). A bl-site
   site answers for itself: ``knowledge.py`` gives it the token in the same sweep.
3. The widget. bl-site: its panel API sets it (Contract 2, ``POST /api/site/texts``, from
   bl-site-package 1.39.0; an older site waits, retried every round, and the CEO hears it once).
   WordPress: the customer pastes it: the done page and one e-mail give the snippet and the WPCode
   steps, with reminders on day 3 and day 10 while the home page lacks it.
4. ``live`` once the site's home page carries the website token. A bl-site customer gets an e-mail
   and a notice in their own panel (``post_notice``, bl-site-package 1.46.0; an older site's 404 is
   left alone).

State: ``bl_chat_setup.json`` (0600, the rental webhook's lock), one record per order. The order
sweep moves every record every 10 minutes (``sweep``); the connect page starts one at once
(``request``). Failures stay with their record: three failed runner tasks leave it ``blocked``
(the CEO hears it; ``retry`` in the pod sends it again), any step's error counts toward an alert
after two in a row. Nothing here logs a key, a token or the webhook secret.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import secrets
import time
from html import escape
from typing import Any, Optional

from hermes_cli import bl_chat_registry
from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops
from hermes_cli.bl_connect import domain, flow

_log = logging.getLogger(__name__)

KEY = "chat-assistant"
CHAT_FILENAME = "bl_chat_setup.json"
BOT_WEBHOOK = "https://wa.biglobster.top/webhook?secret="
KNOWLEDGE_ENV = "CHAT_KNOWLEDGE_TOKEN"
MIN_SITE_VERSION = (1, 39, 0)  # bl-site-package: the widget as a panel setting (Contract 2)
MAX_ATTEMPTS = 3
ERRORS_TO_ALERT = 2
REMINDER_DAYS = (3, 10)
STUCK_DAYS = 14
_DONE = ("live", "blocked")


def split(order: dict) -> tuple[dict, bool]:
    """``(order without chat-assistant, whether it had it)``: the agents left are the ones the
    provisioner knows; the chat is this module's."""
    agents, manual = list(order.get("agents") or []), order.get("manual")
    wanted = KEY in agents or (isinstance(manual, list) and KEY in manual)
    if not wanted:
        return order, False
    out = {**order, "agents": [a for a in agents if a != KEY]}
    if isinstance(manual, list):
        out["manual"] = [m for m in manual if m != KEY]
    return out, True


# ── the connect page ────────────────────────────────────────────────────────

async def request(order: dict, openrouter_key: Optional[str] = None, now: Optional[float] = None) -> None:
    """Record the order's chat and start it now if its profile exists (else the sweep does once it
    does). ``openrouter_key``: the one the page just asked for, when the profile has none."""
    order_id = order["order_id"]
    async with rental._state_lock:
        state = rental._load_state(CHAT_FILENAME)
        chats = state.setdefault("chats", {})
        if order_id not in chats:
            chats[order_id] = {
                "status": "waiting_order", "requested_at": int(now if now is not None else time.time()), "lang": flow._customer_lang(order),
                "company_name": str(order.get("client_name") or "")[:120], "email": flow._report_email(order) or "",
                "webhook_secret": secrets.token_urlsafe(32), "attempts": 0, "errors": 0, "alerted": {},
                "reminded": [], "done": {}}
            if openrouter_key:
                chats[order_id]["openrouter_key"] = openrouter_key
            rental._save_state(CHAT_FILENAME, state)
    await sweep(now, only=order_id)


def facts(order_id: str) -> Optional[dict]:
    """What the done page shows about the order's chat: its platform, whether it is ready, and for
    WordPress the snippet. Caller holds the lock."""
    rec = (rental._load_state(CHAT_FILENAME).get("chats") or {}).get(order_id)
    if not rec:
        return None
    out = {"platform": rec.get("platform", ""), "status": rec.get("status", "")}
    if rec.get("platform") == "wordpress" and rec.get("website_token") and rec.get("base_url"):
        out["snippet"] = snippet(rec["base_url"], rec["website_token"])
    return out


def snippet(base: str, website_token: str) -> str:
    """Chatwoot's own website snippet (Settings → Inboxes → Configuration), with the real values."""
    return ('<script>\n  (function(d,t) {\n    var BASE_URL="' + base + '";\n'
            '    var g=d.createElement(t),s=d.getElementsByTagName(t)[0];\n'
            '    g.src=BASE_URL+"/packs/js/sdk.js"; g.defer=true; g.async=true;\n'
            '    s.parentNode.insertBefore(g,s);\n'
            "    g.onload=function(){ window.chatwootSDK.run({ websiteToken: '" + website_token
            + "', baseUrl: BASE_URL }) }\n  })(document,\"script\");\n</script>")


# ── the steps (blocking; run in a thread) ───────────────────────────────────

def _order_profile(order_id: str) -> Optional[dict]:
    """``{"profile", "site_url", "platform", "panel_password"}`` of a provisioned order. Caller holds the lock."""
    record = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    result = record.get("result") or {}
    if record.get("status") != "provisioned" or not result.get("profile"):
        return None
    platform = "bl-site" if result.get("site_launch") else str(result.get("platform") or "")
    return {"profile": str(result["profile"]), "site_url": str(result.get("site_url") or "").rstrip("/"),
            "platform": platform, "panel_password": str(result.get("panel_password") or "")}


def _site_url(rec: dict) -> str:
    """Where the site is now: the profile's ``BL_SITE_URL`` (it follows a domain move), else the order's."""
    return (domain._profile_env(rec["profile"]).get("BL_SITE_URL") or rec["site_url"]).rstrip("/")


def _failed(rec: dict, error: str) -> None:
    rec["errors"] = rec.get("errors", 0) + 1
    rec["last_error"] = error[:300]


def _ok(rec: dict) -> None:
    rec.update(errors=0, last_error=None)


def _version(text: Any) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", str(text or ""))[:3]) or (0,)


def _panel_token(rec: dict, url: str, panel_password: str) -> tuple[Optional[str], str]:
    password = domain._profile_env(rec["profile"]).get("BL_SITE_PANEL_PASSWORD") or panel_password
    if not password:
        return None, "the profile has no panel password"
    key = flow.registry_automation_key(url)
    status, login = domain._json_call("POST", f"{url}/api/auth/login", {"password": password},
                                      {"X-Automation-Key": key} if key else None)
    token = login.get("token") if isinstance(login, dict) else None
    return (str(token), "") if status == 200 and token else (None, f"panel login at {url} answered {status}")


def set_widget(rec: dict, panel_password: str = "") -> Optional[str]:
    """Contract 2 on a bl-site site: the widget's two keys and the AI-assistant flag, in one call,
    once the site is new enough to know them. None, or what went wrong (``rec["old_site"]`` set
    when it is too old)."""
    url = _site_url(rec)
    token, problem = _panel_token(rec, url, panel_password)
    if token is None:
        return problem
    auth = {"Authorization": f"Bearer {token}"}
    status, site = domain._json_call("GET", f"{url}/api/site/status", headers=auth)
    version = site.get("version") if isinstance(site, dict) else None
    if status != 200 or version is None:
        return f"site status at {url} answered {status}"
    if _version(version) < MIN_SITE_VERSION:
        rec["old_site"] = str(version)[:20]
        return f"{url} runs bl-site-package {version}; the chat widget needs 1.39.0 (retried every round)"
    rec.pop("old_site", None)
    status, saved = domain._json_call("POST", f"{url}/api/site/texts", {
        "chat_widget_base_url": rec["base_url"], "chat_widget_website_token": rec["website_token"],
        "whatsapp_bot_enabled": "1"}, auth)
    if status != 200 or not (isinstance(saved, dict) and saved.get("success")):
        return f"saving the chat widget at {url} answered {status}"
    return None


def post_notice(rec: dict, key: str, level: str, title: str, text: str, link: str = "",
                panel_password: str = "") -> Optional[str]:
    """A notice on the customer's own bl-site panel (``POST /api/site/notices``, bl-site-package
    1.46.0), on top of the e-mail. Best effort: the site keeps one notice per ``key``, so the
    receptionist's «live» replaces its «needs a number». None, or what went wrong. A site too old
    to know the route answers 404 and is left alone. Callers send each notice once per record and
    never retry: the e-mail already told the customer."""
    if rec.get("platform") != "bl-site":
        return None
    url = _site_url(rec)
    token, problem = _panel_token(rec, url, panel_password)
    if token is None:
        _log.warning("panel notice %s for %s not sent: %s", key, rec.get("profile"), problem)
        return problem
    body = {"key": key, "level": level, "title": title, "text": text, **({"link": link} if link else {})}
    status, saved = domain._json_call("POST", f"{url}/api/site/notices", body, {"Authorization": f"Bearer {token}"})
    if status == 404:
        _log.info("panel notice %s for %s skipped: %s predates panel notices", key, rec.get("profile"), url)
        return None
    if status != 200 or not (isinstance(saved, dict) and saved.get("success")):
        problem = f"panel notice at {url} answered {status}"
        _log.warning("panel notice %s for %s not sent: %s", key, rec.get("profile"), problem)
        return problem
    return None


def widget_on_home(rec: dict) -> bool:
    answer = flow.public_fetch(_site_url(rec))
    return bool(answer and answer[0] == 200 and rec["website_token"] in answer[1])


def knowledge_token(profile: str) -> str:
    """The profile's ``CHAT_KNOWLEDGE_TOKEN``, made (64 hex) when it has none."""
    current = domain._profile_env(profile).get(KNOWLEDGE_ENV, "")
    if len(current) >= 32:
        return current
    token = secrets.token_hex(32)
    domain.write_profile_env(profile, KNOWLEDGE_ENV, token)
    return token


def entry_for(rec: dict, bot_token: str) -> dict:
    """The lead bot's registry entry (Contract 1) for this order."""
    env = domain._profile_env(rec["profile"])
    key = env.get("OPENROUTER_API_KEY") or rec.get("openrouter_key") or ""
    if not key:
        raise ValueError(f"profile {rec['profile']} has no OPENROUTER_API_KEY")
    entry = {"siteUrl": _site_url(rec), "openrouterApiKey": key, "alertEmail": rec.get("email") or "",
             "companyName": rec.get("company_name") or "", "webhookSecret": rec["webhook_secret"],
             "agentBotToken": bot_token, "enabled": True}
    if rec.get("platform") == "wordpress":
        entry.update(knowledgeUrl=f"{flow.base_url()}/api/bl/knowledge?client={rec['profile']}",
                     knowledgeToken=knowledge_token(rec["profile"]))
    return entry


# ── e-mails (WordPress: the customer pastes the snippet) ────────────────────

_READY_MAIL = {
    "es": ("Tu chat está listo: pega este código en tu web",
           "Hola:\n\nTu asistente de chat ya está preparado. Para que aparezca en {site}, pega este código en "
           "tu WordPress:\n\n{snippet}\n\nLa forma más fácil, y que no se pierde al actualizar el tema:\n"
           "1. Plugins → Añadir nuevo → instala y activa «WPCode».\n"
           "2. Code Snippets → Header & Footer → en «Footer», pega el código y guarda.\n\n"
           "Si usas un plugin de caché que retrasa el JavaScript (WP Rocket, LiteSpeed), excluye «sdk.js».\n"
           "Comprueba en una ventana privada que aparece la burbuja abajo a la derecha.\n\n"
           "También te llega un correo de Chatwoot para entrar en tu bandeja de conversaciones.\n\n{rules}BigLobster\n"),
    "en": ("Your chat is ready: paste this code into your website",
           "Hi,\n\nYour chat assistant is ready. To show it on {site}, paste this code into your WordPress:\n\n"
           "{snippet}\n\nThe easiest way, which survives theme updates:\n"
           "1. Plugins → Add New → install and activate “WPCode”.\n"
           "2. Code Snippets → Header & Footer → paste the code under “Footer” and save.\n\n"
           "If a cache plugin delays JavaScript (WP Rocket, LiteSpeed), exclude “sdk.js”.\n"
           "Check in a private window that the bubble shows bottom right.\n\n"
           "You'll also get an e-mail from Chatwoot to open your conversations inbox.\n\n{rules}BigLobster\n"),
}
_REMINDER_MAIL = {
    "es": ("Falta pegar el código del chat en tu web",
           "Hola:\n\nTodavía no vemos el chat en {site}. Pega este código en tu WordPress (WPCode → Code "
           "Snippets → Header & Footer → Footer):\n\n{snippet}\n\nSi algo no te funciona, responde a este correo "
           "y lo hacemos contigo.\n\nBigLobster\n"),
    "en": ("The chat code is still missing from your website",
           "Hi,\n\nWe can't see the chat on {site} yet. Paste this code into your WordPress (WPCode → Code "
           "Snippets → Header & Footer → Footer):\n\n{snippet}\n\nIf anything does not work for you, reply to "
           "this e-mail and we'll do it with you.\n\nBigLobster\n"),
}
_LIVE_MAIL = {  # bl-site: the chat set itself up on the customer's site
    "es": ("Tu chat ya está en tu web",
           "Hola:\n\nTu asistente de chat ya aparece en {site}, sin que hayas tenido que hacer nada. También te "
           "llega un correo de Chatwoot para entrar en tu bandeja de conversaciones.\n\n{rules}BigLobster\n"),
    "en": ("Your chat is now on your website",
           "Hi,\n\nYour chat assistant now shows on {site}, with nothing for you to do. You'll also get an e-mail "
           "from Chatwoot to open your conversations inbox.\n\n{rules}BigLobster\n"),
}
_LIVE_NOTICE = {  # the same news in the customer's panel: (title, text)
    "es": ("Tu chat ya está en tu web",
           "Tu asistente de chat ya responde a tus visitantes en todas las páginas. Las conversaciones te llegan "
           "a tu bandeja de Chatwoot: busca su correo de invitación."),
    "en": ("Your chat is now on your website",
           "Your chat assistant now answers your visitors on every page. Conversations reach your Chatwoot "
           "inbox: look for its invitation e-mail."),
}
# The one paragraph the ready e-mail adds before «BigLobster»: the assistant's rules, written by the
# customer. Left out entirely when there is no link (``rules.link_for`` returns None without the secret).
_RULES_LINE = {
    "es": ("Para que tu asistente sepa lo que tu web no dice (qué vendes, si toma pedidos, cuándo pasa a una "
           "persona), escríbele sus reglas aquí: {rules}"),
    "en": ("To tell your assistant what your website doesn't say (what you sell, whether it takes orders, when "
           "to hand over to a person), write its rules here: {rules}"),
}


# And where to connect their WhatsApp number (``whatsapp.py``), when the order's link can be renewed.
_WHATSAPP_LINE = {
    "es": "Tu asistente también puede contestar tu WhatsApp. Conéctalo cuando quieras aquí: {link}",
    "en": "Your assistant can answer your WhatsApp too. Connect it any time here: {link}",
}


def _rules_paragraph(rec: dict, order_id: str) -> str:
    from hermes_cli.bl_connect import rules, voice, whatsapp  # health: allow PLC0415 -- all three import chat

    lang = "en" if rec.get("lang") == "en" else "es"
    link = rules.link_for(order_id, rec.get("lang") or "es")
    page = voice._number_link(order_id) if whatsapp.enabled(order_id) else None
    return ((_RULES_LINE[lang].format(rules=link) + "\n\n" if link else "")
            + (_WHATSAPP_LINE[lang].format(link=page) + "\n\n" if page else ""))


def _mail_live(rec: dict, order_id: str) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = _LIVE_MAIL["en" if rec.get("lang") == "en" else "es"]
    return maintenance_mail.send(rec.get("email"), subject,
                                 body.format(site=_site_url(rec), rules=_rules_paragraph(rec, order_id)))


def _mail(rec: dict, which: dict, **fields: str) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = which["en" if rec.get("lang") == "en" else "es"]
    return maintenance_mail.send(rec.get("email"), subject, body.format(
        site=_site_url(rec), snippet=snippet(rec["base_url"], rec["website_token"]), **fields))


# ── the sweep ───────────────────────────────────────────────────────────────

_sweep_lock = asyncio.Lock()


def _start(rec: dict, site: Optional[dict]) -> None:
    """``waiting_order`` → ``requested`` once the order's profile exists."""
    if rec["status"] == "waiting_order" and site:
        rec.update(status="requested", profile=site["profile"], site_url=site["site_url"], platform=site["platform"])


def _queue(rec: dict, order_id: str, queue: list) -> None:
    """``requested`` → ``creating``: the runner's task."""
    if not rec.get("email"):
        rec["email"] = domain._profile_env(rec["profile"]).get("MAINT_REPORT_EMAIL", "")
    if not rec["email"]:
        _failed(rec, "no e-mail address to invite to Chatwoot")
        return
    queue.append(("create_chat_inbox", {
        "order_id": order_id, "company_name": rec["company_name"] or rec["profile"], "customer_email": rec["email"],
        "site_url": _site_url(rec), "bot_webhook_url": BOT_WEBHOOK + rec["webhook_secret"]}))
    rec.update(status="creating", attempts=rec.get("attempts", 0) + 1)


def _created(rec: dict, outcome: Optional[dict], now: int) -> None:
    """``creating`` → ``created`` on the runner's report; a failure back to ``requested``, or
    ``blocked`` after ``MAX_ATTEMPTS``."""
    outcome = outcome or {}
    state = outcome.get("status")
    if state == "done":
        rec.update(status="created", created_at=now,
                   **{k: outcome[k] for k in ("account_id", "inbox_id", "website_token", "base_url")})
        _ok(rec)
    elif state not in ("queued", "running"):
        _failed(rec, f"create_chat_inbox: {outcome.get('error') or 'the task was lost'}")
        rec["status"] = "blocked" if rec.get("attempts", 0) >= MAX_ATTEMPTS else "requested"


async def _registry(order_id: str, rec: dict, bot_token: Optional[str]) -> bool:
    """The bot's entry, once. False when the token is gone (asked of the runner again)."""
    if rec["done"].get("registry"):
        return True
    if not bot_token:  # the report's secret was lost: the runner finds everything and reports it again
        rec["status"] = "requested"
        return False
    entry = await asyncio.to_thread(entry_for, rec, bot_token)
    await bl_chat_registry.upsert(rec["profile"], rec["account_id"], entry)
    rec["done"]["registry"] = True
    rec.pop("openrouter_key", None)  # it is in the registry now
    _ok(rec)
    return True


def _install(rec: dict, remind: bool, panel_password: str, now: int, order_id: str) -> None:
    """``created`` → ``live``: the widget (bl-site: set; WordPress: e-mailed), then the home page."""
    done = rec["done"]
    if rec["platform"] == "bl-site" and not done.get("widget"):
        problem = set_widget(rec, panel_password)
        if problem:
            _failed(rec, problem)
            return
        done["widget"] = True
        _ok(rec)
    if widget_on_home(rec):  # first: a site that already shows it is never told to paste it
        rec.update(status="live", live_at=now)
        if rec["platform"] == "bl-site" and not done.get("live_emailed"):  # it set itself up: say so
            sent = _mail_live(rec, order_id)
            done["live_emailed"] = True
            if not sent.get("sent"):
                _failed(rec, f"live e-mail: {sent.get('error')}")
        if rec["platform"] == "bl-site" and not done.get("live_notice"):  # and in their own panel
            post_notice(rec, KEY, "success", *_LIVE_NOTICE["en" if rec.get("lang") == "en" else "es"],
                        panel_password=panel_password)
            done["live_notice"] = True
        return
    if rec["platform"] == "wordpress" and not done.get("emailed"):
        sent = _mail(rec, _READY_MAIL, rules=_rules_paragraph(rec, order_id))
        done["emailed"] = True  # once: a failure is the CEO's to hear, never a mail an hour
        if not sent.get("sent"):
            _failed(rec, f"ready e-mail: {sent.get('error')}")
    elif remind and rec["platform"] == "wordpress":
        sent = _mail(rec, _REMINDER_MAIL)
        if not sent.get("sent"):
            _failed(rec, f"reminder e-mail: {sent.get('error')}")


async def _advance(order_id: str, rec: dict, site: Optional[dict], outcome: Optional[dict],
                   bot_token: Optional[str], now: int) -> dict:
    """One round for one order: ``{"record", "queue"}``."""
    rec, queue = copy.deepcopy(rec), []
    remind = bool(rec.pop("remind", False))
    _start(rec, site)
    if rec["status"] == "creating":
        _created(rec, outcome, now)
    if rec["status"] == "created" and await _registry(order_id, rec, bot_token):
        await asyncio.to_thread(_install, rec, remind, (site or {}).get("panel_password", ""), now,
                                order_id=order_id)
    if rec["status"] == "requested":
        await asyncio.to_thread(_queue, rec, order_id, queue)
    return {"record": rec, "queue": queue}


def _alerts(order_id: str, rec: dict, now: int) -> list[str]:
    out, alerted = [], rec.setdefault("alerted", {})
    who = f"Chat Assistant for {rec.get('company_name') or order_id} ({rec.get('profile') or 'no profile yet'}, order {order_id})"

    def once(flag: str, condition: bool, text: str) -> None:
        if condition and not alerted.get(flag):
            out.append(text)
            alerted[flag] = now
        elif not condition:
            alerted.pop(flag, None)

    once("errors", rec.get("errors", 0) >= ERRORS_TO_ALERT,
         f"⚠️ {who}: {rec.get('errors')} errors in a row. Last: {rec.get('last_error')}")
    once("blocked", rec.get("status") == "blocked",
         f"⚠️ {who}: the runner failed {rec.get('attempts')} times; left alone. Once fixed: "
         f"scripts/bl_chat_retry.py {order_id} in the pod. Not live within 48 h of the order: refund the chat's "
         "part on the MoR (the customer was told so).")
    once("old_site", bool(rec.get("old_site")),
         f"⚠️ {who}: the site runs bl-site-package {rec.get('old_site')}; the chat widget needs 1.39.0. "
         "Update the site; the sweep sets the widget on its next round.")
    once("stuck", rec.get("status") != "live" and now - rec.get("requested_at", now) > STUCK_DAYS * 86400,
         f"⚠️ {who}: not live {STUCK_DAYS} days after the order ({rec.get('status')}). "
         f"Write to {rec.get('email') or 'the customer'}.")
    return out


def _reserve_reminder(rec: dict, now: int) -> None:
    """Mark a due reminder sent before it is sent: a round that dies after SMTP never repeats it."""
    if rec.get("status") != "created" or rec.get("platform") != "wordpress" or not rec["done"].get("emailed"):
        return
    age = now - rec.get("created_at", now)
    due = [d for d in REMINDER_DAYS if age >= d * 86400 and d not in rec.get("reminded", [])]
    if due:
        rec["reminded"] = sorted(set(rec.get("reminded", [])) | set(due))
        rec["remind"] = True


async def sweep(now: Optional[float] = None, only: Optional[str] = None) -> list[str]:
    """Move every unfinished chat one step (or ``only`` one order's); the CEO's alerts."""
    async with _sweep_lock:
        return await _sweep(int(now if now is not None else time.time()), only)


async def _sweep(now: int, only: Optional[str]) -> list[str]:
    async with rental._state_lock:
        state = rental._load_state(CHAT_FILENAME)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        todo = []
        for order_id, rec in (state.get("chats") or {}).items():
            if rec.get("status") in _DONE or (only and order_id != only):
                continue
            _reserve_reminder(rec, now)
            task_id = rec.get("task_id")
            todo.append((order_id, copy.deepcopy(rec), _order_profile(order_id),
                         bl_site_ops.task_outcome(ops, task_id) if task_id else None,
                         bl_site_ops.task_secret(ops, task_id) if task_id else None))
        if todo:
            rental._save_state(CHAT_FILENAME, state)
    results = await asyncio.gather(*(_advance(*args, now) for args in todo), return_exceptions=True)
    alerts = []
    async with rental._state_lock:  # merged into a fresh read
        state = rental._load_state(CHAT_FILENAME)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        chats = state.setdefault("chats", {})
        for (order_id, before, _site, _outcome, _secret), result in zip(todo, results):
            if isinstance(result, BaseException):
                _log.error("chat set-up failed for order %s", order_id, exc_info=result)
                rec, queue = copy.deepcopy(before), []
                rec.pop("remind", None)  # it may have gone out before the failure: the day stays marked
                _failed(rec, f"the sweep failed on this chat: {type(result).__name__}: {str(result)[:200]}")
            else:
                rec, queue = result["record"], result["queue"]
            if rec["done"].get("registry") and before.get("task_id"):
                bl_site_ops.drop_task_secret(ops, before["task_id"])  # stored in the registry now
            for task_type, params in queue:
                rec["task_id"] = bl_site_ops.queue_task(ops, task_type, params, now)
            alerts += _alerts(order_id, rec, now)
            chats[order_id] = rec
        if todo:
            rental._save_state(bl_site_ops.OPS_FILENAME, ops)
            rental._save_state(CHAT_FILENAME, state)
    return alerts


async def retry(order_id: str) -> bool:
    """A ``blocked`` chat back to ``requested``, its count from zero (``scripts/bl_chat_retry.py``)."""
    async with rental._state_lock:
        state = rental._load_state(CHAT_FILENAME)
        rec = (state.get("chats") or {}).get(order_id)
        if not rec or rec.get("status") != "blocked":
            return False
        rec.update(status="requested", attempts=0, errors=0, last_error=None)
        rec.get("alerted", {}).pop("blocked", None)
        rental._save_state(CHAT_FILENAME, state)
    await sweep(only=order_id)
    return True


def page_html(info: Optional[dict], lang: str, platform: str = "", pending: bool = False) -> str:
    """The done page's chat paragraph; ``platform`` is the page's, until the record has its own.
    ``pending``: the order itself is not provisioned yet, so the chat waits for it too."""
    if not info:
        return ""
    t = _PAGE["en" if lang == "en" else "es"]
    if info.get("status") == "live":
        return f'<p class="notice">{t["live"]}</p>'
    if pending:
        return f'<p class="notice">{t["pending"]}</p>'
    if (info.get("platform") or platform) == "bl-site":
        return f'<p class="notice">{t["bl_site"]}</p>'
    if info.get("snippet"):
        return (f'<p>{t["wp_ready"]}</p><pre style="white-space:pre-wrap;user-select:all;font-size:.85em">'
                f'{escape(info["snippet"])}</pre><p class="muted">{t["wp_steps"]}</p>')
    return f'<p class="notice">{t["preparing"]}</p>'


_PAGE = {
    "es": {
        "live": "Tu chat ya aparece en tu web.",
        "pending": ("Tu chat se configura solo cuando tu web esté lista. No tienes que hacer nada: te avisamos "
                    "por correo."),
        "bl_site": ("Tu chat aparece en tu web en unos minutos, sin que hagas nada. Te llega un correo de "
                    "Chatwoot para entrar en tu bandeja de conversaciones."),
        "preparing": ("Estamos preparando tu chat. En unos minutos te enviamos por correo el código para tu web "
                      "(también aparece aquí si vuelves a abrir este enlace)."),
        "wp_ready": "Tu chat está listo. Pega este código en tu WordPress para que aparezca:",
        "wp_steps": ("Lo más fácil: Plugins → Añadir nuevo → «WPCode», actívalo, y en Code Snippets → Header &amp; "
                     "Footer pega el código en «Footer» y guarda. Te lo enviamos también por correo."),
    },
    "en": {
        "live": "Your chat is now on your website.",
        "pending": ("Your chat sets itself up once your website is ready. There's nothing for you to do: we'll "
                    "let you know by e-mail."),
        "bl_site": ("Your chat appears on your website within minutes; there's nothing for you to do. You'll get an "
                    "e-mail from Chatwoot to open your conversations inbox."),
        "preparing": ("We're preparing your chat. Within minutes we'll e-mail you the code for your website (it "
                      "also shows here if you open this link again)."),
        "wp_ready": "Your chat is ready. Paste this code into your WordPress to show it:",
        "wp_steps": ("The easiest way: Plugins → Add New → “WPCode”, activate it, then in Code Snippets → Header &amp; "
                     "Footer paste the code under “Footer” and save. We've e-mailed it to you too."),
    },
}
