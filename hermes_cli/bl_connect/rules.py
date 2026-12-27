"""The customer's own business rules for their Chat Assistant, written from a link (fork-owned).

The done page and the chat's «ready» e-mail carry a signed link, ``/conectar/reglas?o=…``
(``order_link.mint_rules``: the order id, the language and a year of validity, nothing else).
The customer writes, in their own words, what their website does not say: what they sell,
whether the assistant may take orders, how they work and are paid, when to hand over to a
person and what it must never promise. They can come back to the same link to change it.

Where the answers go depends on the website:

* **WordPress**: Hermes stores them (``bl_business_rules.save``; the served knowledge adds
  them to every payload as ``business_rules``). The profile's rules are the source of truth.
* **bl-site**: the site's own panel is the source of truth (``site_rules`` reads them from
  ``GET /api/site/config``, ``push_rules`` writes them through ``POST /api/site/texts``). The
  site must run bl-site-package 1.43.0 or newer for those keys; an older site is left alone
  and the CEO hears of it once per failed submit. The customer can also edit them in their
  panel (Mi sitio → Asistente de IA). Hermes stores nothing for a bl-site order.

Nothing here logs rule text: the CEO notice carries the order, the profile, the site and the
short problem, never what the customer wrote.
"""

from __future__ import annotations

import asyncio
import time
from html import escape
from typing import Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from hermes_cli import bl_business_rules
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, order_link, pages
from hermes_cli.bl_connect.domain import _HEADERS, _html
from hermes_cli.bl_connect.flow import base_url
from hermes_cli.bl_connect.order_link import verify_rules

LINK_DAYS = 365
MIN_SITE_VERSION = (1, 43, 0)  # bl-site-package: the ``rules_*`` keys in /api/site/config and texts
_MAX_FORM_BYTES = 32768  # 1,500 accented characters url-encode to ~9 KB; seven fields plus the token

router = APIRouter()


# ── the link ────────────────────────────────────────────────────────────────

def link_for(order_id: str, lang: str = "es") -> Optional[str]:
    """The rules page's link for one order; None without the secret."""
    try:
        token = order_link.mint_rules(order_id, lang, int(time.time()) + LINK_DAYS * 86400)
    except RuntimeError:
        return None
    return f"{base_url()}/conectar/reglas?{urlencode({'o': token})}"


# ── where the order stands ──────────────────────────────────────────────────

def _order_site(order_id: str) -> Optional[dict]:
    """``{"profile", "site_url", "platform", "panel_password"}`` of a provisioned order that has
    a chat record, else None. Caller holds ``rental._state_lock``."""
    site = chat._order_profile(order_id)
    if site is None or not (rental._load_state(chat.CHAT_FILENAME).get("chats") or {}).get(order_id):
        return None
    return site


# ── bl-site: the site's panel is the source of truth ────────────────────────

def site_rules(site: dict) -> Optional[dict]:
    """The rules already on a bl-site site (blocking); None when they cannot be read."""
    if site.get("platform") != "bl-site":
        return None
    rec = {"profile": site["profile"], "site_url": site["site_url"]}
    url = chat._site_url(rec)
    token, _problem = chat._panel_token(rec, url, site["panel_password"])
    if token is None:
        return None
    status, cfg = domain._json_call("GET", f"{url}/api/site/config",
                                    headers={"Authorization": f"Bearer {token}"})
    if status != 200 or not isinstance(cfg, dict):
        return None
    return bl_business_rules.normalize(
        {field: cfg.get("rules_" + field, "") for field in bl_business_rules.TEXT_FIELDS}
        | {"takes_orders": cfg.get("rules_takes_orders") == "1"})


def push_rules(site: dict, rules: dict) -> Optional[str]:
    """Save ``rules`` on a bl-site site through its panel (blocking); None on success or a short
    problem string (``"old_site <version>"`` when the site is too old for the keys)."""
    if site.get("platform") != "bl-site":
        return None
    rec = {"profile": site["profile"], "site_url": site["site_url"]}
    url = chat._site_url(rec)
    token, problem = chat._panel_token(rec, url, site["panel_password"])
    if token is None:
        return problem
    auth = {"Authorization": f"Bearer {token}"}
    status, info = domain._json_call("GET", f"{url}/api/site/status", headers=auth)
    version = info.get("version") if isinstance(info, dict) else None
    if status != 200 or version is None:
        return f"site status at {url} answered {status}"
    if chat._version(version) < MIN_SITE_VERSION:
        return f"old_site {str(version)[:20]}"
    body = {f"rules_{field}": rules[field] for field in bl_business_rules.TEXT_FIELDS}
    body["rules_takes_orders"] = "1" if rules["takes_orders"] else "0"
    status, saved = domain._json_call("POST", f"{url}/api/site/texts", body, auth)
    if status != 200 or not (isinstance(saved, dict) and saved.get("success")):
        return f"saving the rules at {url} answered {status}"
    return None


# ── the page ────────────────────────────────────────────────────────────────

_FIELD_ORDER = ("sells", "takes_orders", "orders_how", "payment", "handoff", "never_promise", "notes")
_HINTS = ("sells", "orders_how", "payment", "handoff", "never_promise")
_TEXTAREA_STYLE = ("width:100%;box-sizing:border-box;padding:.7rem .8rem;font:inherit;border:1px solid "
                   "#c9c0b4;border-radius:10px")

_T = {
    "es": {
        "title": "Las reglas de tu asistente",
        "intro": "Tu asistente de chat ya lee tu web: horario, productos y precios. Aquí le cuentas lo que tu "
                 "web no dice. Escríbelo como se lo explicarías a una persona nueva. Puedes volver a este "
                 "enlace cuando quieras para cambiarlo.",
        "bl_site": "También puedes cambiarlas en tu panel: Mi sitio → Asistente de IA.",
        "unread": "No hemos podido leer las reglas que ya tienes en tu web: lo que guardes aquí las sustituye.",
        "sells": "Qué vendes y a quién",
        "ph_sells": "Ej.: material de oficina y papelería para empresas y particulares",
        "takes_orders": "Mi asistente puede tomar pedidos (una persona de tu equipo los confirma después)",
        "orders_how": "Cómo se hacen los pedidos",
        "ph_orders_how": "Ej.: solo productos del catálogo; los trabajos a medida son presupuestos",
        "payment": "Cómo se paga",
        "ph_payment": "Ej.: transferencia; enviamos los datos al confirmar el pedido",
        "handoff": "Cuándo debe pasar la conversación a una persona",
        "ph_handoff": "Ej.: presupuestos, quejas, pedidos ya hechos",
        "never_promise": "Lo que nunca debe prometer",
        "ph_never_promise": "Ej.: plazos de entrega, descuentos",
        "notes": "Otras notas para tu asistente",
        "button": "Guardar las reglas",
        "unavailable_title": "Tu asistente aún no está listo",
        "unavailable_text": "Este enlace no tiene un asistente de chat que configurar.",
    },
    "en": {
        "title": "Your assistant's rules",
        "intro": "Your chat assistant already reads your website: opening hours, products and prices. Here you "
                 "tell it what your website doesn't say. Write it as you would explain it to a new colleague. "
                 "You can come back to this link whenever you like to change it.",
        "bl_site": "You can also change them in your panel: Mi sitio → Asistente de IA.",
        "unread": "We couldn't read the rules already on your website: what you save here replaces them.",
        "sells": "What you sell, and to whom",
        "ph_sells": "E.g. office supplies for businesses and individuals",
        "takes_orders": "My assistant may take orders (someone on your team confirms them afterwards)",
        "orders_how": "How orders work",
        "ph_orders_how": "E.g. catalogue products only; custom work is quoted",
        "payment": "How customers pay",
        "ph_payment": "E.g. bank transfer; we send the details when we confirm the order",
        "handoff": "When to hand the conversation to a person",
        "ph_handoff": "E.g. quotes, complaints, existing orders",
        "never_promise": "What it must never promise",
        "ph_never_promise": "E.g. delivery dates, discounts",
        "notes": "Other notes for your assistant",
        "button": "Save the rules",
        "unavailable_title": "Your assistant is not ready yet",
        "unavailable_text": "There's no chat assistant to set up with this link.",
    },
}
_NOTICES = {
    "es": {
        "saved": "Guardado. Tu asistente sigue estas reglas en unos minutos.",
        "site_old": "Tu web necesita una actualización para guardar las reglas. Ya nos ha llegado el aviso: te "
                    "escribimos cuando esté.",
        "failed": "No hemos podido guardar las reglas en tu web. Ya nos ha llegado el aviso; vuelve a probar en "
                  "unos minutos.",
    },
    "en": {
        "saved": "Saved. Your assistant follows these rules within minutes.",
        "site_old": "Your website needs an update before it can store the rules. We've been notified and will "
                    "write to you when it's done.",
        "failed": "We couldn't save the rules on your website. We've been notified; please try again in a few "
                  "minutes.",
    },
}
_DONE = {
    "es": ("Último paso: las reglas de tu asistente",
           "Tu asistente ya lee tu web. Cuéntale en dos minutos lo que tu web no dice: qué vendes, si toma "
           "pedidos y cuándo debe pasar la conversación a una persona.", "Escribir las reglas"),
    "en": ("Last step: your assistant's rules",
           "Your assistant already reads your website. Take two minutes to tell it what your website doesn't "
           "say: what you sell, whether it takes orders and when to hand the conversation to a person.",
           "Write the rules"),
}


def done_html(link: Optional[str], lang: str) -> str:
    """The done page's rules card; "" without a link."""
    if link is None:
        return ""
    title, text, button = _DONE["en" if lang == "en" else "es"]
    return (f'<div class="card"><h2>{escape(title)}</h2><p>{escape(text)}</p>'
            f'<a class="button" href="{escape(link)}" rel="noreferrer">{escape(button)}</a></div>')


def fields_html(values: dict, lang: str = "es") -> str:
    """The seven questions, prefilled; the owner's ``/reglas`` page asks the same ones."""
    t, rows = _T[lang], ""
    for field in _FIELD_ORDER:
        if field == "takes_orders":
            rows += (f'<label class="choice"><input type="checkbox" name="takes_orders" value="1"'
                     f'{" checked" if values.get("takes_orders") else ""}>{escape(t["takes_orders"])}</label>')
            continue
        limit = bl_business_rules.LIMITS[field]
        hint = f'<p class="muted">{escape(t["ph_" + field])}</p>' if field in _HINTS else ""
        lines = 6 if limit >= 1000 else 3
        rows += (f'<label for="r_{field}">{escape(t[field])}</label>'
                 f'<textarea id="r_{field}" name="{field}" maxlength="{limit}" rows="{lines}" '
                 f'style="{_TEXTAREA_STYLE}">{escape(values.get(field, ""))}</textarea>{hint}')
    return rows


def render(token: str, lang: str, platform: str, values: dict, notice: Optional[str] = None,
           unread: bool = False, back: Optional[str] = None) -> str:
    """The rules page: the form, prefilled, with the notice of the last save when there is one."""
    t = _T[lang]
    rows = fields_html(values, lang)
    notice_html = f'<p class="notice" role="alert">{escape(_NOTICES[lang][notice])}</p>' if notice else ""
    if unread:
        notice_html += f'<p class="notice" role="alert">{escape(t["unread"])}</p>'
    platform_note = f'<p class="muted">{escape(t["bl_site"])}</p>' if platform == "bl-site" else ""
    body = (
        f'{notice_html}<div class="card"><p>{escape(t["intro"])}</p>{platform_note}'
        f'<form method="post" action="/conectar/reglas"><input type="hidden" name="o" value="{escape(token)}">'
        f'{rows}<button class="button" type="submit">{escape(t["button"])}</button></form></div>'
    )
    return pages._page(t["title"], body, lang=lang, back=back)


def _unavailable(lang: str) -> HTMLResponse:
    t = _T[lang]
    return _html(pages.error(t["unavailable_title"], t["unavailable_text"], lang), 404)


@router.get("/conectar/reglas")
async def rules_page(request: Request, o: Optional[str] = None, n: Optional[str] = None):
    link = verify_rules(o)
    if link is None or o is None:
        return _html(pages.fixed_error("expired", order_link.peek_lang(o)), 403)
    lang = "en" if link["lang"] == "en" else "es"
    async with rental._state_lock:
        site = _order_site(link["order_id"])
        stored = bl_business_rules.load(site["profile"]) if site and site["platform"] != "bl-site" else None
    if site is None:
        return _unavailable(lang)
    unread = False
    if site["platform"] == "bl-site":
        found = await asyncio.to_thread(site_rules, site)
        if found is None:
            values, unread = bl_business_rules.normalize({}), True
        else:
            values = found
    else:
        values = stored or bl_business_rules.normalize({})
    from hermes_cli.bl_connect.routes import back_to_connect  # health: allow PLC0415 -- routes imports this module

    back = back_to_connect(request, link["order_id"], "chat")
    return _html(render(o, lang, site["platform"], values, n if n in _NOTICES[lang] else None, unread, back))


@router.post("/conectar/reglas")
async def rules_submit(request: Request):
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > _MAX_FORM_BYTES:  # refused before the body is read
        return _html(pages.fixed_error("expired", "es"), 413)
    raw = await request.body()
    form = {k: v[0] for k, v in parse_qs(raw[:_MAX_FORM_BYTES].decode("utf-8", "replace")).items()}
    token = form.get("o", "")
    link = verify_rules(token)  # the token is the page's only credential: no session, so no CSRF to forge
    if link is None or len(raw) > _MAX_FORM_BYTES:
        return _html(pages.fixed_error("expired", order_link.peek_lang(token)), 403)
    lang = "en" if link["lang"] == "en" else "es"
    async with rental._state_lock:
        site = _order_site(link["order_id"])
    if site is None:
        return _unavailable(lang)
    rules = bl_business_rules.normalize(form)  # an unchecked checkbox is absent: False
    if site["platform"] == "bl-site":
        problem = await asyncio.to_thread(push_rules, site, rules)  # the lock is not held over HTTP
        if problem is None:
            notice = "saved"
        else:
            rental._notify_ceo(f"🧩 Rules: order {link['order_id']} ({site['profile']}) could not save its "
                               f"assistant rules on {site['site_url']}: {problem}")
            notice = "site_old" if problem.startswith("old_site") else "failed"
    else:
        await bl_business_rules.save(site["profile"], rules)
        notice = "saved"
    back = f"/conectar/reglas?{urlencode({'o': token})}&n={notice}"
    return RedirectResponse(back, status_code=303, headers=_HEADERS)
