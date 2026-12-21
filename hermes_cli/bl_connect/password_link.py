"""The panel password of a Site Launch website, shown once from the welcome e-mail (fork-owned).

The done page of ``/conectar`` shows the new website's panel password. The welcome e-mail used to
carry it too, in clear, next to a login link to a brand-new ``s-xxxxxx.sites.biglobster.top``
address: the shape of a phishing mail, and Gmail filed every one in spam (2026-12-21). The
e-mail now carries this page's link instead, ``/conectar/contrasena?o=…``
(``order_link.mint_password``: the order id, the language, an expiry of ``LINK_DAYS`` and a
random nonce).

Opening the link shows a button, not the password: mail scanners and link previews fetch every
link in a message, and a GET that spent the link would leave the customer with a dead one. The
POST shows the password and spends the nonce; a spent or expired link says so and asks the
customer to reply to the e-mail. The panel has one password, which Hermes also signs in with, so
this page never changes it: it only shows the one the order was provisioned with.

State: ``bl_site_password_links.json`` under HERMES_HOME (spent nonces only, never a password),
0600, through the rental webhook's lock.
"""

from __future__ import annotations

import secrets
import time
from html import escape
from typing import Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import order_link, pages
from hermes_cli.bl_connect.flow import base_url

LINKS_FILENAME = "bl_site_password_links.json"
LINK_DAYS = 7
PATH = "/conectar/contrasena"
_MAX_FORM_BYTES = 4096
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                                        "frame-ancestors 'none'; base-uri 'none'")}

_T = {
    "es": {
        "title": "La contraseña de tu panel",
        "intro": "Pulsa el botón para ver la contraseña de tu panel. Solo se muestra una vez: guárdala "
                 "en un lugar seguro.",
        "button": "Ver mi contraseña",
        "shown": "Guárdala ahora: este enlace ya no vuelve a mostrarla.",
        "panel": "Panel", "password": "Contraseña",
        "spent": "Este enlace ya se usó o ha caducado. Si no guardaste la contraseña, responde al correo "
                 "de bienvenida y te ayudamos.",
        "unavailable": "No encontramos una web con este enlace. Responde al correo de bienvenida y te ayudamos.",
    },
    "en": {
        "title": "Your panel password",
        "intro": "Press the button to see your panel password. It is shown only once: keep it somewhere safe.",
        "button": "Show my password",
        "shown": "Keep it now: this link will not show it again.",
        "panel": "Panel", "password": "Password",
        "spent": "This link has already been used or has expired. If you did not keep the password, reply "
                 "to the welcome e-mail and we'll help you.",
        "unavailable": "We couldn't find a website for this link. Reply to the welcome e-mail and we'll help you.",
    },
}

router = APIRouter()


def link_for(order_id: str, lang: str = "es") -> Optional[str]:
    """A fresh one-time link to the order's panel password; None without the secret."""
    try:
        token = order_link.mint_password(order_id, lang, int(time.time()) + LINK_DAYS * 86400,
                                         secrets.token_urlsafe(12))
    except RuntimeError:
        return None
    return f"{base_url()}{PATH}?{urlencode({'o': token})}"


def _order_panel(order_id: str) -> Optional[dict]:
    """``{"panel_url", "panel_password"}`` of a provisioned Site Launch order. Caller holds the lock."""
    record = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    result = record.get("result") or {}
    if record.get("status") != "provisioned" or not result.get("site_launch") or not result.get("panel_password"):
        return None
    return {"panel_url": str(result.get("panel_url") or ""), "panel_password": str(result["panel_password"])}


def _spent(state: dict, nonce: str) -> bool:
    return nonce in (state.get("spent") or {})


def _spend(state: dict, nonce: str, now: int) -> None:
    """Record ``nonce``; forget those older than any link could be (a link lives LINK_DAYS)."""
    horizon = now - (LINK_DAYS + 1) * 86400
    spent = {n: at for n, at in (state.get("spent") or {}).items() if isinstance(at, int) and at >= horizon}
    spent[nonce] = now
    state["spent"] = spent


def _html(lang: str, body: str, status: int = 200) -> HTMLResponse:
    page = pages._page(_T[lang]["title"], f'<div class="card">{body}</div>', lang=lang)
    return HTMLResponse(page, status_code=status, headers=_HEADERS)


def _message(lang: str, key: str, status: int) -> HTMLResponse:
    return _html(lang, f"<p>{escape(_T[lang][key])}</p>", status)


@router.get(PATH)
async def password_page(o: Optional[str] = None):
    link = order_link.verify_password(o)
    if link is None or o is None:
        return _message(order_link.peek_lang(o), "spent", 403)
    lang = "en" if link["lang"] == "en" else "es"
    t = _T[lang]
    async with rental._state_lock:
        panel = _order_panel(link["order_id"])
        spent = _spent(rental._load_state(LINKS_FILENAME), link["n"])
    if panel is None:
        return _message(lang, "unavailable", 404)
    if spent:
        return _message(lang, "spent", 410)
    form = (f'<form method="post" action="{PATH}"><input type="hidden" name="o" value="{escape(o)}">'
            f'<p><button class="button" type="submit">{escape(t["button"])}</button></p></form>')
    return _html(lang, f'<p>{escape(t["intro"])}</p>{form}')


@router.post(PATH)
async def password_reveal(request: Request):
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > _MAX_FORM_BYTES:  # refused before the body is read
        return _message("es", "spent", 413)
    raw = await request.body()
    form = {k: v[0] for k, v in parse_qs(raw[:_MAX_FORM_BYTES].decode("utf-8", "replace")).items()}
    token = form.get("o", "")
    link = order_link.verify_password(token)  # the token is the page's only credential: no session, no CSRF
    if link is None or len(raw) > _MAX_FORM_BYTES:
        return _message(order_link.peek_lang(token), "spent", 403)
    lang = "en" if link["lang"] == "en" else "es"
    t = _T[lang]
    async with rental._state_lock:
        panel = _order_panel(link["order_id"])
        if panel is None:
            return _message(lang, "unavailable", 404)
        state = rental._load_state(LINKS_FILENAME)
        if _spent(state, link["n"]):
            return _message(lang, "spent", 410)
        _spend(state, link["n"], int(time.time()))
        rental._save_state(LINKS_FILENAME, state)
    url = escape(panel["panel_url"])
    return _html(lang, (f'<p>{t["panel"]}: <a href="{url}" rel="noreferrer">{url}</a><br>{t["password"]}: '
                        f'<code class="secret">{escape(panel["panel_password"])}</code></p>'
                        f'<p class="notice">{escape(t["shown"])}</p>'))
