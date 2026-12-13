"""The daily critical points of a WordPress site (tools/site_adapters/wordpress_critical.py).

What these pin, in order of blast radius:

1. Nothing is written to the site: public pages are GET/HEAD, no form is ever submitted, and
   the only POSTs are WooCommerce's cart add/remove in our own throwaway session; the
   checkout route is never called and no name, e-mail or address is ever sent.
2. Forms: each plugin's form is found and its endpoint checked; a form that vanished is
   reported once.
3. Orders: the Store API path, each way it fails, and when it does not apply.
4. Buttons and links on the key pages: dead links and buttons, malformed tel:/mailto:/WhatsApp.
5. What the customer reads for each.

Never the network: REST and Store API go to fakes, public pages to ``FakePages``.
"""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from tests.tools.test_site_adapters_wordpress_health_fork import ADMIN, PUBLIC, SITE, FakePages, FakeWP, resolver
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_critical as wpc

CF7_ROUTE = "/contact-form-7/v1/contact-forms/(?P<id>\\d+)/feedback"
INDEX = {"name": "Tienda", "home": SITE, "namespaces": ["wp/v2", "contact-form-7/v1", "wc/store/v1"],
         "routes": {"/": {}, CF7_ROUTE: {}}}
HOME = f"""<html><body>
<nav><a href="{SITE}/contacto/">Contacto</a> <a href="/tienda/">Tienda</a> <a href="/sobre-nosotros/">Nosotros</a></nav>
<a class="wp-block-button__link" href="https://reservas.example/cita">Pide cita</a>
<a href="tel:+34 600 000 000">Llámanos</a> <a href="mailto:hola@tienda.example?subject=Hola">Escríbenos</a>
<a href="https://wa.me/34600000000">WhatsApp</a>
<form role="search" method="get" class="search-form"><input name="s"></form>
<script>var wc_add_to_cart_params = {{"cart_url":"https:\\/\\/tienda.example\\/carrito\\/"}};</script>
</body></html>"""
CF7_FORM = """<div class="wpcf7"><form action="/contacto/#wpcf7-f42-p7-o1" method="post" class="wpcf7-form init">
<input type="hidden" name="_wpcf7" value="42"><input type="email" name="your-email"><textarea></textarea></form></div>"""
CONTACT = f"<html><body><h1>Contacto</h1>{CF7_FORM}<a href='{SITE}/'>Inicio</a></body></html>"
SHOP = "<html><body><a class='button' href='/producto/uno/'>Comprar</a></body></html>"


def pages(**extra):
    base = {SITE + "/": HOME, SITE + "/contacto/": CONTACT, SITE + "/tienda/": SHOP,
            SITE + "/sobre-nosotros/": "ok", SITE + "/producto/uno/": "ok",
            "https://reservas.example/cita": "ok", SITE + "/carrito/": "carrito", SITE + "/checkout/": "pago",
            SITE + "/wp-json/": json.dumps(INDEX),
            SITE + "/wp-json/contact-form-7/v1/contact-forms/42/feedback/schema": "{}",
            SITE + "/wp-admin/admin-ajax.php": (400, "0")}
    return FakePages({**base, **extra})


class FakeStore:
    """WooCommerce's Store API: products, our cart session, add/remove item. Records requests."""

    def __init__(self, *, products=None, methods=("bacs", "stripe"), add_status=201, token="tok-1"):
        self.products = [{"id": 11, "type": "simple", "is_purchasable": True, "is_in_stock": True}] \
            if products is None else products
        self.methods, self.add_status, self.token = list(methods), add_status, token
        self.calls = []

    def __call__(self, method, url, headers, body):
        route = urlparse(url).path.removeprefix("/wp-json")
        sent = json.loads(body) if body else None
        self.calls.append({"method": method, "route": route, "headers": headers, "body": sent,
                           "query": parse_qs(urlparse(url).query)})
        cart = {"items": [{"key": "k1", "id": 11}], "payment_methods": self.methods}
        if (method, route) == ("GET", "/wc/store/v1/products"):
            return self._answer(200, self.products)
        if (method, route) == ("GET", "/wc/store/v1/cart"):
            return self._answer(200, {"items": []}, {"cart-token": self.token, "nonce": "n1"} if self.token else {})
        if (method, route) == ("POST", "/wc/store/v1/cart/add-item"):
            return self._answer(self.add_status, cart if self.add_status < 400 else {"code": "woocommerce_rest_cart"})
        if (method, route) == ("POST", "/wc/store/v1/cart/remove-item"):
            return self._answer(200, {"items": []})
        return self._answer(404, {"code": "rest_no_route"})

    @staticmethod
    def _answer(status, value, headers=None):
        return {"status": status, "headers": headers or {}, "body": json.dumps(value)}


def site(routes=None):
    return wp.WordPressSite(SITE, "agentes", "abcd efgh", FakeWP(routes or {}))


def daily(fake_pages=None, store=None, history=None, authenticated=False, routes=None):
    return wpc.run_daily(site(routes), {} if history is None else history, fetch=fake_pages or pages(),
                         request=store or FakeStore(), resolve=PUBLIC, authenticated=authenticated)


# ── 1. writes nothing ───────────────────────────────────────────────────────

def test_a_healthy_shop_passes_every_critical_point():
    result = daily()
    assert result["failed"] == []
    assert result["forms"]["status"] == "pass" and result["forms"]["found"][0]["plugin"] == "contact-form-7"
    assert result["orders"]["status"] == "pass" and result["orders"]["payment_methods"] == ["bacs", "stripe"]
    assert result["orders"]["cart_url"] == SITE + "/carrito/"
    assert result["key_links"]["status"] == "pass"
    assert result["key_pages"]["contact"]["url"] == SITE + "/contacto/"
    assert result["key_pages"]["shop"]["url"] == SITE + "/tienda/"


def test_public_pages_are_only_read_and_no_form_is_submitted():
    fake_pages = pages()
    daily(fake_pages)
    assert {method for method, _url in fake_pages.calls} <= {"GET", "HEAD"}
    assert not any("/feedback" in url and not url.endswith("/schema") for _m, url in fake_pages.calls)


def test_the_order_check_never_checks_out_and_sends_no_personal_data():
    store = FakeStore()
    result = daily(store=store)
    assert result["orders"]["order_placed"] is False
    posts = [c for c in store.calls if c["method"] == "POST"]
    assert [c["route"] for c in posts] == ["/wc/store/v1/cart/add-item", "/wc/store/v1/cart/remove-item"]
    assert posts[0]["body"] == {"id": 11, "quantity": 1} and posts[1]["body"] == {"key": "k1"}
    assert all(c["headers"]["Cart-Token"] == "tok-1" for c in posts), "only our own throwaway session"
    assert not any("checkout" in c["route"] for c in store.calls)
    assert not any("Authorization" in c["headers"] for c in store.calls), "the Store API is public"


def test_a_store_request_to_a_private_address_is_never_made():
    seen = []

    def transport(method, url, headers, body):
        seen.append(url)
        return 200, {}, b"{}"

    request = wpc.make_request(transport, site_url=SITE, resolve=resolver({"tienda.example": "10.0.0.5"}))
    res = request("POST", SITE + "/wp-json/wc/store/v1/cart/add-item", {}, b"{}")
    assert res["status"] == 0 and res["error"].startswith("blocked") and seen == []


# ── 2. forms ────────────────────────────────────────────────────────────────

def test_a_deleted_cf7_form_fails():
    gone = (404, json.dumps({"code": "wpcf7_not_found", "message": "not found"}))
    result = daily(pages(**{SITE + "/wp-json/contact-form-7/v1/contact-forms/42/feedback/schema": gone}))
    form = result["forms"]["found"][0]
    assert result["forms"]["status"] == "fail" and form["reason"] == "form_deleted"


def test_an_older_cf7_without_the_schema_route_still_passes():
    older = (404, json.dumps({"code": "rest_no_route"}))
    result = daily(pages(**{SITE + "/wp-json/contact-form-7/v1/contact-forms/42/feedback/schema": older}))
    assert result["forms"]["status"] == "pass"


def test_cf7_fails_when_its_rest_route_is_blocked():
    blocked = {**INDEX, "routes": {"/": {}}}
    result = daily(pages(**{SITE + "/wp-json/": json.dumps(blocked)}))
    assert result["forms"]["found"][0]["reason"] == "rest_blocked"


@pytest.mark.parametrize(("ajax", "status"), [((400, "0"), "pass"), ((403, "Forbidden"), "fail"),
                                               ((500, ""), "fail")])
def test_an_ajax_form_needs_admin_ajax_to_answer(ajax, status):
    form = '<form class="wpforms-form wpforms-ajax-form" data-formid="9" method="post"></form>'
    result = daily(pages(**{SITE + "/contacto/": f"<html>{form}</html>", SITE + "/wp-admin/admin-ajax.php": ajax}))
    assert result["forms"]["found"][0]["plugin"] == "wpforms"
    assert result["forms"]["status"] == status


@pytest.mark.parametrize(("markup", "plugin"), [
    ('<form id="gform_3" method="post" action="/contacto/"></form>', "gravity-forms"),
    ('<form class="elementor-form" method="post"></form>', "elementor"),
    ('<form class="frm-fluent-form" method="post"></form>', "fluent-forms"),
    ('<div class="wp-block-jetpack-contact-form"><form class="contact-form commentsblock" method="post"></form></div>',
     "jetpack"),
    ('<form method="post" action="/enviar/"><input type="email"><textarea></textarea></form>', "other"),
    ('<div class="nf-form-cont"></div>', "ninja-forms"),
])
def test_each_form_builder_is_recognised(markup, plugin):
    result = daily(pages(**{SITE + "/contacto/": f"<html>{markup}</html>", SITE + "/enviar/": "ok"}))
    assert [f["plugin"] for f in result["forms"]["found"]] == [plugin]
    assert result["forms"]["status"] == "pass"


def test_a_search_or_comment_form_is_not_a_contact_form():
    forms = ('<form id="commentform" method="post"><input type="email"><textarea></textarea></form>'
             '<form role="search" class="search-form"></form>')
    result = daily(pages(**{SITE + "/contacto/": f"<html>{forms}</html>"}))
    assert result["forms"] == {**result["forms"], "status": "not_found", "found": []}


def test_a_form_that_disappears_is_reported_once():
    history = {}
    daily(history=history)
    gone = daily(pages(**{SITE + "/contacto/": "<html>sin formulario</html>"}), history=history)
    assert gone["forms"]["status"] == "fail"
    assert gone["forms"]["missing"] == [{"page": "contact", "page_url": SITE + "/contacto/",
                                         "form": "contact-form-7:42"}]
    again = daily(pages(**{SITE + "/contacto/": "<html>sin formulario</html>"}), history=history)
    assert again["forms"]["status"] == "not_found" and again["forms"]["missing"] == []


# ── 3. orders ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("store", "status", "reason"), [
    (FakeStore(methods=()), "fail", "no_payment_method"),
    (FakeStore(add_status=400), "fail", "add_to_cart_failed"),
    (FakeStore(products=[]), "skipped", "nothing_purchasable"),
    (FakeStore(products=[{"id": 3, "type": "simple", "is_purchasable": True, "is_in_stock": False}]),
     "skipped", "nothing_purchasable"),
    (FakeStore(token=None), "unknown", "no_cart_token"),
])
def test_each_way_the_order_path_fails_or_does_not_apply(store, status, reason):
    result = daily(store=store)["orders"]
    assert (result["status"], result["reason"]) == (status, reason)


def test_a_variable_product_is_added_by_its_first_variation():
    store = FakeStore(products=[{"id": 20, "type": "variable", "is_purchasable": True, "is_in_stock": True,
                                 "variations": [{"id": 21, "attributes": []}]}])
    daily(store=store)
    assert next(c for c in store.calls if c["method"] == "POST")["body"] == {"id": 21, "quantity": 1}


@pytest.mark.parametrize(("page", "reason"), [("/carrito/", "cart_page_down"), ("/checkout/", "checkout_page_down")])
def test_a_cart_or_checkout_page_that_does_not_answer_fails(page, reason):
    extra = {SITE + page: (500, "")}
    if page == "/checkout/":
        extra[SITE + "/finalizar-compra/"] = (404, "")
    result = daily(pages(**extra))["orders"]
    assert (result["status"], result["reason"]) == ("fail", reason)


def test_a_site_without_woocommerce_skips_the_order_check():
    index = {**INDEX, "namespaces": ["wp/v2"]}
    store = FakeStore()
    result = daily(pages(**{SITE + "/wp-json/": json.dumps(index)}), store=store)
    assert result["orders"]["status"] == "skipped" and store.calls == []


def test_woocommerce_settings_name_the_pages_when_the_user_may_read_them():
    routes = {("GET", "/wc/v3/settings/products"): [{"id": "woocommerce_shop_page_id", "value": "5"}],
              ("GET", "/wc/v3/settings/advanced"): [{"id": "woocommerce_cart_page_id", "value": "6"},
                                                    {"id": "woocommerce_checkout_page_id", "value": "8"}],
              ("GET", "/wp/v2/pages/5"): {"link": SITE + "/catalogo/"},
              ("GET", "/wp/v2/pages/6"): {"link": SITE + "/mi-cesta/"},
              ("GET", "/wp/v2/pages/8"): {"link": SITE + "/pagar/"},
              ("GET", "/wp/v2/users/me"): ADMIN}
    fake_pages = pages(**{SITE + "/catalogo/": SHOP, SITE + "/mi-cesta/": "c", SITE + "/pagar/": "p"})
    result = daily(fake_pages, routes=routes, authenticated=True)
    assert result["key_pages"]["shop"]["url"] == SITE + "/catalogo/"
    assert (result["orders"]["cart_url"], result["orders"]["checkout_url"]) == (SITE + "/mi-cesta/", SITE + "/pagar/")


# ── 4. buttons and links ────────────────────────────────────────────────────

def test_a_dead_internal_link_or_button_on_a_key_page_fails():
    result = daily(pages(**{SITE + "/sobre-nosotros/": (404, ""), "https://reservas.example/cita": (404, "")}))
    broken = {b["url"]: b for b in result["key_links"]["broken"]}
    assert result["key_links"]["status"] == "fail"
    assert broken[SITE + "/sobre-nosotros/"]["found_on"] == ["home"]
    assert broken["https://reservas.example/cita"]["button"] is True
    assert broken["https://reservas.example/cita"]["text"] == "Pide cita"


def test_another_sites_bot_wall_is_not_a_dead_button():
    result = daily(pages(**{"https://reservas.example/cita": (403, "")}))
    assert result["key_links"]["status"] == "pass"


def test_a_plain_link_to_another_site_is_not_probed():
    home = HOME.replace("</body>", '<a href="https://otro.example/x">otro</a></body>')
    fake_pages = pages(**{SITE + "/": home})
    daily(fake_pages)
    assert not any(url.startswith("https://otro.example") for _m, url in fake_pages.calls)


@pytest.mark.parametrize(("href", "kind"), [
    ("tel:", "tel"), ("tel:123", "tel"), ("tel:llámanos", "tel"),
    ("mailto:hola@", "mailto"), ("mailto:?subject=hola", "mailto"),
    ("https://wa.me/", "whatsapp"), ("https://api.whatsapp.com/send?phone=12", "whatsapp"),
])
def test_a_malformed_contact_link_fails(href, kind):
    home = HOME.replace("</body>", f'<a href="{href}">contacto</a></body>')
    result = daily(pages(**{SITE + "/": home}))
    assert [(m["kind"], m["href"]) for m in result["key_links"]["malformed"]] == [(kind, href)]


@pytest.mark.parametrize("href", ["https://wa.me/message/ABCDEF", "https://chat.whatsapp.com/Grupo",
                                  "https://api.whatsapp.com/send?phone=34600000000&text=hola",
                                  "whatsapp://send?phone=+34600000000", "mailto:a@b.example,c@d.example",
                                  "tel:(+34) 600-000-000"])
def test_wellformed_contact_links_pass(href):
    home = HOME.replace("</body>", f'<a href="{href}">contacto</a></body>')
    assert daily(pages(**{SITE + "/": home}))["key_links"]["malformed"] == []


def test_link_probes_are_capped(monkeypatch):
    monkeypatch.setattr(wpc, "KEY_LINK_CAP", 2)
    result = daily()
    assert result["key_links"]["capped"] is True


# ── 5. what the customer reads ──────────────────────────────────────────────

def test_the_customer_reads_each_failure_in_spanish():
    gone = (404, json.dumps({"code": "wpcf7_not_found"}))
    result = daily(pages(**{SITE + "/wp-json/contact-form-7/v1/contact-forms/42/feedback/schema": gone,
                            SITE + "/": HOME.replace("</body>", '<a href="tel:12">x</a></body>')}),
                   store=FakeStore(methods=()))
    found = wpc.findings(result)
    assert found["checks"] == {"forms": "fail", "orders": "fail", "key_links": "fail"}
    text = "\n".join(found["critical"])
    assert "El formulario de contacto de la página de contacto no puede enviar mensajes" in text
    assert "ninguna forma de pago activa" in text
    assert "El enlace de teléfono «tel:12» de la portada no es un número que se pueda marcar." in text


def test_the_customer_is_told_nothing_was_submitted_or_ordered():
    ok = "\n".join(wpc.findings(daily())["ok"])
    assert "no enviamos mensajes de prueba" in ok and "No se ha hecho ningún pedido" in ok
