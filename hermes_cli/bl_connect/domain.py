"""The customer's own domain for a Site Launch website, guided (fork-owned; plan §3c, step 7).

A Site Launch website starts at its pool address, ``https://s-xxxxxx.sites.biglobster.top``. The
done page and the panel e-mail carry a signed link, ``/conectar/dominio?o=…``
(``order_link.mint_domain``: the order id, the language and a year of validity, nothing else).
The customer types a domain and the page shows the exact records to create: ``A @ → 62.83.91.62``
and ``CNAME www → <domain>`` for a domain of their own, a ``CNAME`` to the pool name for a
subdomain, and a warning to keep them DNS-only («nube gris») when the zone is on Cloudflare.

From there Hermes does the rest, in ``sweep`` (folded into the order sweep, every 10 minutes):

1. **DNS**: the names resolve, through public DoH on 1.1.1.1 and 8.8.8.8 alike, to this server
   only (no AAAA elsewhere), and no CAA record keeps Let's Encrypt out. A domain that already
   pointed here when it was typed (or whose DNS could not be read then), or that two orders
   typed, also needs ``TXT _biglobster.<domain>`` = ``bl-verify=<token>``: pointing here proves
   nothing, since every site on this server does (Brais, 2026-12-15: only in that case).
2. **Coolify**: an ``add_domain`` task for the host runner (``bl_site_ops.queue_task``): the domain
   and ``www.`` are added to the instance's app and it restarts. The runner holds the Coolify
   token; Hermes never does.
3. **Proof**: HTTPS on the new domain answers ``/api/setup/status`` with the same company as the
   pool address, with a valid certificate. Nothing is switched before that.
4. **Switch**: ``site_url`` through the panel (``POST /api/site/texts``, the profile's panel
   password and ``X-Automation-Key`` sent to the pool address, which is in our registry), the
   profile's ``BL_SITE_URL``, the hostname in a Turnstile widget (the shared one while it has
   room, else the next, whose keys a ``set_turnstile`` task gives the site), the ``siteUrl`` of
   the profile's Chat Assistant entry (``bl_chat_registry.set_site_url``), and an e-mail to
   the customer, «tu web ya está en tu dominio».

Silence means fine. The customer is reminded on day 3 and day 10 while DNS is still wrong; the
CEO hears only a domain that is stuck (DNS right but no certificate 2 h later, an API error
twice, nothing done by day 14, Turnstile not updated), each once and cleared when solved.
State: ``bl_site_domains.json`` under HERMES_HOME, 0600, through the rental webhook's lock.
"""

from __future__ import annotations

import asyncio
import copy
import http.client
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from html import escape
from typing import Any, Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from hermes_cli import bl_chat_registry
from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops
from hermes_cli.bl_connect import order_link, pages
from hermes_cli.bl_connect.flow import base_url
from tools.bl_site_client import USER_AGENT
from tools.site_adapters import public_net

_log = logging.getLogger(__name__)

DOMAINS_FILENAME = "bl_site_domains.json"
SERVER_IP = "62.83.91.62"
LINK_DAYS = 365
REMINDER_DAYS = (3, 10)
STUCK_DAYS = 14
NO_CERT_SECONDS = 2 * 3600
ERRORS_TO_ALERT = 2
MAX_ADD_ATTEMPTS = 3  # then the runner is left alone until the customer submits the page again
RESOLVERS = ("https://1.1.1.1/dns-query", "https://8.8.8.8/resolve")
SHARED_WIDGET = "0x4AAAAAAGwsig9uzvHA84x6"  # sites.biglobster.top + cliente.biglobster.top (Brais, 12-15)
POOL_HOSTNAME = "sites.biglobster.top"  # listed on every widget we create: a pool address keeps working
WIDGET_HOSTNAMES = 10  # Cloudflare's free plan, per widget
CF_API = "https://api.cloudflare.com/client/v4"
CF_TOKEN_ENV, CF_ACCOUNT_ENV = "CLOUDFLARE_TURNSTILE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID"
_WIDGET_FIELDS = ("name", "domains", "mode", "bot_fight_mode", "clearance_level", "ephemeral_id", "offlabel",
                  "region")
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])$")
_MAX_FORM_BYTES = 4096
_A, _NS, _SOA, _TXT, _AAAA, _CAA = 1, 2, 6, 16, 28, 257
TXT_LABEL, TXT_PREFIX = "_biglobster", "bl-verify="  # the ownership record, only when required

router = APIRouter()


# ── the link ────────────────────────────────────────────────────────────────

def link_for(order_id: str, lang: str = "es") -> Optional[str]:
    """The domain page's link for a provisioned Site Launch order; None without the secret."""
    try:
        token = order_link.mint_domain(order_id, lang, int(time.time()) + LINK_DAYS * 86400)
    except RuntimeError:
        return None
    return f"{base_url()}/conectar/dominio?{urlencode({'o': token})}"


def normalize(typed: str) -> Optional[str]:
    """``tienda.es`` from what a customer types (``https://www.Tienda.es/``), IDNA-encoded; None
    for anything that is not a public domain name, or is one of ours."""
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(typed or "").strip().lower())
    text = re.split(r"[/?#:]", text, maxsplit=1)[0].rstrip(".")
    try:
        encoded = text.encode("idna").decode("ascii")
        if encoded.encode("ascii").decode("idna") != text:  # IDNA2003 maps some letters (ß → ss): not what they typed
            return None
        text = encoded
    except UnicodeError:
        return None
    if not DOMAIN_RE.match(text) or text == "biglobster.top" or text.endswith(".biglobster.top"):
        return None
    return text


# ── DNS over HTTPS ──────────────────────────────────────────────────────────

def _doh(resolver: str, name: str, rtype: str) -> Optional[dict]:
    """One resolver's answer, or None when it gave none: unreachable, malformed, or SERVFAIL /
    REFUSED, which say nothing about the records (no decision, never "missing")."""
    data = _doh_get(resolver, name, rtype)
    if not isinstance(data, dict) or not isinstance(data.get("Status"), int) or data["Status"] in (2, 5):
        return None
    return data


def _doh_get(resolver: str, name: str, rtype: str) -> Optional[dict]:
    request = urllib.request.Request(f"{resolver}?{urlencode({'name': name, 'type': rtype})}",
                                     headers={"Accept": "application/dns-json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read(65536).decode("utf-8"))
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _answers(data: Optional[dict], code: int) -> list[dict]:
    return [a for a in (data or {}).get("Answer") or [] if isinstance(a, dict) and a.get("type") == code]


def _first(name: str, rtype: str) -> Optional[dict]:
    for resolver in RESOLVERS:
        data = _doh(resolver, name, rtype)
        if data is not None:
            return data
    return None


def _zone(domain: str) -> Optional[str]:
    """The zone ``domain`` lives in: the closest name, itself or above, that has its own SOA.
    None when DNS cannot be read; ``""`` when no zone below a top-level domain holds it."""
    labels = domain.split(".")
    for i in range(len(labels) - 1):
        name = ".".join(labels[i:])
        data = _first(name, "SOA")
        if data is None:
            return None
        if any(a.get("name", "").rstrip(".").lower() == name for a in _answers(data, _SOA)):
            return name
    return ""


def inspect(domain: str) -> dict[str, Any]:
    """What the page shows for a typed domain: ``{"domain", "zone", "kind", "www", "cloudflare"}``,
    or ``{"problem": "dns_unreachable" | "not_registered"}``.

    ``kind`` is ``apex`` (``A @`` plus ``CNAME www``) for the zone itself or its ``www.``, else
    ``sub`` (one ``CNAME`` to the pool name).
    """
    zone = _zone(domain)
    if zone is None:
        return {"problem": "dns_unreachable"}
    if not zone or "." not in zone:
        return {"problem": "not_registered"}
    apex = domain in (zone, f"www.{zone}")
    ns = [a.get("data", "") for a in _answers(_first(zone, "NS"), _NS)]
    return {"domain": zone if apex else domain, "zone": zone, "kind": "apex" if apex else "sub", "www": apex,
            "cloudflare": any(str(n).rstrip(".").lower().endswith(".ns.cloudflare.com") for n in ns)}


def _caa(data: str) -> tuple[str, str]:
    """``(tag, value)`` of one CAA answer, in either form a resolver gives it (presentation or
    RFC 3597 ``\\# len hex``)."""
    text = str(data or "").strip()
    if text.startswith("\\#"):
        try:
            raw = bytes.fromhex("".join(text.split()[2:]))
            length = raw[1]
            return raw[2:2 + length].decode("ascii", "replace").lower(), raw[2 + length:].decode("utf-8", "replace")
        except (ValueError, IndexError):
            return "", ""
    match = re.match(r'^\d+\s+(\S+)\s+"?(.*?)"?$', text)
    return (match.group(1).lower(), match.group(2)) if match else ("", "")


def _caa_blocks(name: str, zone: str) -> bool:
    """Whether a CAA record keeps Let's Encrypt from issuing for ``name``: the closest one up the
    tree (to the zone) decides, and an ``issue`` set without ``letsencrypt.org`` refuses."""
    labels = name.split(".")
    for i in range(len(labels) - 1):
        here = ".".join(labels[i:])
        records = [_caa(a.get("data", "")) for a in _answers(_first(here, "CAA"), _CAA)
                   if a.get("name", "").rstrip(".").lower() == here]
        if records:
            issuers = [value.split(";")[0].strip().lower() for tag, value in records if tag == "issue"]
            return bool(issuers) and "letsencrypt.org" not in issuers
        if here == zone:
            return False
    return False


def _txt_strings(data: str) -> str:
    """One TXT answer's text: its quoted strings joined (a long value comes split), or the raw data."""
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"', str(data or ""))
    return "".join(parts) if parts else str(data or "").strip()


def points_here(domain: str) -> Optional[bool]:
    """Whether ``domain`` or ``www.<domain>`` resolves to this server right now, on either
    resolver; None when DNS could not be read (the caller fails closed and asks for the TXT).
    A domain that already points here when it is typed may be another customer's site."""
    unknown = False
    for name in (domain, f"www.{domain}"):
        for resolver in RESOLVERS:
            data = _doh(resolver, name, "A")
            if data is None:
                unknown = True
            elif SERVER_IP in {str(a.get("data", "")) for a in _answers(data, _A)}:
                return True
    return None if unknown else False


def _txt_proven(record: dict) -> Optional[bool]:
    """Whether ``_biglobster.<domain>`` holds exactly ``bl-verify=<token>`` on both resolvers;
    None when a resolver gave no answer."""
    wanted, name = f"{TXT_PREFIX}{record.get('txt_token')}", f"{TXT_LABEL}.{record['domain']}"
    for resolver in RESOLVERS:
        data = _doh(resolver, name, "TXT")
        if data is None:
            return None
        if wanted not in {_txt_strings(a.get("data", "")) for a in _answers(data, _TXT)}:
            return False
    return True


def check_dns(record: dict) -> Optional[str]:
    """None when every name the site needs resolves to this server on both resolvers, else why:
    ``unreachable`` (no decision), ``a_missing``, ``a_other``, ``aaaa``, ``www``, ``txt_missing``
    (a record that has to prove ownership, ``txt_required``) or ``caa``."""
    names = [record["domain"]] + ([f"www.{record['domain']}"] if record.get("www") else [])
    for resolver in RESOLVERS:
        for i, name in enumerate(names):
            a, aaaa = _doh(resolver, name, "A"), _doh(resolver, name, "AAAA")
            if a is None or aaaa is None:
                return "unreachable"
            ips = {str(x.get("data", "")) for x in _answers(a, _A)}
            if ips != {SERVER_IP}:
                return "www" if i else ("a_other" if ips else "a_missing")
            if _answers(aaaa, _AAAA):  # Let's Encrypt would try IPv6 first, and reach someone else
                return "www" if i else "aaaa"
    if record.get("txt_required"):
        proven = _txt_proven(record)
        if proven is None:
            return "unreachable"
        if not proven:
            return "txt_missing"
    return "caa" if _caa_blocks(record["domain"], record.get("zone") or record["domain"]) else None


def records_for(record: dict) -> list[tuple[str, str, str]]:
    """The records the customer creates, ``(type, name, value)``, as their DNS panel asks for them."""
    zone = record.get("zone") or ""
    label = record["domain"][: -len(zone) - 1] if zone and record["domain"].endswith(f".{zone}") else record["domain"]
    if record.get("kind") == "apex":
        rows = [("A", "@", SERVER_IP), ("CNAME", "www", record["domain"])]
        txt_name = TXT_LABEL
    else:
        rows = [("CNAME", label, record["site_url"].removeprefix("https://"))]
        txt_name = f"{TXT_LABEL}.{label}"
    if record.get("txt_required"):
        rows.append(("TXT", txt_name, f"{TXT_PREFIX}{record['txt_token']}"))
    return rows


# ── the instance behind the order ───────────────────────────────────────────

def _order_site(order_id: str) -> Optional[dict]:
    """``{"profile", "site_url", "panel_password"}`` of a provisioned Site Launch order at a pool
    address, else None: only those can move to a domain here. Caller holds the lock."""
    record = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    result = record.get("result") or {}
    site_url = str(result.get("site_url") or "").rstrip("/")
    if record.get("status") != "provisioned" or not result.get("site_launch") \
            or not bl_site_ops.POOL_URL_RE.match(site_url) or not result.get("profile"):
        return None
    return {"profile": str(result["profile"]), "site_url": site_url,
            "panel_password": str(result.get("panel_password") or "")}


def _profile_env(profile: str) -> dict[str, str]:
    from hermes_cli.profiles import get_profile_dir  # health: allow PLC0415 -- profile code only when a domain moves

    try:
        lines = (get_profile_dir(profile) / ".env").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return {}
    env = {}
    for line in lines:
        key, sep, value = line.removeprefix("export ").partition("=")
        if sep and not key.strip().startswith("#"):
            env[key.strip()] = value.strip().strip("'\"")
    return env


def _contact(order_id: str, profile: str) -> tuple[str, str]:
    """``(name, e-mail)`` to write to: the profile's report address (the questionnaire's
    ``notify_email``), else the order's own. Caller holds the lock."""
    from hermes_cli.bl_connect import notices  # health: allow PLC0415 -- notices imports this module

    notice = (rental._load_state(notices.NOTICES_FILENAME).get("orders") or {}).get(order_id) or {}
    email = _profile_env(profile).get("MAINT_REPORT_EMAIL") or str(notice.get("email") or "")
    return str(notice.get("client_name") or ""), email


# ── the page ────────────────────────────────────────────────────────────────

_T = {
    "es": {
        "title": "Tu web en tu dominio",
        "intro": "Escribe el dominio donde quieres tu web (por ejemplo, <strong>tuempresa.es</strong>). Te "
                 "decimos exactamente qué poner en tu proveedor de dominio; el resto se configura solo.",
        "label": "Tu dominio", "button": "Ver los registros", "change": "Cambiar el dominio",
        "records": "Crea estos registros en el panel DNS de tu proveedor de dominio (donde lo compraste):",
        "type": "Tipo", "name": "Nombre", "value": "Valor",
        "remove": "Si ya hay otros registros A o AAAA en «{name}», bórralos: tu web tiene que apuntar solo aquí.",
        "cloudflare": "Tu dominio usa Cloudflare: crea los registros con la nube en gris («Solo DNS»), no en "
                      "naranja. Con la nube naranja no podemos emitir el certificado de tu web.",
        "waiting": "Lo comprobamos cada 10 minutos. Los cambios de DNS pueden tardar unas horas en verse; "
                   "cuando estén, tu web se conecta sola y te avisamos por correo.",
        "connecting": "Tu DNS ya está bien. Estamos conectando tu web a {domain} y activando su certificado: "
                      "te avisamos por correo en cuanto esté.",
        "live": "Tu web ya está en <a href=\"https://{domain}\" rel=\"noreferrer\">https://{domain}</a>. Tu panel: "
                "https://{domain}/panel, con la misma contraseña.",
        "locked": "Tu web ya se está conectando a {domain}. Si quieres otro dominio, escríbenos.",
        "unavailable_title": "Tu web aún no está lista",
        "unavailable_text": "Este enlace sirve cuando tu web ya está en marcha. Si ya lo está, escríbenos.",
        "problem_a_missing": "Todavía no vemos el registro A de tu dominio.",
        "problem_a_other": "Tu dominio todavía apunta a otra dirección (o a la nube naranja de Cloudflare).",
        "problem_aaaa": "Tu dominio tiene un registro AAAA (IPv6) que apunta a otro sitio: bórralo.",
        "problem_www": "Falta el registro de www, o apunta a otro sitio.",
        "problem_caa": "Un registro CAA de tu dominio no deja a Let's Encrypt emitir el certificado: añade "
                       "letsencrypt.org o bórralo.",
        "problem_taken": "Ese dominio ya está conectado a otra web. Si es tuyo, escríbenos y lo vemos.",
        "problem_txt_missing": "Todavía no vemos el registro TXT «_biglobster» con el valor exacto que te damos.",
        "txt_why": "Tu dominio ya apunta a nuestro servidor; este registro demuestra que es tuyo.",
    },
    "en": {
        "title": "Your website on your domain",
        "intro": "Type the domain you want your website on (for example, <strong>yourcompany.com</strong>). We "
                 "tell you exactly what to set at your domain provider; the rest sets itself up.",
        "label": "Your domain", "button": "Show the records", "change": "Change the domain",
        "records": "Create these records in the DNS panel of your domain provider (where you bought it):",
        "type": "Type", "name": "Name", "value": "Value",
        "remove": "If «{name}» already has other A or AAAA records, delete them: your site must point here only.",
        "cloudflare": "Your domain uses Cloudflare: create the records with the cloud grey («DNS only»), not "
                      "orange. With the orange cloud we cannot issue your site's certificate.",
        "waiting": "We check every 10 minutes. DNS changes can take a few hours to show; once they do, we "
                   "your site connects by itself and we let you know by e-mail.",
        "connecting": "Your DNS is right. We are connecting your site to {domain} and activating its "
                      "certificate: we'll let you know by e-mail as soon as it is ready.",
        "live": "Your website is now at <a href=\"https://{domain}\" rel=\"noreferrer\">https://{domain}</a>. Your "
                "panel: https://{domain}/panel, with the same password.",
        "locked": "Your site is already being connected to {domain}. If you want another domain, write to us.",
        "unavailable_title": "Your website is not ready yet",
        "unavailable_text": "This link works once your website is up. If it already is, write to us.",
        "problem_a_missing": "We can't see your domain's A record yet.",
        "problem_a_other": "Your domain still points somewhere else (or to Cloudflare's orange cloud).",
        "problem_aaaa": "Your domain has an AAAA (IPv6) record pointing somewhere else: delete it.",
        "problem_www": "The www record is missing, or points somewhere else.",
        "problem_caa": "A CAA record on your domain does not let Let's Encrypt issue the certificate: add "
                       "letsencrypt.org or delete it.",
        "problem_taken": "That domain is already connected to another website. If it is yours, write to us.",
        "problem_txt_missing": "We can't see the «_biglobster» TXT record with the exact value we give you yet.",
        "txt_why": "Your domain already points at our server; this record proves it is yours.",
    },
}
_NOTICES = {
    "es": {"invalid": "Eso no parece un dominio. Escríbelo así: tuempresa.es",
           "dns_unreachable": "No hemos podido consultar el DNS ahora mismo. Inténtalo de nuevo en un minuto.",
           "not_registered": "No encontramos ese dominio. ¿Está bien escrito y ya es tuyo?",
           "taken": "Ese dominio ya está conectado a otra web. Si es tuyo, escríbenos y lo vemos."},
    "en": {"invalid": "That doesn't look like a domain. Type it like this: yourcompany.com",
           "dns_unreachable": "We couldn't look up DNS right now. Try again in a minute.",
           "not_registered": "We can't find that domain. Is it spelled right, and is it already yours?",
           "taken": "That domain is already connected to another website. If it is yours, write to us."},
}
_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                                        "frame-ancestors 'none'; base-uri 'none'")}


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers=_HEADERS)


def _records_html(record: dict, t: dict) -> str:
    records = records_for(record)
    rows = "".join(f"<tr><td>{escape(kind)}</td><td><code style=\"user-select:all\">{escape(name)}</code></td>"
                   f"<td><code style=\"user-select:all\">{escape(value)}</code></td></tr>"
                   for kind, name, value in records)
    html = (f'<p>{t["records"]}</p><table style="width:100%;border-collapse:collapse;text-align:left">'
            f'<tr><th>{t["type"]}</th><th>{t["name"]}</th><th>{t["value"]}</th></tr>{rows}</table>'
            f'<p class="muted">{escape(t["remove"].format(name=records[0][1]))}</p>')
    if record.get("txt_required"):
        html += f'<p class="notice">{escape(t["txt_why"])}</p>'
    if record.get("cloudflare"):
        html = f'<p class="notice">{escape(t["cloudflare"])}</p>' + html
    return html


def render(token: str, lang: str, record: Optional[dict], notice: Optional[str] = None,
           back: Optional[str] = None) -> str:
    """The domain page: the form, then the records and where it stands."""
    t = _T[lang]
    rec = record or {}
    status = rec.get("status")
    notice_html = f'<p class="notice" role="alert">{escape(_NOTICES[lang][notice])}</p>' if notice else ""
    form = (f'<form method="post" action="/conectar/dominio"><input type="hidden" name="o" value="{escape(token)}">'
            f'<label for="domain">{t["label"]}</label><input id="domain" name="domain" type="text" maxlength="253" '
            f'autocomplete="off" spellcheck="false" required value="{escape(rec.get("domain", ""))}">'
            f'<button class="button" type="submit">{t["change"] if record else t["button"]}</button></form>')
    if status == "live":
        body = f'<p class="notice ok">{t["live"].format(domain=escape(rec["domain"]))}</p>'
    elif status in ("dns_ok", "adding", "added"):  # blocked shows the form: a resubmit starts over
        body = (f'<p class="notice ok">{escape(t["connecting"].format(domain=rec["domain"]))}</p>'
                + _records_html(rec, t))
    elif rec:
        hint = t.get(f"problem_{rec.get('dns_problem')}")
        body = (f'{_records_html(rec, t)}{f"<p class=notice>{escape(hint)}</p>" if hint else ""}'
                f'<p class="muted">{t["waiting"]}</p>{form}')
    else:
        body = f'<p>{t["intro"]}</p>{form}'
    return pages._page(t["title"], f'{notice_html}<div class="card">{body}</div>', lang=lang, back=back)


def _unavailable(lang: str) -> HTMLResponse:
    t = _T[lang]
    return _html(pages.error(t["unavailable_title"], t["unavailable_text"], lang), 404)


@router.get("/conectar/dominio")
async def domain_page(request: Request, o: Optional[str] = None, n: Optional[str] = None):
    link = order_link.verify_domain(o)
    if link is None or o is None:
        return _html(pages.fixed_error("expired", order_link.peek_lang(o)), 403)
    lang = "en" if link["lang"] == "en" else "es"
    async with rental._state_lock:
        site = _order_site(link["order_id"])
        record = (rental._load_state(DOMAINS_FILENAME).get("domains") or {}).get(link["order_id"])
    if site is None:
        return _unavailable(lang)
    from hermes_cli.bl_connect.routes import back_to_connect  # health: allow PLC0415 -- routes imports this module

    back = back_to_connect(request, link["order_id"])
    return _html(render(o, lang, record, n if n in _NOTICES[lang] else None, back))


@router.post("/conectar/dominio")
async def domain_submit(request: Request):
    length = request.headers.get("content-length", "")
    if not length.isdigit() or int(length) > _MAX_FORM_BYTES:  # refused before the body is read
        return _html(pages.fixed_error("expired", "es"), 413)
    raw = await request.body()
    form = {k: v[0] for k, v in parse_qs(raw[:_MAX_FORM_BYTES].decode("utf-8", "replace")).items()}
    token = form.get("o", "")
    link = order_link.verify_domain(token)  # the token is the page's only credential: no session, so no CSRF to forge
    if link is None or len(raw) > _MAX_FORM_BYTES:
        return _html(pages.fixed_error("expired", order_link.peek_lang(token)), 403)
    lang = "en" if link["lang"] == "en" else "es"
    async with rental._state_lock:  # no DNS lookup for an order that has no website to move
        if _order_site(link["order_id"]) is None:
            return _unavailable(lang)
    domain = normalize(form.get("domain", ""))
    found = await asyncio.to_thread(inspect, domain) if domain else {"problem": "invalid"}
    back = f"/conectar/dominio?{urlencode({'o': token})}"
    if found.get("problem"):
        return RedirectResponse(f"{back}&n={found['problem']}", status_code=303, headers=_HEADERS)
    here = await asyncio.to_thread(points_here, found["domain"])  # True, False, or None (fail closed)
    now = int(time.time())
    async with rental._state_lock:
        site = _order_site(link["order_id"])
        if site is None:
            return _unavailable(lang)
        state = rental._load_state(DOMAINS_FILENAME)
        records = state.setdefault("domains", {})
        prior = records.get(link["order_id"]) or {}
        if _claimed_elsewhere(records, link["order_id"], found["domain"]):
            return RedirectResponse(f"{back}&n=taken", status_code=303, headers=_HEADERS)  # one domain, one site
        if prior.get("status") in ("adding", "added", "live") and prior.get("domain") != found["domain"]:
            t = _T[lang]
            return _html(pages.error(t["title"], t["locked"].format(domain=prior["domain"]), lang), 409)
        same = [other for oid, other in records.items() if oid != link["order_id"] and other.get("domain") == found["domain"]]
        for other in same:  # two orders typed one domain: neither goes on without proving it is theirs
            _require_txt(other)
        if prior and prior.get("domain") == found["domain"] and prior.get("status") != "blocked":
            prior["cloudflare"] = found["cloudflare"]  # the same domain again: nothing starts over
            if same:
                _require_txt(prior)
        else:  # new, changed, or blocked after failed attempts: the customer's resubmit starts over
            name, email = _contact(link["order_id"], site["profile"])
            record = {
                **{k: found[k] for k in ("domain", "zone", "kind", "www", "cloudflare")},
                "profile": site["profile"], "site_url": site["site_url"], "lang": lang, "name": name,
                "email": email, "requested_at": prior.get("requested_at") or now, "status": "waiting_dns",
                "reminded": prior.get("reminded") or [], "errors": 0, "attempts": 0, "alerted": {}, "done": {}}
            if prior.get("domain") == found["domain"] and prior.get("txt_required"):  # never lifted once set
                record.update(txt_required=True, txt_token=prior["txt_token"])
            if here is not False or same:  # already points here (or unknown): it may be someone else's site
                _require_txt(record)
            records[link["order_id"]] = record
        rental._save_state(DOMAINS_FILENAME, state)
    return RedirectResponse(back, status_code=303, headers=_HEADERS)


def _require_txt(record: dict) -> None:
    """This record proves ownership with ``TXT _biglobster.<domain>`` before it can reach
    ``dns_ok``; never lifted once set, and a live site is past needing it."""
    if record.get("status") != "live" and not record.get("txt_required"):
        record.update(txt_required=True, txt_token=secrets.token_urlsafe(18))


# ── the switch: proof, panel, profile, Turnstile, e-mail ─────────────────────

def _json_call(method: str, url: str, body: Optional[dict] = None, headers: Optional[dict] = None,
               redirects: int = public_net.MAX_REDIRECTS) -> tuple[int, Any]:
    head = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        head["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    try:
        status, _h, raw = public_net.request(method, url, head, data, timeout=15, max_bytes=65536,
                                             max_redirects=redirects)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError, public_net.BlockedAddress):
        return 0, None
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None
    except (ValueError, UnicodeDecodeError):
        return status, None


def serves_this_instance(record: dict) -> bool:
    """HTTPS on the domain, certificate checked, answers as the very instance at the pool address.
    No redirect is followed: a domain that redirects to the pool address is not serving the site."""
    _s, here = _json_call("GET", f"https://{record['domain']}/api/setup/status", redirects=0)
    _s, there = _json_call("GET", f"{record['site_url']}/api/setup/status", redirects=0)
    return (isinstance(here, dict) and isinstance(there, dict) and here.get("configured") is True
            and bool(here.get("company_name")) and here.get("company_name") == there.get("company_name"))


def set_site_url(record: dict, panel_password: str) -> Optional[str]:
    """``site_url`` through the panel, signed in at the pool address; None, or what went wrong."""
    password = _profile_env(record["profile"]).get("BL_SITE_PANEL_PASSWORD") or panel_password
    # The pool address is in our registry; the service's own key, from the process env (no
    # profile scope here: get_env_value refuses under multiplex).
    key = os.environ.get("BL_SITE_AUTOMATION_KEY", "").strip()
    status, login = _json_call("POST", f"{record['site_url']}/api/auth/login", {"password": password},
                               {"X-Automation-Key": key} if key else None)
    token = login.get("token") if isinstance(login, dict) else None
    if status != 200 or not token:
        return f"panel login at {record['site_url']} answered {status}"
    status, saved = _json_call("POST", f"{record['site_url']}/api/site/texts",
                               {"site_url": f"https://{record['domain']}"}, {"Authorization": f"Bearer {token}"})
    if status != 200 or not (isinstance(saved, dict) and saved.get("success")):
        return f"saving site_url at {record['site_url']} answered {status}"
    return None


def set_profile_url(record: dict) -> None:
    """The profile's ``BL_SITE_URL``: every agent writes to the new address from its next run."""
    write_profile_env(record["profile"], "BL_SITE_URL", f"https://{record['domain']}")


def write_profile_env(profile: str, key: str, value: str) -> None:
    """Set ``key`` in a profile's ``.env`` (the customer-domain step, the Chat Assistant's token).

    Not ``config.save_env_value``: it returns silently when the write is refused, and it
    publishes the value into this process's ``os.environ``, which every profile shares (a
    profile's ``.env`` never reaches ``os.environ``). Same lock and atomic replace, no publish,
    and the file is read back: ``ValueError`` unless it now holds the new value.
    """
    from hermes_cli import config  # health: allow PLC0415 -- Hermes config only when a profile changes
    from hermes_cli.profiles import get_profile_dir  # health: allow PLC0415 -- idem

    config.require_env_writable(key, "set")
    env_path = get_profile_dir(profile) / ".env"
    with config._env_write_lock(env_path):
        lines = config._read_env_lines(env_path) if env_path.exists() else []
        line = f"{key}={config._quote_env_value(value)}\n"
        index = next((i for i, text in enumerate(lines) if config._env_line_defines_key(text, key)), None)
        if index is None:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(line)
        else:
            lines[index] = line
        config._write_env_lines(env_path, lines, preserve_mode=env_path.exists())
    if _profile_env(profile).get(key) != value:
        raise ValueError(f"{key} in profile {profile} is still not the new value after the write")


class CloudflareError(RuntimeError):
    pass


def _cf_credentials() -> tuple[str, str]:
    """The service's own Cloudflare token and account, from the process env: the domain step runs
    in no profile's secret scope, where ``get_env_value`` refuses under multiplex."""
    return os.environ.get(CF_TOKEN_ENV, "").strip(), os.environ.get(CF_ACCOUNT_ENV, "").strip()


def turnstile_configured() -> bool:
    return all(_cf_credentials())


def _cf(method: str, path: str, body: Optional[dict] = None) -> dict:
    """One Turnstile widgets call; the ``result``, or ``CloudflareError`` with Cloudflare's own
    error messages (never the token)."""
    token, account = _cf_credentials()
    request = urllib.request.Request(
        f"{CF_API}/accounts/{account}/challenges/widgets{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read(262144).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            errors = json.loads(exc.read(65536).decode("utf-8")).get("errors")
        except (ValueError, UnicodeDecodeError, AttributeError):
            errors = None
        raise CloudflareError(f"Cloudflare answered {exc.code} {errors or ''}".strip()[:300]) from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise CloudflareError(f"Cloudflare unreachable: {type(exc).__name__}") from None
    if not isinstance(data, dict) or not data.get("success") or not isinstance(data.get("result"), dict):
        errors = data.get("errors") if isinstance(data, dict) else None
        raise CloudflareError(f"Cloudflare refused: {errors}"[:300])
    return data["result"]


def place_in_widget(domain: str, ours: list[str]) -> tuple[str, Optional[str]]:
    """List ``domain`` on a widget with room: the shared one, then each widget we created, then a
    new one. ``(site key, secret)``; the secret only for a widget other than the shared one, whose
    keys the site has to be given."""
    for sitekey in (SHARED_WIDGET, *ours):
        widget = _cf("GET", f"/{sitekey}")
        listed = [str(d).lower() for d in widget.get("domains") or []]
        secret = None if sitekey == SHARED_WIDGET else widget.get("secret")
        if domain in listed:
            return sitekey, secret
        if len(listed) < WIDGET_HOSTNAMES:
            _cf("PUT", f"/{sitekey}", {**{k: widget[k] for k in _WIDGET_FIELDS if k in widget},
                                       "domains": [*listed, domain]})
            if domain not in [str(d).lower() for d in _cf("GET", f"/{sitekey}").get("domains") or []]:
                raise CloudflareError(f"{domain} is not listed on widget {sitekey} after the update")
            return sitekey, secret
    created = _cf("POST", "", {"name": f"BigLobster sites {len(ours) + 2}", "mode": "managed",
                               "domains": [POOL_HOSTNAME, domain]})
    if not created.get("sitekey") or not created.get("secret"):
        raise CloudflareError("Cloudflare created a widget without keys")
    if domain not in [str(d).lower() for d in created.get("domains") or []]:
        raise CloudflareError(f"Cloudflare created widget {created['sitekey']} without {domain}")
    return created["sitekey"], created["secret"]


_LIVE_MAIL = {
    "es": ("Tu web ya está en tu dominio",
           "Hola{name}:\n\nTu web ya está en tu dominio: https://{domain}\nTu panel: https://{domain}/panel "
           "(con la misma contraseña).\n\nLa dirección anterior, {old}, sigue funcionando.\n\n"
           "Un saludo,\nBigLobster\n"),
    "en": ("Your website is now on your domain",
           "Hi{name},\n\nYour website is now on your domain: https://{domain}\nYour panel: https://{domain}/panel "
           "(same password).\n\nThe old address, {old}, keeps working.\n\nBest regards,\nBigLobster\n"),
}
_REMINDER_MAIL = {
    "es": ("Falta un paso para tener tu web en {domain}",
           "Hola{name}:\n\nTodavía no vemos los registros DNS de {domain}. {problem}\n\nCréalos en el panel DNS de "
           "tu proveedor de dominio:\n\n{records}\n\n{cloudflare}Puedes ver el estado aquí:\n{link}\n\nSi algo no "
           "te funciona, responde a este correo y lo hacemos contigo.\n\nBigLobster\n"),
    "en": ("One step left to have your website on {domain}",
           "Hi{name},\n\nWe still can't see the DNS records for {domain}. {problem}\n\nCreate them in your domain "
           "provider's DNS panel:\n\n{records}\n\n{cloudflare}You can see where it stands here:\n{link}\n\nIf "
           "anything does not work for you, reply to this e-mail and we'll do it with you.\n\nBigLobster\n"),
}


def _mail(record: dict, which: dict, **fields: str) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = which["en" if record.get("lang") == "en" else "es"]
    values = {"domain": record["domain"], "name": f", {record['name']}" if record.get("name") else "", **fields}
    return maintenance_mail.send(record.get("email"), subject.format(**values), body.format(**values))


def _reminder(order_id: str, record: dict) -> dict:
    lang = "en" if record.get("lang") == "en" else "es"
    t = _T[lang]
    records = "\n".join(f"  {kind}   {name}   {value}" for kind, name, value in records_for(record))
    return _mail(record, _REMINDER_MAIL, records=records, problem=t.get(f"problem_{record.get('dns_problem')}", ""),
                 link=link_for(order_id, lang) or "", cloudflare=f"{t['cloudflare']}\n\n" if record.get("cloudflare") else "")


# ── the sweep ───────────────────────────────────────────────────────────────

CLAIMING = ("dns_ok", "adding", "added", "live")  # an order holds its domain from right DNS on, not before
_sweep_lock = asyncio.Lock()  # one sweep at a time: an overlap would place widgets and send mail twice


def _claimed_elsewhere(records: dict, order_id: str, domain: str) -> bool:
    return any(oid != order_id and other.get("domain") == domain and other.get("status") in CLAIMING
               for oid, other in records.items())


def _failed(rec: dict, error: str) -> None:
    rec["errors"] = rec.get("errors", 0) + 1
    rec["last_error"] = error[:300]


def _ok(rec: dict) -> None:
    """A step that went through: errors count again from zero ("in a row")."""
    rec.update(errors=0, last_error=None)


def _dns_step(order_id: str, rec: dict, now: int, remind: bool) -> None:
    """``waiting_dns`` → ``dns_ok`` once DNS is right; the reminder reserved for this round meanwhile."""
    problem = check_dns(rec)
    if problem is None:
        rec.update(status="dns_ok", dns_ok_at=now, dns_problem=None)
        return
    if problem == "unreachable":  # no decision this round
        return
    rec["dns_problem"] = problem
    if remind:  # marked sent in the state file before this round started: never twice
        sent = _reminder(order_id, rec)
        if not sent.get("sent"):
            _failed(rec, f"reminder e-mail: {sent.get('error')} {sent.get('detail') or ''}".strip())


def _runner_step(rec: dict, outcome: Optional[dict], queue: list, now: int) -> None:
    """``dns_ok`` → ``adding`` (an ``add_domain`` task) → ``added`` on the runner's report; a failure
    goes back to ``dns_ok`` for the next round, or to ``blocked`` after ``MAX_ADD_ATTEMPTS``."""
    if rec.get("status") == "dns_ok":
        queue.append(("add_domain", {"site_url": rec["site_url"], "domain": rec["domain"], "www": bool(rec.get("www"))}))
        rec.update(status="adding", attempts=rec.get("attempts", 0) + 1)
    elif rec.get("status") == "adding":
        state = (outcome or {}).get("status")
        if state == "done":
            rec.update(status="added", added_at=now)
            _ok(rec)
        elif state not in ("queued", "running"):  # failed, or the task was lost
            _failed(rec, f"add_domain: {(outcome or {}).get('error') or 'the task was lost'}")
            rec["status"] = "blocked" if rec.get("attempts", 0) >= MAX_ADD_ATTEMPTS else "dns_ok"


def _switch_step(rec: dict, panel_password: str, now: int) -> None:
    """``added`` → ``live`` once HTTPS answers as this instance: the panel's ``site_url``, then
    the profile's ``BL_SITE_URL``, each once."""
    done = rec["done"]
    if not serves_this_instance(rec):
        return
    if not done.get("site_url"):
        error = set_site_url(rec, panel_password)
        if error:
            _failed(rec, error)
            return
        done["site_url"] = now
    if not done.get("profile"):
        try:
            set_profile_url(rec)
        except (OSError, ValueError) as exc:
            _failed(rec, f"BL_SITE_URL in profile {rec['profile']}: {exc}")
            return
        done["profile"] = now
    rec.update(status="live", live_at=now)
    _ok(rec)


def _turnstile_step(rec: dict, outcome: Optional[dict], widgets: list[str], queue: list, now: int) -> Optional[str]:
    """The live domain on a Turnstile widget; a widget created for it is returned, to be recorded."""
    done = rec["done"]
    if rec.get("turnstile_task"):  # the site is being given another widget's keys
        state = (outcome or {}).get("status")
        if state == "done":
            done["turnstile"] = now
            _ok(rec)
        elif state not in ("queued", "running"):
            _failed(rec, f"set_turnstile: {(outcome or {}).get('error') or 'the task was lost'}")
            rec["turnstile_task"] = None  # placed again next round
        return None
    try:
        sitekey, secret = place_in_widget(rec["domain"], widgets)
    except CloudflareError as exc:
        _failed(rec, f"Turnstile: {exc}")
        return None
    rec["turnstile_widget"] = sitekey  # which widget this site uses
    if sitekey == SHARED_WIDGET:
        done["turnstile"] = now
        _ok(rec)
    elif secret:
        queue.append(("set_turnstile", {"site_url": rec["site_url"], "site_key": sitekey, "secret": secret}))
    else:
        _failed(rec, f"Turnstile widget {sitekey} gave no secret")
    return sitekey if sitekey not in (SHARED_WIDGET, *widgets) else None


def _work(order_id: str, record: dict, outcome: Optional[dict], panel_password: str, now: int) -> dict:
    """DNS, the runner, the proof and the switch for one domain, on a copy; blocking. Domains run
    side by side; Turnstile and the e-mail come after, one at a time (``_finish``).

    Returns ``{"record": the record after, "queue": [(type, params)]}``. ``outcome`` is the
    runner's answer on the record's pending task, if it has one.
    """
    rec = copy.deepcopy(record)
    remind = bool(rec.pop("remind", False))
    queue: list[tuple[str, dict]] = []
    if rec.get("status") == "waiting_dns":
        _dns_step(order_id, rec, now, remind)
    _runner_step(rec, outcome, queue, now)
    if rec.get("status") == "added":
        _switch_step(rec, panel_password, now)
    return {"record": rec, "queue": queue}


def _finish(rec: dict, outcome: Optional[dict], widgets: list[str], now: int) -> dict:
    """A live domain's Turnstile, then the e-mail; one domain at a time, since widgets are shared.

    The news waits for Turnstile when it can be done (credentials set): the new domain's contact
    form and panel login would refuse visitors before. Without credentials it goes out at once,
    and the CEO hears that Turnstile was not updated.
    """
    rec = copy.deepcopy(rec)
    done, queue, new_widget = rec["done"], [], None
    if rec.get("status") != "live":
        return {"record": rec, "queue": queue, "widget": None}
    configured = turnstile_configured()
    if configured and not done.get("turnstile"):
        new_widget = _turnstile_step(rec, outcome, widgets, queue, now)
    if done.get("emailed") or (configured and not done.get("turnstile")):
        return {"record": rec, "queue": queue, "widget": new_widget}
    done["emailed"] = now  # once, sent or not: a failure is the CEO's to hear, not a retry every round
    if not rec.get("email"):
        rec["no_email"] = True
    else:
        sent = _mail(rec, _LIVE_MAIL, old=str(rec["site_url"]))
        if not sent.get("sent"):
            _failed(rec, f"«tu web ya está en tu dominio» e-mail: {sent.get('error')} {sent.get('detail') or ''}".strip())
    return {"record": rec, "queue": queue, "widget": new_widget}


def _alerts(order_id: str, rec: dict, now: int) -> list[str]:
    """What the CEO must hear about one domain, each once; a flag clears when its cause does."""
    out, alerted = [], rec.setdefault("alerted", {})
    who = f"{rec['domain']} ({rec.get('profile')}, order {order_id})"

    def once(flag: str, condition: bool, text: str) -> None:
        if condition and not alerted.get(flag):
            out.append(text)
            alerted[flag] = now
        elif not condition:
            alerted.pop(flag, None)

    live = rec.get("status") == "live"
    once("no_cert", rec.get("status") in ("dns_ok", "adding", "added", "blocked")
         and now - rec.get("dns_ok_at", now) > NO_CERT_SECONDS,
         f"⚠️ Domain {who}: DNS has been right for over 2 h and HTTPS still does not answer as the site "
         "(certificate or Coolify). Check the app's domains in Coolify and Traefik's log on the host.")
    once("errors", rec.get("errors", 0) >= ERRORS_TO_ALERT,
         f"⚠️ Domain {who}: {rec.get('errors')} errors in a row. Last: {rec.get('last_error')}"
         + (". The runner is left alone: once fixed, the customer submits the domain page again."
            if rec.get("status") == "blocked" else ""))
    once("stuck", not live and now - rec.get("requested_at", now) > STUCK_DAYS * 86400,
         f"⚠️ Domain {who}: requested {STUCK_DAYS} days ago and still not live ({rec.get('status')}, DNS: "
         f"{rec.get('dns_problem') or 'ok'}). Write to {rec.get('email') or 'the customer'}.")
    once("turnstile", live and not rec["done"].get("turnstile") and not turnstile_configured(),
         f"⚠️ Turnstile not updated for {rec['domain']}: {CF_TOKEN_ENV} / {CF_ACCOUNT_ENV} are not set, so "
         "Turnstile on that domain refuses its visitors (contact form, panel login). Set both in the service "
         "env; the next sweep adds the domain to a widget.")
    once("no_email", bool(rec.get("no_email")),
         f"⚠️ Domain {who} is live, but the order has no e-mail address: tell the customer yourself.")
    return out


def _finished(record: dict) -> bool:
    return record.get("status") == "live" and {"turnstile", "emailed", "chat"} <= set(record.get("done") or {})


async def _chat_step(rec: dict, now: int) -> None:
    """A live domain's Chat Assistant entry: the lead bot reads the site from the new domain too."""
    if rec.get("status") != "live" or rec["done"].get("chat"):
        return
    try:
        await bl_chat_registry.set_site_url(str(rec.get("profile") or ""), f"https://{rec['domain']}")
    except (OSError, RuntimeError, ValueError) as exc:
        _failed(rec, f"chat registry siteUrl: {exc}")
        return
    rec["done"]["chat"] = now


def _reserve_reminder(record: dict, now: int) -> None:
    """Mark a due reminder sent before it is sent: a sweep that dies after SMTP never repeats it."""
    if record.get("status") != "waiting_dns" or not record.get("email"):
        return
    age = now - record.get("requested_at", now)
    due = [d for d in REMINDER_DAYS if age >= d * 86400 and d not in record.get("reminded", [])]
    if due:
        record["reminded"] = sorted(set(record.get("reminded", [])) | set(due))
        record["remind"] = True


async def sweep(now: Optional[float] = None) -> list[str]:
    """Move every unfinished domain one step; the CEO's alerts. The order sweep calls it."""
    async with _sweep_lock:
        return await _sweep(int(now if now is not None else time.time()))


async def _sweep(now: int) -> list[str]:
    async with rental._state_lock:
        state = rental._load_state(DOMAINS_FILENAME)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        widgets = [str(w) for w in state.get("widgets") or []]
        todo = []
        for order_id, record in (state.get("domains") or {}).items():
            if _finished(record):
                continue
            _reserve_reminder(record, now)
            task_id = record.get("turnstile_task") or (record.get("task_id") if record.get("status") == "adding" else None)
            site = _order_site(order_id) or {}
            todo.append((order_id, copy.deepcopy(record), bl_site_ops.task_outcome(ops, task_id) if task_id else None,
                         site.get("panel_password", "")))
        if todo:
            rental._save_state(DOMAINS_FILENAME, state)
    results = await asyncio.gather(*(asyncio.to_thread(_work, oid, rec, outcome, password, now)
                                     for oid, rec, outcome, password in todo), return_exceptions=True)
    finished = []
    for (order_id, before, outcome, _password), result in zip(todo, results):
        new_widget: Optional[str] = None
        try:
            if isinstance(result, BaseException):
                raise result
            last = await asyncio.to_thread(_finish, result["record"], outcome, widgets, now)
            rec, queue, new_widget = last["record"], result["queue"] + last["queue"], last["widget"]
            await _chat_step(rec, now)
        except Exception as exc:  # health: allow BLE001 -- one domain's failure is that domain's; logged with its traceback
            _log.exception("customer-domain step failed for order %s", order_id)
            rec, queue = copy.deepcopy(before), []
            rec.pop("remind", None)  # it may have gone out before the failure: the day stays marked
            _failed(rec, f"the sweep failed on this domain: {type(exc).__name__}: {exc}")
        if new_widget:  # recorded at once: a later failure must not create another
            widgets.append(new_widget)
            async with rental._state_lock:
                fresh = rental._load_state(DOMAINS_FILENAME)
                if new_widget not in fresh.setdefault("widgets", []):
                    fresh["widgets"].append(new_widget)
                rental._save_state(DOMAINS_FILENAME, fresh)
        finished.append((order_id, before, rec, queue))
    alerts = []
    async with rental._state_lock:  # merged into a fresh read: the customer may have resubmitted meanwhile
        state = rental._load_state(DOMAINS_FILENAME)
        ops = rental._load_state(bl_site_ops.OPS_FILENAME)
        records = state.setdefault("domains", {})
        for order_id, before, rec, queue in finished:
            current = records.get(order_id) or {}
            if (current.get("domain"), current.get("status")) != (before.get("domain"), before.get("status")):
                continue  # resubmitted while this round worked: the next round starts from the new record
            if any(t == "add_domain" for t, _p in queue) and _claimed_elsewhere(records, order_id, rec["domain"]):
                rec.update(status="waiting_dns", dns_problem="taken", attempts=max(rec.get("attempts", 1) - 1, 0))
                queue = [(t, params) for t, params in queue if t != "add_domain"]  # first order to right DNS keeps it
            for task_type, params in queue:
                rec["task_id" if task_type == "add_domain" else "turnstile_task"] = \
                    bl_site_ops.queue_task(ops, task_type, params, now)
            alerts += _alerts(order_id, rec, now)
            records[order_id] = rec
        if finished:
            rental._save_state(bl_site_ops.OPS_FILENAME, ops)
            rental._save_state(DOMAINS_FILENAME, state)
    return alerts
