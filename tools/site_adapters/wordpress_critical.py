"""The daily critical points of a WordPress site: forms, the order path, buttons and links (fork-owned).

Owner's decision, 2026-12-13: Website Maintenance reports the critical points of every site
daily. On bl-site-package they are live tests in the site's own test mode; a WordPress site
has none, so this module checks each point from outside, as a visitor would, and **writes
nothing to the site**:

* **Forms.** The contact forms on the home and contact pages (Contact Form 7, WPForms,
  Gravity Forms, Elementor, Fluent Forms, Ninja Forms, Jetpack and plain post forms) are
  found in the HTML, and the endpoint each one submits to is checked: CF7's REST route (and
  its form id), ``admin-ajax.php`` for the AJAX builders, the page itself for the rest. A
  form seen on an earlier run that is gone is reported once. **No test message is sent.**
  On WordPress a submission goes through the plugin's own mail settings to whatever
  recipients, autoresponders and CRM hooks the owner set up, plugins such as Flamingo and
  WPForms store it as an entry on the site, and nothing marks it as a test that reaches the
  owner only. bl-site's ``test: true`` contract has no equivalent here, so we check without
  submitting.
* **Orders (WooCommerce).** Through the public Store API, in a throwaway cart session of our
  own (``Cart-Token``): one purchasable product is added to that cart, at least one payment
  method must be on offer, the cart and checkout pages must answer, and the item is removed
  again. That session is the only state the check leaves on the site, and WooCommerce expires
  it by itself (48 h). **No order is ever placed**: the checkout route is never called, and no
  name, e-mail or address is ever sent.
* **Buttons and links on the key pages** (home, contact, shop): internal links and buttons
  must not dead-end, and ``tel:``, ``mailto:`` and WhatsApp links must be well formed.

Every request goes through ``wordpress_health``'s guarded fetch (https, public addresses
only, each redirect hop checked); POSTs never follow a redirect.
"""

from __future__ import annotations

import html as html_lib
import json
import re
import urllib.error
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urldefrag, urljoin, urlparse

from tools.bl_site_client import USER_AGENT
from tools.site_adapters import wordpress_health as wph
from tools.site_adapters.wordpress import WordPressSite

KEY_LINK_CAP = 60
FORMS_LEDGER = "wordpress_forms_seen"
WHY_NO_TEST_SUBMISSION = (
    "A WordPress form mails through the plugin's own settings to every recipient, autoresponder "
    "and CRM hook the owner configured and plugins store it as an entry; nothing marks it as a "
    "test that reaches the owner only, so forms are checked without submitting.")

_A_RE = re.compile(r"<a\b([^>]*)>(.*?)</a\s*>", re.IGNORECASE | re.DOTALL)
_ATTR_RE = re.compile(r"""\b([a-z][a-z0-9_-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
_FORM_RE = re.compile(r"<form\b([^>]*)>(.*?)</form\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_CF7_ID_RE = re.compile(r"""<input\b[^>]*\bname\s*=\s*["']_wpcf7["'][^>]*>""", re.IGNORECASE)
_VALUE_RE = re.compile(r"""\bvalue\s*=\s*["'](\d+)["']""", re.IGNORECASE)
_CART_URL_RE = re.compile(r'"cart_url"\s*:\s*"([^"]+)"')
_BUTTON_RE = re.compile(r"\b(button|btn|wp-block-button__link|wp-element-button|elementor-button)\b", re.IGNORECASE)
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>.]+(\.[^@\s,;<>.]+)+$")
_PHONE_CHARS_RE = re.compile(r"^[+0-9 ().\-/]+$")
_CONTACT_RE = re.compile(r"^(contacto|contact|contactar|contacta|contactanos|contact-us|contacte|contactenos)$")
_SHOP_RE = re.compile(r"^(tienda|shop|store|productos|catalogo|botiga)$")
_CART_SLUGS = ("/cart/", "/carrito/")
_CHECKOUT_SLUGS = ("/checkout/", "/finalizar-compra/")
_WHATSAPP_HOSTS = ("wa.me", "api.whatsapp.com", "web.whatsapp.com", "chat.whatsapp.com")
_DEAD = (404, 410)

Request = Callable[[str, str, dict, Optional[bytes]], dict]


# ── HTTP with headers and a body (the Store API), guarded like every public fetch ──

def make_request(transport: wph.Transport = wph.no_redirect_transport, *, site_url: str = "",
                 resolve: Optional[Callable] = None) -> Request:
    """``(method, url, headers, body) -> {status, headers, body}``; never raises, never redirects.

    Status 0 with ``error`` when the host did not answer or the address is not public.
    """
    def request(method: str, url: str, headers: dict, body: Optional[bytes]) -> dict:
        reason = wph.block_reason(url, site_url or url, resolve)
        if reason:
            return {"status": 0, "headers": {}, "body": "", "error": reason}
        try:
            status, resp_headers, data = transport(method, url, {"User-Agent": USER_AGENT, **headers}, body)
        except (TimeoutError, urllib.error.URLError, OSError, ValueError) as exc:
            return {"status": 0, "headers": {}, "body": "", "error": str(getattr(exc, "reason", exc))}
        return {"status": status, "headers": {k.lower(): v for k, v in (resp_headers or {}).items()},
                "body": (data or b"").decode("utf-8", errors="replace")}
    return request


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _attrs(raw: str) -> dict[str, str]:
    return {k.lower(): html_lib.unescape(a if a else b) for k, a, b in _ATTR_RE.findall(raw or "")}


def _text(inner: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", inner or ""))).strip()[:60]


def _segment(url: str) -> str:
    parts = [p for p in urlparse(url).path.lower().split("/") if p]
    return parts[-1] if parts else ""


# ── the key pages ───────────────────────────────────────────────────────────

def _anchors(page_html: str) -> list[dict]:
    found = []
    for raw, inner in _A_RE.findall(page_html or ""):
        attrs = _attrs(raw)
        href = (attrs.get("href") or "").strip()
        if href:
            found.append({"href": href, "text": _text(inner) or attrs.get("aria-label", "")[:60],
                          "button": bool(_BUTTON_RE.search(attrs.get("class", "")))})
    return found


def _find_page(anchors: list[dict], home_url: str, site_url: str, pattern: re.Pattern) -> Optional[str]:
    for anchor in anchors:
        target = wph._internal_target(anchor["href"], home_url, site_url)
        if target and _segment(target) and pattern.match(_segment(target)):
            return target
    return None


def _woo_page_ids(site: WordPressSite) -> dict[str, str]:
    """Shop, cart and checkout page URLs from WooCommerce's settings, when the user may read them."""
    wanted = {"woocommerce_shop_page_id": "shop", "woocommerce_cart_page_id": "cart",
              "woocommerce_checkout_page_id": "checkout"}
    found: dict[str, str] = {}
    for group in ("products", "advanced"):
        try:
            rows = site.call("GET", f"/wc/v3/settings/{group}")
        except wph._REST_ERRORS:
            continue
        for row in rows if isinstance(rows, list) else []:
            role = wanted.get(row.get("id")) if isinstance(row, dict) else None
            if role and str(row.get("value") or "").isdigit():
                found[role] = str(row["value"])
    urls = {}
    for role, page_id in found.items():
        try:
            link = (site.call("GET", f"/wp/v2/pages/{page_id}", params={"_fields": "link"}) or {}).get("link")
        except wph._REST_ERRORS:
            continue
        if isinstance(link, str) and wph._same_host(link, site.site_url):
            urls[role] = link
    return urls


def key_pages(site_url: str, home_html: str, woo_urls: dict[str, str]) -> dict[str, Optional[str]]:
    home = site_url + "/"
    anchors = _anchors(home_html)
    return {"home": home,
            "contact": _find_page(anchors, home, site_url, _CONTACT_RE),
            "shop": woo_urls.get("shop") or _find_page(anchors, home, site_url, _SHOP_RE)}


# ── buttons and links ───────────────────────────────────────────────────────

def _phone_problem(value: str) -> Optional[str]:
    value = unquote(value).strip()
    digits = re.sub(r"\D", "", value)
    if not value or not _PHONE_CHARS_RE.match(value):
        return "not_a_number"
    if not 8 <= len(digits) <= 15:
        return "wrong_length"
    return None


def _mailto_problem(href: str) -> Optional[str]:
    addresses = unquote(href[7:].split("?", 1)[0]).split(",")
    return None if all(_EMAIL_RE.match(a.strip()) for a in addresses) else "not_an_address"


def _whatsapp_problem(href: str) -> Optional[str]:
    parsed = urlparse(href)
    if parsed.hostname == "chat.whatsapp.com" or parsed.path.startswith("/message/"):
        return None  # a group invite or a business short link: no number to check
    number = (parse_qs(parsed.query).get("phone") or [""])[0] if parsed.query else ""
    number = number or (parsed.path.strip("/") if parsed.hostname == "wa.me" else "")
    return _phone_problem(number) if number else "no_number"


def _special_link(href: str) -> Optional[tuple[str, Optional[str]]]:
    """``(kind, problem)`` for a tel:, mailto: or WhatsApp link; None for any other link."""
    low = href.lower()
    if low.startswith("tel:"):
        return "tel", _phone_problem(href[4:])
    if low.startswith("mailto:"):
        return "mailto", _mailto_problem(href)
    if low.startswith("whatsapp:") or (urlparse(href).hostname or "") in _WHATSAPP_HOSTS:
        return "whatsapp", _whatsapp_problem(href)
    return None


def _link_target(anchor: dict, page_url: str, site_url: str) -> Optional[str]:
    """The URL to probe: an internal link, or a button wherever it points."""
    internal = wph._internal_target(anchor["href"], page_url, site_url)
    if internal or not anchor["button"]:
        return internal
    target = urldefrag(urljoin(page_url, anchor["href"]))[0]
    return target if urlparse(target).scheme in ("http", "https") else None


def _collect_links(pages: dict[str, tuple[str, str]], site_url: str) -> tuple[dict, list[dict]]:
    """``({target: {text, button, found_on}}, malformed)`` across the key pages."""
    targets: dict[str, dict] = {}
    malformed: list[dict] = []
    for role, (page_url, page_html) in pages.items():
        for anchor in _anchors(page_html):
            special = _special_link(anchor["href"])
            if special:
                if special[1] and not any(m["href"] == anchor["href"] for m in malformed):
                    malformed.append({"kind": special[0], "href": anchor["href"][:120], "issue": special[1],
                                      "found_on": role})
                continue
            target = _link_target(anchor, page_url, site_url)
            if target:
                entry = targets.setdefault(target, {"text": anchor["text"], "button": False, "found_on": []})
                entry["button"] = entry["button"] or anchor["button"]
                if role not in entry["found_on"]:
                    entry["found_on"].append(role)
    return targets, malformed


def _is_broken(status: int, internal: bool) -> bool:
    # Another site's 403/429 is a bot wall, not a dead button; our own 5xx is an outage.
    return status == 0 or status in _DEAD or (internal and status >= 500)


def check_links(fetch: wph.Fetch, site_url: str, pages: dict[str, tuple[str, str]],
                answered: dict[str, int]) -> dict:
    targets, malformed = _collect_links(pages, site_url)
    broken, checked = [], 0
    for target, entry in targets.items():
        status = answered.get(target)
        if status is None:
            if checked >= KEY_LINK_CAP:
                continue
            checked += 1
            status = answered[target] = wph._status(fetch, target)
        if _is_broken(status, wph._same_host(target, site_url)):
            broken.append({"url": target, "status": status, **entry})
    return {"status": "fail" if broken or malformed else "pass", "checked": len(targets),
            "capped": checked >= KEY_LINK_CAP, "broken": broken, "malformed": malformed}


# ── forms ───────────────────────────────────────────────────────────────────

# (plugin, how its submissions travel) by a class or id its form carries; first match wins.
_FORM_KINDS = (
    ("contact-form-7", "cf7", lambda a: "wpcf7-form" in a["class"]),
    ("wpforms", None, lambda a: "wpforms-form" in a["class"]),
    ("elementor", "admin_ajax", lambda a: "elementor-form" in a["class"]),
    ("fluent-forms", "admin_ajax", lambda a: "frm-fluent-form" in a["class"]),
    ("gravity-forms", "page", lambda a: a["id"].startswith("gform_")),
    ("jetpack", "page", lambda a: "contact-form" in a["class"]),
)
_NOT_CONTACT = ("search", "comment", "login", "woocommerce", "cart", "checkout", "subscribe")


def _form_kind(attrs: dict, inner: str) -> Optional[tuple[str, str]]:
    a = {"class": attrs.get("class", "").lower(), "id": attrs.get("id", "").lower()}
    for plugin, channel, matches in _FORM_KINDS:
        if matches(a):
            if plugin == "wpforms":
                channel = "admin_ajax" if "wpforms-ajax-form" in a["class"] else "page"
            return plugin, channel
    looks_contact = re.search(r"""type\s*=\s*["']email["']""", inner, re.IGNORECASE) and "<textarea" in inner.lower()
    if attrs.get("method", "").lower() == "post" and looks_contact and \
            not any(word in a["class"] + a["id"] for word in _NOT_CONTACT):
        return "other", "page"
    return None


def find_forms(pages: dict[str, tuple[str, str]], site_url: str) -> list[dict]:
    forms: list[dict] = []
    for role, (page_url, page_html) in pages.items():
        for raw, inner in _FORM_RE.findall(page_html or ""):
            attrs = _attrs(raw)
            kind = _form_kind(attrs, inner)
            if not kind:
                continue
            cf7 = _CF7_ID_RE.search(inner)
            form_id = (_VALUE_RE.search(cf7.group(0)).group(1) if cf7 and _VALUE_RE.search(cf7.group(0))
                       else attrs.get("data-formid") or attrs.get("id") or "")
            action = urldefrag(urljoin(page_url, attrs.get("action") or page_url))[0]
            forms.append({"plugin": kind[0], "channel": kind[1], "id": form_id, "page": role,
                          "page_url": page_url, "action": action if wph._same_host(action, site_url) else page_url})
        if "nf-form-cont" in (page_html or ""):  # Ninja Forms renders its form with JavaScript
            forms.append({"plugin": "ninja-forms", "channel": "admin_ajax", "id": "", "page": role,
                          "page_url": page_url, "action": page_url})
    return forms


def _cf7_check(site: WordPressSite, fetch: wph.Fetch, form: dict, routes: dict) -> tuple[str, Optional[str], int]:
    if not any(r.startswith("/contact-form-7/v1/contact-forms") for r in routes):
        return "fail", "rest_blocked", 0
    if not form["id"]:
        return "pass", None, 200
    res = fetch(site.endpoint(f"/contact-form-7/v1/contact-forms/{form['id']}/feedback/schema"), "GET")
    answer = _json(res["body"]) if res["status"] == 404 else None
    code = answer if isinstance(answer, dict) else {}
    if res["status"] == 404 and code.get("code") == "wpcf7_not_found":
        return "fail", "form_deleted", 404
    # 200, or a CF7 too old to have the schema route: the submit route is registered.
    ok = res["status"] == 200 or (res["status"] == 404 and code.get("code") == "rest_no_route")
    return ("pass", None, res["status"]) if ok else ("fail", "endpoint_down", res["status"])


def _channel_check(site: WordPressSite, fetch: wph.Fetch, form: dict, routes: dict,
                   answered: dict[str, int]) -> tuple[str, Optional[str], int]:
    if form["channel"] == "cf7":
        return _cf7_check(site, fetch, form, routes)
    if form["channel"] == "admin_ajax":
        res = fetch(site.site_url + "/wp-admin/admin-ajax.php", "GET")
        # Without an action WordPress answers 400 "0": the handler is there and reachable.
        ok = res["status"] in (200, 400)
        return ("pass", None, res["status"]) if ok else ("fail", "endpoint_down", res["status"])
    status = answered.get(form["action"])
    if status is None:
        status = answered[form["action"]] = wph._status(fetch, form["action"])
    return ("pass", None, status) if status == 200 else ("fail", "endpoint_down", status)


def check_forms(site: WordPressSite, fetch: wph.Fetch, pages: dict[str, tuple[str, str]],
                history: dict, answered: dict[str, int], index: dict) -> dict:
    """The contact forms on the key pages and whether each one's endpoint answers; ``index`` is
    the public REST index (its ``routes`` tell whether CF7's submit route is reachable)."""
    forms = find_forms(pages, site.site_url)
    routes = index.get("routes") if isinstance(index.get("routes"), dict) else {}
    for form in forms:
        form["status"], form["reason"], form["http_status"] = _channel_check(site, fetch, form, routes, answered)
    ledger: dict = history.setdefault(FORMS_LEDGER, {})
    missing = []
    for role, (page_url, _html) in pages.items():
        now = sorted({f"{f['plugin']}:{f['id']}" for f in forms if f["page"] == role})
        missing += [{"page": role, "page_url": page_url, "form": seen}
                    for seen in ledger.get(page_url, []) if seen not in now]
        ledger[page_url] = now  # a removed form is reported once, then forgotten
    failed = missing or any(f["status"] == "fail" for f in forms)
    return {"status": "fail" if failed else ("pass" if forms else "not_found"), "found": forms,
            "missing": missing, "test_submission": "not_sent", "why_no_test_submission": WHY_NO_TEST_SUBMISSION}


# ── orders (WooCommerce Store API) ──────────────────────────────────────────

def _store(site: WordPressSite, request: Request, method: str, route: str, headers: dict,
           payload: Optional[dict] = None, params: Optional[dict] = None) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    sent = {"Accept": "application/json", **({"Content-Type": "application/json"} if body else {}), **headers}
    res = request(method, site.endpoint(route, params), sent, body)
    res["json"] = _json(res["body"])
    return res


def _purchasable(products: Any) -> Optional[int]:
    for product in products if isinstance(products, list) else []:
        if not isinstance(product, dict) or not product.get("is_purchasable") or not product.get("is_in_stock"):
            continue
        if product.get("type") == "simple":
            return product.get("id")
        variations = product.get("variations") or []
        if product.get("type") == "variable" and variations and isinstance(variations[0], dict):
            return variations[0].get("id")
    return None


def _page_answers(fetch: wph.Fetch, site_url: str, known: Optional[str], slugs: tuple[str, ...]) -> tuple[Optional[str], int]:
    """The first of the known page URL or the usual slugs that answers 200, else the last tried."""
    status, url = 0, None
    for url in ([known] if known else []) + [site_url + s for s in slugs]:
        status = fetch(url, "GET")["status"]
        if status == 200:
            return url, status
    return (known, status) if known else (None, status)


def _order_result(status: str, reason: Optional[str] = None, **extra: Any) -> dict:
    return {"status": status, "reason": reason, "order_placed": False, **extra}


def _cart_session(site: WordPressSite, request: Request) -> tuple[Optional[dict], Optional[dict]]:
    """``(headers that keep our own cart session, None)`` or ``(None, a result explaining why not)``."""
    found = _store(site, request, "GET", "/wc/store/v1/products", {}, params={"per_page": 20})
    if found["status"] != 200:
        return None, _order_result("fail", "store_api_down", http_status=found["status"])
    product = _purchasable(found["json"])
    if product is None:
        return None, _order_result("skipped", "nothing_purchasable")
    cart = _store(site, request, "GET", "/wc/store/v1/cart", {})
    token = cart["headers"].get("cart-token")
    if cart["status"] != 200:
        return None, _order_result("fail", "store_api_down", http_status=cart["status"])
    if not token:
        return None, _order_result("unknown", "no_cart_token")
    headers = {"Cart-Token": token, **({"Nonce": cart["headers"]["nonce"]} if cart["headers"].get("nonce") else {})}
    return {"headers": headers, "product": product}, None


def check_orders(site: WordPressSite, fetch: wph.Fetch, request: Request, woo_urls: dict[str, str],
                 home_html: str) -> dict:
    session, early = _cart_session(site, request)
    if early:
        return early
    added = _store(site, request, "POST", "/wc/store/v1/cart/add-item", session["headers"],
                   {"id": session["product"], "quantity": 1})
    cart = added["json"] if isinstance(added["json"], dict) else {}
    if added["status"] not in (200, 201) or not cart.get("items"):
        return _order_result("fail", "add_to_cart_failed", http_status=added["status"])
    for item in cart.get("items") or []:  # leave our session's cart empty again
        _store(site, request, "POST", "/wc/store/v1/cart/remove-item", session["headers"], {"key": item.get("key")})
    methods = [m for m in cart.get("payment_methods") or [] if isinstance(m, str)]
    found_cart = _CART_URL_RE.search(home_html or "")
    cart_url, cart_status = _page_answers(fetch, site.site_url, woo_urls.get("cart") or (
        found_cart.group(1).replace("\\/", "/") if found_cart else None), _CART_SLUGS)
    checkout_url, checkout_status = _page_answers(fetch, site.site_url, woo_urls.get("checkout"), _CHECKOUT_SLUGS)
    pages = {"payment_methods": methods, "cart_url": cart_url, "checkout_url": checkout_url}
    if not methods:
        return _order_result("fail", "no_payment_method", **pages)
    if cart_status != 200:
        return _order_result("fail", "cart_page_down", http_status=cart_status, **pages)
    if checkout_status != 200:
        return _order_result("fail", "checkout_page_down", http_status=checkout_status, **pages)
    return _order_result("pass", **pages)


# ── the day's run ───────────────────────────────────────────────────────────

def run_daily(site: WordPressSite, history: dict, *, fetch: Optional[wph.Fetch] = None,
              request: Optional[Request] = None, resolve: Optional[Callable] = None,
              answered: Optional[dict[str, int]] = None, authenticated: bool = False) -> dict:
    """Forms, the order path and the key pages' links. Never raises for what the site answers."""
    fetch = fetch or wph.make_fetch(site_url=site.site_url, resolve=resolve)
    request = request or make_request(site_url=site.site_url, resolve=resolve)
    answered = dict(answered or {})
    home = fetch(site.site_url + "/", "GET")
    found_index = _json(fetch(site.endpoint("/"), "GET")["body"])
    index = found_index if isinstance(found_index, dict) else {}
    woo = "wc/store/v1" in (index.get("namespaces") or [])
    woo_urls = _woo_page_ids(site) if woo and authenticated else {}
    keys = key_pages(site.site_url, home["body"] if home["status"] == 200 else "", woo_urls)
    pages: dict[str, tuple[str, str]] = {}
    for role, url in keys.items():
        res = home if role == "home" else (fetch(url, "GET") if url else None)
        if res and res["status"] == 200:
            pages[role] = (url, res["body"])
        if url:
            answered[url] = res["status"] if res else 0
    result = {
        "key_pages": {role: {"url": url, "status": answered.get(url) if url else None} for role, url in keys.items()},
        "forms": check_forms(site, fetch, pages, history, answered, index),
        "orders": check_orders(site, fetch, request, woo_urls, home["body"]) if woo else _order_result(
            "skipped", "no_woocommerce"),
        "key_links": check_links(fetch, site.site_url, pages, answered),
    }
    result["failed"] = [name for name in ("forms", "orders", "key_links") if result[name]["status"] == "fail"]
    return result


# ── what the customer reads ─────────────────────────────────────────────────

_PAGE_ES = {"home": "la portada", "contact": "la página de contacto", "shop": "la tienda"}
_FORM_REASONS = {
    "rest_blocked": "la API de WordPress por la que envía está bloqueada",
    "form_deleted": "el formulario ya no existe en Contact Form 7",
    "endpoint_down": "la dirección a la que envía no responde",
}
_ORDER_REASONS = {
    "store_api_down": "La tienda no responde: no se pudo leer el catálogo ni el carrito",
    "add_to_cart_failed": "No se pudo añadir un producto al carrito",
    "no_payment_method": "La tienda no ofrece ninguna forma de pago activa: nadie puede pagar un pedido",
    "cart_page_down": "La página del carrito no responde",
    "checkout_page_down": "La página de finalizar compra no responde",
}
_MALFORMED = {
    "tel": "El enlace de teléfono «{v}» de {p} no es un número que se pueda marcar.",
    "mailto": "El enlace de correo «{v}» de {p} no es una dirección válida.",
    "whatsapp": "El enlace de WhatsApp de {p} no lleva un número válido ({v}).",
}
FORM_ADVICE = ("Hasta que se arregle, puede que no te lleguen mensajes de la web: atiende el teléfono "
               "y el correo, y que lo revise quien te mantiene la web.")


def _code(status: Optional[int]) -> str:
    return "" if status is None else (" (el servidor no contestó)" if not status else f" (código {status})")


def _forms_findings(forms: dict) -> tuple[list[str], list[str]]:
    critical, ok = [], []
    for form in forms.get("found") or []:
        where = _PAGE_ES.get(form["page"], form["page_url"])
        if form["status"] == "fail":
            critical.append(f"El formulario de contacto de {where} no puede enviar mensajes: "
                            f"{_FORM_REASONS.get(form['reason'], 'falla')}{_code(form.get('http_status'))}. "
                            + FORM_ADVICE)
        else:
            ok.append(f"El formulario de contacto de {where} está en la página y la dirección a la que "
                      "envía responde (no enviamos mensajes de prueba).")
    for gone in forms.get("missing") or []:
        critical.append(f"El formulario de contacto que había en {_PAGE_ES.get(gone['page'], gone['page_url'])} "
                        "ya no aparece. Si lo quitaste tú, ignora este aviso.")
    return critical, ok


def _orders_findings(orders: dict) -> tuple[list[str], list[str]]:
    if orders.get("status") == "fail":
        text = _ORDER_REASONS.get(orders.get("reason"), "La tienda falla")
        return [f"{text}{_code(orders.get('http_status'))}. Hasta que se arregle, puede que no te lleguen "
                "pedidos de la web: que lo revise quien te mantiene la web."], []
    if orders.get("status") == "pass":
        n = len(orders.get("payment_methods") or [])
        return [], [f"Tienda: se puede añadir un producto al carrito, el carrito y la página de pago "
                    f"responden y hay {n} forma{'s' if n != 1 else ''} de pago activa{'s' if n != 1 else ''}. "
                    "No se ha hecho ningún pedido."]
    return [], []


def _links_findings(links: dict) -> tuple[list[str], list[str]]:
    critical = []
    for link in links.get("broken") or []:
        what = "El botón" if link.get("button") else "El enlace"
        where = " y ".join(_PAGE_ES.get(r, r) for r in link.get("found_on") or [])
        label = f" «{link['text']}»" if link.get("text") else ""
        critical.append(f"{what}{label} de {where} lleva a una página que no responde: "
                        f"{link['url']}{_code(link.get('status'))}.")
    for bad in links.get("malformed") or []:
        critical.append(_MALFORMED[bad["kind"]].format(v=bad["href"], p=_PAGE_ES.get(bad["found_on"], "la web")))
    ok = [] if critical or not links.get("checked") else [
        f"Botones y enlaces de las páginas principales: {links['checked']} revisados, todos correctos."]
    return critical, ok


def findings(daily: dict) -> dict:
    """``{"critical", "ok", "checks"}`` in Spanish for the customer's daily e-mail."""
    if not daily:
        return {"critical": [], "ok": [], "checks": {}}
    critical, ok = [], []
    for part, build in (("forms", _forms_findings), ("orders", _orders_findings), ("key_links", _links_findings)):
        found = build(daily.get(part) or {})
        critical += found[0]
        ok += found[1]
    checks = {part: (daily.get(part) or {}).get("status") for part in ("forms", "orders", "key_links")}
    return {"critical": critical, "ok": ok, "checks": {k: v for k, v in checks.items() if v}}
