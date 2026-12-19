"""The Chat Assistant's business rules questionnaire (hermes_cli/bl_connect/rules.py).

The page is public, so its signed link is the whole boundary: a connect link, a domain token and
an expired rules token open nothing. WordPress answers go to Hermes's own store
(``bl_business_rules``); bl-site answers go to the site's panel through its API, which is the
source of truth there. The panel API is faked; the state files are real.
"""

import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_business_rules
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, flow, order_link, rules

SECRET = "connect-secret-test"
WP = "https://tienda.example"
SITE = "https://s-ab12cd.sites.biglobster.top"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "http://testserver")
    rental._save_state(rental.ORDERS_FILENAME, {
        "ord_wp": {"status": "provisioned", "result": {
            "site_url": WP, "profile": "bl-wp", "platform": "wordpress"}},
        "ord_bl": {"status": "provisioned", "result": {
            "site_launch": True, "site_url": SITE, "profile": "bl-tienda", "panel_password": "panel-pw"}},
        "ord_nochat": {"status": "provisioned", "result": {
            "site_url": WP, "profile": "bl-sin-chat", "platform": "wordpress"}},
    })
    rental._save_state(chat.CHAT_FILENAME, {"chats": {
        "ord_wp": {"status": "live", "platform": "wordpress"},
        "ord_bl": {"status": "live", "platform": "bl-site"},
    }})
    return tmp_path


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(rules.router)
    app.include_router(domain.router)
    return TestClient(app, follow_redirects=False)


def _link(order_id="ord_wp", lang="es"):
    return order_link.mint_rules(order_id, lang, int(time.time()) + 3600)


def _back(answer):
    assert answer.status_code == 303
    return parse_qs(urlparse(answer.headers["location"]).query)


# ── the link ────────────────────────────────────────────────────────────────

def test_the_rules_link_is_its_own_credential_and_never_a_connect_or_domain_one(home):
    token = _link()
    assert order_link.verify_rules(token)["order_id"] == "ord_wp"
    assert order_link.verify(token) is None and order_link.verify_domain(token) is None
    connect = order_link.mint({"order_id": "ord_wp", "lang": "es", "exp": int(time.time()) + 3600,
                               "slug": "bl-wp", "client_name": "Tienda", "agents": []})
    assert order_link.verify_rules(connect) is None
    assert order_link.verify_rules(order_link.mint_domain("ord_wp", "es", int(time.time()) + 3600)) is None
    assert order_link.verify_rules(order_link.mint_rules("ord_wp", "es", int(time.time()) - 1)) is None
    link = rules.link_for("ord_wp")
    assert link and link.startswith("http://testserver/conectar/reglas?o=")


def test_without_the_secret_there_is_no_link_and_no_page(client, home, monkeypatch):
    token = _link()
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    assert rules.link_for("ord_wp") is None
    assert client.get("/conectar/reglas", params={"o": token}).status_code == 403
    assert client.post("/conectar/reglas", data={"o": token, "sells": "x"}).status_code == 403
    assert bl_business_rules.load("bl-wp") is None


# ── the boundary ────────────────────────────────────────────────────────────

def test_only_a_genuine_unexpired_rules_token_opens_the_page(client):
    token = _link()
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    connect = order_link.mint({"order_id": "ord_wp", "lang": "es", "exp": int(time.time()) + 3600,
                               "slug": "bl-wp", "client_name": "Tienda", "agents": []})
    domain_token = order_link.mint_domain("ord_wp", "es", int(time.time()) + 3600)
    expired = order_link.mint_rules("ord_wp", "es", int(time.time()) - 1)
    for bad in ("", "no-es-un-token", tampered, connect, domain_token, expired):
        assert client.get("/conectar/reglas", params={"o": bad}).status_code == 403
        assert client.post("/conectar/reglas", data={"o": bad, "sells": "x"}).status_code == 403
    assert client.get("/conectar/reglas").status_code == 403
    assert bl_business_rules.load("bl-wp") is None
    # a rules token never opens the domain page either
    assert client.get("/conectar/dominio", params={"o": token}).status_code == 403
    assert client.post("/conectar/dominio", data={"o": token, "domain": "tienda.es"}).status_code == 403


def test_an_order_without_a_chat_record_gets_the_unavailable_page(client):
    page = client.get("/conectar/reglas", params={"o": _link("ord_nochat")})
    assert page.status_code == 404 and "no tiene un asistente de chat que configurar" in page.text
    assert client.post("/conectar/reglas", data={"o": _link("ord_nochat"), "sells": "x"}).status_code == 404


def test_the_page_carries_the_domain_pages_security_headers(client):
    page = client.get("/conectar/reglas", params={"o": _link()})
    assert page.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert page.headers["X-Frame-Options"] == "DENY"
    answer = client.post("/conectar/reglas", data={"o": _link(), "sells": "x"})
    assert answer.headers["Cache-Control"] == "no-store" and answer.headers["X-Frame-Options"] == "DENY"


def test_a_form_over_the_cap_is_refused_and_stores_nothing(client):
    answer = client.post("/conectar/reglas", data={"o": _link(), "sells": "x", "notes": "a" * 40000})
    assert answer.status_code == 413
    assert bl_business_rules.load("bl-wp") is None


def test_an_unknown_notice_shows_nothing(client):
    page = client.get("/conectar/reglas", params={"o": _link(), "n": "bogus"}).text
    assert 'role="alert"' not in page


# ── WordPress: Hermes stores the answers ───────────────────────────────────

def test_a_wordpress_page_shows_the_empty_form_with_every_field(client):
    page = client.get("/conectar/reglas", params={"o": _link()})
    assert page.status_code == 200 and "<form" in page.text
    for field in bl_business_rules.FIELDS:
        assert f'name="{field}"' in page.text
    assert 'action="/conectar/reglas"' in page.text and "Las reglas de tu asistente" in page.text
    assert "Mi sitio → Asistente de IA" not in page.text  # WordPress has no panel note


def test_a_wordpress_save_is_stored_and_shown_prefilled_escaped(client):
    values = {"sells": "Material de oficina", "orders_how": "Solo catálogo", "payment": "Transferencia",
              "handoff": "Presupuestos", "never_promise": "Descuentos", "notes": "<script>x</script>" + "n" * 1600,
              "takes_orders": "1"}
    answer = client.post("/conectar/reglas", data={"o": _link(), **values})
    assert _back(answer) == {"o": [_link()], "n": ["saved"]}
    stored = bl_business_rules.load("bl-wp")
    assert stored["sells"] == "Material de oficina" and stored["takes_orders"] is True
    assert len(stored["notes"]) == 1500 and stored["notes"].startswith("<script>x</script>")

    page = client.get("/conectar/reglas", params={"o": _link(), "n": "saved"}).text
    assert "Material de oficina" in page and "Guardado. Tu asistente sigue estas reglas" in page
    assert 'name="takes_orders" value="1" checked' in page
    assert "&lt;script&gt;x&lt;/script&gt;" in page and "<script>" not in page


def test_a_wordpress_unchecked_checkbox_is_false_and_an_empty_form_clears(client):
    client.post("/conectar/reglas", data={"o": _link(), "sells": "Material", "takes_orders": "1"})
    assert bl_business_rules.load("bl-wp")["takes_orders"] is True
    answer = client.post("/conectar/reglas", data={"o": _link(), "sells": "Material"})  # box absent
    assert _back(answer)["n"] == ["saved"]
    assert bl_business_rules.load("bl-wp")["takes_orders"] is False
    assert 'name="takes_orders" value="1" checked' not in client.get("/conectar/reglas", params={"o": _link()}).text

    assert _back(client.post("/conectar/reglas", data={"o": _link()}))["n"] == ["saved"]
    assert bl_business_rules.load("bl-wp") is None


# ── bl-site: the site's panel is the source of truth ───────────────────────

def test_a_bl_site_save_goes_through_its_panel_and_stores_nothing_in_hermes(client, monkeypatch):
    calls = []
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: ("panel-token", ""))

    def panel(method, url, body=None, headers=None, **kw):
        calls.append((method, url, body, headers))
        if url.endswith("/api/site/status"):
            return 200, {"version": "1.43.0"}
        if url.endswith("/api/site/texts"):
            return 200, {"success": True}
        return 404, {}
    monkeypatch.setattr(domain, "_json_call", panel)
    answer = client.post("/conectar/reglas", data={"o": _link("ord_bl"), "sells": "Material", "takes_orders": "1",
                                                   "orders_how": "Catálogo", "notes": "Notas"})
    assert _back(answer)["n"] == ["saved"]
    texts = [c for c in calls if c[1].endswith("/api/site/texts")]
    assert len(texts) == 1 and texts[0][0] == "POST" and texts[0][3] == {"Authorization": "Bearer panel-token"}
    assert texts[0][2]["rules_takes_orders"] == "1" and texts[0][2]["rules_sells"] == "Material"
    assert texts[0][2]["rules_notes"] == "Notas"
    assert set(texts[0][2]) == {f"rules_{f}" for f in bl_business_rules.TEXT_FIELDS} | {"rules_takes_orders"}
    assert bl_business_rules.load("bl-tienda") is None  # the site is the source of truth

    client.post("/conectar/reglas", data={"o": _link("ord_bl"), "sells": "Material"})  # box unchecked
    assert [c for c in calls if c[1].endswith("/api/site/texts")][-1][2]["rules_takes_orders"] == "0"


def test_a_bl_site_page_is_prefilled_from_its_config_with_the_panel_hint(client, monkeypatch):
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: ("panel-token", ""))
    monkeypatch.setattr(domain, "_json_call", lambda method, url, body=None, headers=None, **kw: (
        (200, {"rules_sells": "Material", "rules_takes_orders": "1", "rules_notes": "Lo que sea"})
        if url.endswith("/api/site/config") else (404, {})))
    page = client.get("/conectar/reglas", params={"o": _link("ord_bl")}).text
    assert "Material" in page and "Lo que sea" in page
    assert 'name="takes_orders" value="1" checked' in page
    assert "También puedes cambiarlas en tu panel: Mi sitio → Asistente de IA." in page
    assert "No hemos podido leer las reglas" not in page


def test_a_bl_site_whose_rules_cannot_be_read_shows_the_unread_notice(client, monkeypatch):
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: (None, "panel login answered 403"))
    page = client.get("/conectar/reglas", params={"o": _link("ord_bl")}).text
    assert "No hemos podido leer las reglas que ya tienes en tu web" in page and 'name="sells"' in page


def test_an_old_bl_site_gets_site_old_and_the_ceo_hears_once_per_submit(client, monkeypatch):
    notices = []
    monkeypatch.setattr(rental, "_notify_ceo", notices.append)
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: ("panel-token", ""))
    monkeypatch.setattr(domain, "_json_call", lambda method, url, body=None, headers=None, **kw: (
        (200, {"version": "1.42.0"}) if url.endswith("/api/site/status") else (404, {})))
    answer = client.post("/conectar/reglas", data={"o": _link("ord_bl"), "sells": "Material"})
    assert _back(answer)["n"] == ["site_old"]
    assert len(notices) == 1 and "1.42.0" in notices[0] and "ord_bl" in notices[0] and "bl-tienda" in notices[0]
    assert "Material" not in notices[0]  # the CEO notice carries no rule text
    assert bl_business_rules.load("bl-tienda") is None
    page = client.get("/conectar/reglas", params={"o": _link("ord_bl"), "n": "site_old"}).text
    assert "Tu web necesita una actualización para guardar las reglas" in page


def test_a_refused_bl_site_save_gets_failed_and_the_ceo_hears_once(client, monkeypatch):
    notices = []
    monkeypatch.setattr(rental, "_notify_ceo", notices.append)
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: ("panel-token", ""))
    monkeypatch.setattr(domain, "_json_call", lambda method, url, body=None, headers=None, **kw: (
        (200, {"version": "1.43.0"}) if url.endswith("/api/site/status")
        else (500, {"success": False}) if url.endswith("/api/site/texts") else (404, {})))
    answer = client.post("/conectar/reglas", data={"o": _link("ord_bl"), "sells": "Material"})
    assert _back(answer)["n"] == ["failed"]
    assert len(notices) == 1 and "answered 500" in notices[0] and "Material" not in notices[0]
    page = client.get("/conectar/reglas", params={"o": _link("ord_bl"), "n": "failed"}).text
    assert "No hemos podido guardar las reglas en tu web" in page


def test_a_refused_panel_login_for_a_bl_site_save_gets_failed(client, monkeypatch):
    notices = []
    monkeypatch.setattr(rental, "_notify_ceo", notices.append)
    monkeypatch.setattr(chat, "_panel_token", lambda rec, url, pw: (None, "panel login at x answered 401"))
    answer = client.post("/conectar/reglas", data={"o": _link("ord_bl"), "sells": "Material"})
    assert _back(answer)["n"] == ["failed"] and len(notices) == 1 and "answered 401" in notices[0]


# ── the done page's card ────────────────────────────────────────────────────

def test_done_html_is_nothing_without_a_link_and_escapes_the_link():
    assert rules.done_html(None, "es") == ""
    link = "https://x.test/conectar/reglas?o=a&b=<c>"
    html = rules.done_html(link, "en")
    assert "https://x.test/conectar/reglas?o=a&amp;b=&lt;c&gt;" in html
    assert "Write the rules" in html and 'class="button"' in html and 'class="card"' in html
    html_es = rules.done_html("http://testserver/conectar/reglas?o=t", "es")
    assert "Último paso: las reglas de tu asistente" in html_es and "Escribir las reglas" in html_es
