"""A new panel password for a Site Launch website, from the welcome e-mail (fork-owned).

The panel has one shared password: the customer signs in with it and so do their agents
(``BL_SITE_PANEL_PASSWORD`` in the profile). The customer chose it on the first step and no e-mail
carries it, so a forgotten one used to need a reply to the welcome e-mail and a human. Brais chose
(2026-12-21) a signed link in that e-mail that sets a new one on the site and in the profile at
once; the panel itself still has no field for it, which would lock the agents out.

Two links, two steps:

1. ``/conectar/contrasena?o=…`` (``order_link.mint_password``, a year, in the welcome e-mail). It
   shows one button, and the button only e-mails the second link to the order's own address
   (``domain._contact``: the questionnaire's ``notify_email``), never to one in the request and
   never onto the page; at most once every ``SEND_EVERY`` per order. An old welcome e-mail that
   reaches someone else therefore opens nothing but a mail to the customer.
2. ``/conectar/contrasena?r=…`` (``order_link.mint_password_set``, an hour). The customer types
   the new password twice. Hermes signs in with the current one, saves the new one on the site
   (``POST /api/auth/password``, bl-site-package 1.49.0) and then in the profile; if the profile
   write fails, the old one is put back on the site, so the two never disagree. The link works
   once: a password set after it was minted (``iat``) retires it.

Nothing here logs or notifies a password: the CEO hears the order, the profile and the problem.
State: ``bl_site_password.json`` under HERMES_HOME (when the last link was sent and the last
password set, per order), through the rental webhook's lock.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from html import escape
from typing import Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, order_link, pages
from hermes_cli.bl_connect.domain import _html
from hermes_cli.bl_connect.flow import base_url

_log = logging.getLogger(__name__)

PASSWORD_FILENAME = "bl_site_password.json"
LINK_DAYS = 365
SET_SECONDS = 3600
SEND_EVERY = 600  # one e-mailed link every 10 minutes per order
PASSWORD_MIN, PASSWORD_MAX = 10, 200  # as the first step of a Site Launch (routes.PASSWORD_MIN)
_MAX_FORM_BYTES = 4096

router = APIRouter()
_change_lock = asyncio.Lock()  # one change at a time: a double submit of one link changes once


# ── the links ───────────────────────────────────────────────────────────────

def link_for(order_id: str, lang: str = "es") -> Optional[str]:
    """The welcome e-mail's link for one order; None without the secret."""
    try:
        token = order_link.mint_password(order_id, lang, int(time.time()) + LINK_DAYS * 86400)
    except RuntimeError:
        return None
    return f"{base_url()}/conectar/contrasena?{urlencode({'o': token})}"


def _set_link(order_id: str, lang: str, now: float) -> str:
    token = order_link.mint_password_set(order_id, lang, now, int(now) + SET_SECONDS)
    return f"{base_url()}/conectar/contrasena?{urlencode({'r': token})}"


# ── the order behind the link ───────────────────────────────────────────────

def _order_site(order_id: str) -> Optional[dict]:
    """``{"profile", "site_url", "platform", "panel_password"}`` of a provisioned Site Launch
    order, else None: only those have a password this page may change. Caller holds the lock."""
    site = chat._order_profile(order_id)
    record = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    if site is None or site["platform"] != "bl-site" or not (record.get("result") or {}).get("site_launch"):
        return None
    return site


def _entry(order_id: str) -> dict:
    """This order's ``{"sent_at", "changed_at"}``. Caller holds the lock."""
    return dict((rental._load_state(PASSWORD_FILENAME).get("orders") or {}).get(order_id) or {})


def _store(order_id: str, **fields: float) -> None:
    """Merge ``fields`` into this order's entry. Caller holds the lock."""
    state = rental._load_state(PASSWORD_FILENAME)
    state.setdefault("orders", {}).setdefault(order_id, {}).update(fields)
    rental._save_state(PASSWORD_FILENAME, state)


def _used(link: dict) -> bool:
    """A password was set since this set-link was minted. Caller holds the lock."""
    changed = _entry(link["order_id"]).get("changed_at")
    return isinstance(changed, (int, float)) and changed >= link["iat"]


# ── the change, on the site and in the profile ──────────────────────────────

def change_password(site: dict, new: str) -> Optional[str]:
    """Set ``new`` on the site, then in the profile (blocking). None, or a short problem:
    ``old_site``, ``password_from_env``, or what answered what. Never carries a password."""
    rec = {"profile": site["profile"], "site_url": site["site_url"]}
    url = chat._site_url(rec)
    old = domain._profile_env(site["profile"]).get("BL_SITE_PANEL_PASSWORD") or site["panel_password"]
    token, problem = chat._panel_token(rec, url, site["panel_password"])
    if token is None:
        return problem
    auth = {"Authorization": f"Bearer {token}"}
    status, _answer = domain._json_call("POST", f"{url}/api/auth/password", {"password": new}, auth)
    if status == 404:
        return "old_site"  # before bl-site-package 1.49.0
    if status == 409:
        return "password_from_env"
    if status != 200:
        return f"saving the password at {url} answered {status}"
    try:
        domain.write_profile_env(site["profile"], "BL_SITE_PANEL_PASSWORD", new)
    except (OSError, ValueError) as error:  # the agents would be locked out: put the old one back on the site
        back, _a = domain._json_call("POST", f"{url}/api/auth/password", {"password": old}, auth)
        return (f"the profile write failed ({type(error).__name__}); the old password was "
                + ("put back on the site" if back == 200 else f"NOT put back on the site ({back})"))
    return None


def _keep_in_order(order_id: str, new: str) -> None:
    """The order record's copy, which the other pages fall back to: kept equal. Caller holds the lock."""
    orders = rental._load_state(rental.ORDERS_FILENAME)
    result = (orders.get(order_id) or {}).get("result")
    if isinstance(result, dict) and result.get("panel_password"):
        result["panel_password"] = new
        rental._save_state(rental.ORDERS_FILENAME, orders)


# ── the pages ───────────────────────────────────────────────────────────────

_T = {
    "es": {
        "title": "Una contraseña nueva para tu panel",
        "intro": "Te enviamos un enlace al email de tu pedido. Con él eliges una contraseña nueva, que sirve "
                 "desde ese momento en tu panel y para tus agentes.",
        "send": "Enviarme el enlace",
        "sent_title": "Mira tu email",
        "sent": "Te hemos enviado el enlace al email de tu pedido. Sirve una hora y una sola vez. Si no te "
                "llega en unos minutos, mira en la carpeta de spam.",
        "label": "Contraseña nueva", "label2": "Repite la contraseña",
        "help": "Al menos 10 caracteres.",
        "save": "Guardar la contraseña",
        "done_title": "Contraseña cambiada",
        "done": "Tu contraseña nueva ya sirve en tu panel y para tus agentes.",
        "panel": "Ir a tu panel",
        "used_title": "Este enlace ya no sirve",
        "used": "Ya se usó o ha caducado. Pide otro con el enlace del email de bienvenida.",
        "unavailable_title": "Este enlace no sirve aquí",
        "unavailable_text": "No encontramos una web con panel para este enlace. Responde al email de bienvenida "
                            "y te ayudamos.",
        "password_short": "La contraseña necesita al menos 10 caracteres.",
        "password_long": "La contraseña es demasiado larga (200 caracteres como máximo).",
        "password_mismatch": "Las dos contraseñas no coinciden. Escríbela otra vez en los dos campos.",
        "old_site": "Tu web necesita una actualización para cambiar la contraseña. Ya nos ha llegado el aviso: "
                    "te escribimos cuando esté.",
        "failed": "No hemos podido cambiar la contraseña. Tu contraseña de antes sigue sirviendo. Ya nos ha "
                  "llegado el aviso; vuelve a probar en unos minutos.",
    },
    "en": {
        "title": "A new password for your panel",
        "intro": "We'll send a link to your order's e-mail address. With it you choose a new password, which "
                 "works from then on in your panel and for your agents.",
        "send": "Send me the link",
        "sent_title": "Check your e-mail",
        "sent": "We've sent the link to your order's e-mail address. It works for one hour, once. If it "
                "doesn't arrive within a few minutes, look in your spam folder.",
        "label": "New password", "label2": "Repeat the password",
        "help": "At least 10 characters.",
        "save": "Save the password",
        "done_title": "Password changed",
        "done": "Your new password now works in your panel and for your agents.",
        "panel": "Go to your panel",
        "used_title": "This link no longer works",
        "used": "It was already used or has expired. Ask for another with the link in your welcome e-mail.",
        "unavailable_title": "This link doesn't work here",
        "unavailable_text": "We can't find a website with a panel for this link. Reply to your welcome e-mail "
                            "and we'll help you.",
        "password_short": "The password needs at least 10 characters.",
        "password_long": "The password is too long (200 characters at most).",
        "password_mismatch": "The two passwords don't match. Type it again in both fields.",
        "old_site": "Your website needs an update before the password can be changed. We've been notified and "
                    "will write to you when it's done.",
        "failed": "We couldn't change the password. Your previous password still works. We've been notified; "
                  "please try again in a few minutes.",
    },
}
_MAIL = {
    "es": ("Tu enlace para crear una contraseña nueva",
           "Hola:\n\nHas pedido una contraseña nueva para el panel de tu web. Este enlace sirve una hora y "
           "una sola vez:\n\n{link}\n\nSi no lo has pedido tú, no hagas nada: tu contraseña no cambia.\n\n"
           "Un saludo,\nBigLobster\n"),
    "en": ("Your link to create a new password",
           "Hi,\n\nYou asked for a new password for your website's panel. This link works for one hour, "
           "once:\n\n{link}\n\nIf you didn't ask for it, do nothing: your password doesn't change.\n\n"
           "Best regards,\nBigLobster\n"),
}


def _request_page(token: str, lang: str) -> str:
    t = _T[lang]
    body = (f'<div class="card"><p>{escape(t["intro"])}</p>'
            f'<form method="post" action="/conectar/contrasena"><input type="hidden" name="o" value="{escape(token)}">'
            f'<button class="button" type="submit">{escape(t["send"])}</button></form></div>')
    return pages._page(t["title"], body, lang=lang)


def _set_page(token: str, lang: str, problem: Optional[str] = None) -> str:
    t = _T[lang]
    notice = f'<p class="notice" role="alert">{escape(t[problem])}</p>' if problem else ""
    field = ('<label for="{name}">{label}</label><input id="{name}" name="{name}" type="password" '
             f'autocomplete="new-password" minlength="{PASSWORD_MIN}" maxlength="{PASSWORD_MAX}" required>')
    body = (f'{notice}<div class="card"><form method="post" action="/conectar/contrasena">'
            f'<input type="hidden" name="r" value="{escape(token)}">'
            + field.format(name="password", label=escape(t["label"]))
            + f'<p class="muted">{escape(t["help"])}</p>'
            + field.format(name="password2", label=escape(t["label2"]))
            + f'<button class="button" type="submit">{escape(t["save"])}</button></form></div>')
    return pages._page(t["title"], body, lang=lang)


def _done_page(lang: str, panel: str) -> str:
    t = _T[lang]
    body = (f'<div class="card"><p>{escape(t["done"])}</p>'
            f'<a class="button" href="{escape(panel)}" rel="noreferrer">{escape(t["panel"])}</a></div>')
    return pages._page(t["done_title"], body, lang=lang, check=True)


def _message(lang: str, key: str, status: int = 200) -> HTMLResponse:
    t = _T[lang]
    return _html(pages.error(t[f"{key}_title"], t[key if key != "unavailable" else "unavailable_text"], lang), status)


def _expired(token: Optional[str]) -> HTMLResponse:
    return _html(pages.fixed_error("expired", order_link.peek_lang(token)), 403)


def _lang(link: dict) -> str:
    return "en" if link.get("lang") == "en" else "es"


def check_password(password: str, again: str) -> Optional[str]:
    """None, or the problem's key (``password_short``, ``password_long``, ``password_mismatch``)."""
    if len(password) > PASSWORD_MAX:
        return "password_long"
    if len(password) < PASSWORD_MIN or not password.strip():
        return "password_short"
    if not secrets.compare_digest(password.encode("utf-8"), again.encode("utf-8")):
        return "password_mismatch"
    return None


@router.get("/conectar/contrasena")
async def password_page(o: Optional[str] = None, r: Optional[str] = None):
    if r is not None:
        link = order_link.verify_password_set(r)
        if link is None:
            return _message(order_link.peek_lang(r), "used", 403)
        async with rental._state_lock:
            site, used = _order_site(link["order_id"]), _used(link)
        if site is None:
            return _message(_lang(link), "unavailable", 404)
        if used:
            return _message(_lang(link), "used", 403)
        return _html(_set_page(r, _lang(link)))
    link = order_link.verify_password(o)
    if link is None or o is None:
        return _expired(o)
    async with rental._state_lock:
        site = _order_site(link["order_id"])
    if site is None:
        return _message(_lang(link), "unavailable", 404)
    return _html(_request_page(o, _lang(link)))


@router.post("/conectar/contrasena")
async def password_submit(request: Request):
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > _MAX_FORM_BYTES:  # refused before the body is read
        return _html(pages.fixed_error("expired", "es"), 413)
    raw = await request.body()
    if len(raw) > _MAX_FORM_BYTES:
        return _html(pages.fixed_error("expired", "es"), 413)
    form = {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}
    # Each token is the page's only credential (no session, so no CSRF to forge).
    if "r" in form:
        return await _submit_set(form)
    return await _submit_request(form.get("o", ""))


async def _submit_request(token: str) -> HTMLResponse:
    """Step 1: e-mail the set-link to the order's own address, at most once every SEND_EVERY."""
    link = order_link.verify_password(token)
    if link is None:
        return _expired(token)
    lang, order_id, now = _lang(link), link["order_id"], time.time()
    async with rental._state_lock:
        site = _order_site(order_id)
        if site is None:
            return _message(lang, "unavailable", 404)
        sent_at = _entry(order_id).get("sent_at")
        due = not isinstance(sent_at, (int, float)) or now - sent_at >= SEND_EVERY
        email = domain._contact(order_id, site["profile"])[1] if due else ""
        if due:
            _store(order_id, sent_at=now)
    if due:
        result = await asyncio.to_thread(_mail, email, lang, _set_link(order_id, lang, now))
        if not result.get("sent"):
            rental._notify_ceo(f"⚠️ Password: order {order_id} ({site['profile']}) asked for a new panel "
                               f"password, but the link could not be e-mailed ({result.get('error')}).")
    return _message(lang, "sent")  # the same page either way: it never says whether a mail left


def _mail(email: str, lang: str, link: str) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = _MAIL[lang]
    return maintenance_mail.send(email, subject, body.format(link=link))


async def _submit_set(form: dict) -> HTMLResponse:
    """Step 2: set the new password on the site and in the profile, once per link."""
    token = form.get("r", "")
    link = order_link.verify_password_set(token)
    if link is None:
        return _message(order_link.peek_lang(token), "used", 403)
    lang, order_id = _lang(link), link["order_id"]
    password = str(form.get("password") or "")[:PASSWORD_MAX + 1]  # one past the cap: refused, never truncated
    problem = check_password(password, str(form.get("password2") or ""))
    async with _change_lock:
        async with rental._state_lock:
            site, used = _order_site(order_id), _used(link)
        if site is None:
            return _message(lang, "unavailable", 404)
        if used:
            return _message(lang, "used", 403)
        if problem:
            return _html(_set_page(token, lang, problem), 400)
        failure = await asyncio.to_thread(change_password, site, password)  # the state lock is not held over HTTP
        if failure is None:
            async with rental._state_lock:
                _store(order_id, changed_at=time.time())
                _keep_in_order(order_id, password)
    if failure is not None:
        rental._notify_ceo(f"🔑 Password: order {order_id} ({site['profile']}) could not set a new panel "
                           f"password on {site['site_url']}: {failure}")
        return _html(_set_page(token, lang, "old_site" if failure == "old_site" else "failed"), 502)
    _log.info("Password: order %s (%s) set a new panel password", order_id, site["profile"])
    return _html(_done_page(lang, chat._site_url({"profile": site["profile"], "site_url": site["site_url"]})
                            + "/panel"))
