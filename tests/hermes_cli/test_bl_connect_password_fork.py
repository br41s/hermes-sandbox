"""A new panel password from the welcome e-mail (hermes_cli/bl_connect/password.py).

The page is public, so its two signed links are the whole boundary: the welcome e-mail's link can
only mail the second one to the order's own address, and only that second one, once and within an
hour, sets a password. The site and the profile change together or not at all. The site's panel API
and the mail are faked; the state files and the profile ``.env`` are real.
"""

import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, flow, order_link, password, routes, site_launch

SECRET = "connect-secret-test"
SITE = "https://s-ab12cd.sites.biglobster.top"
NEW = "una-contraseña-nueva"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "http://testserver")
    rental._save_state(rental.ORDERS_FILENAME, {
        "ord_bl": {"status": "provisioned", "result": {
            "site_launch": True, "site_url": SITE, "profile": "bl-tienda", "panel_password": "la-de-antes-123"}},
        "ord_wp": {"status": "provisioned", "result": {
            "site_url": "https://tienda.example", "profile": "bl-wp", "platform": "wordpress"}},
        "ord_rental": {"status": "provisioned", "result": {
            "site_url": "https://otra.example", "profile": "bl-otra", "platform": "bl-site", "panel_password": "x"}},
    })
    profile = tmp_path / "profiles" / "bl-tienda"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("BL_SITE_PANEL_PASSWORD=la-de-antes-123\nMAINT_REPORT_EMAIL=cliente@tienda.es\n")
    monkeypatch.setattr("hermes_cli.profiles.get_profile_dir", lambda name: tmp_path / "profiles" / name)
    return tmp_path


@pytest.fixture
def mails(monkeypatch):
    sent = []

    def fake(email, lang, link):
        sent.append({"to": email, "lang": lang, "link": link})
        return {"sent": True, "to": email}

    monkeypatch.setattr(password, "_mail", fake)
    return sent


@pytest.fixture
def ceo(monkeypatch):
    notes = []
    monkeypatch.setattr(rental, "_notify_ceo", notes.append)
    return notes


@pytest.fixture
def site(monkeypatch):
    """The site's panel: a login that accepts the current password and the password endpoint."""
    state = {"password": "la-de-antes-123", "answer": 200, "calls": []}

    def token(rec, url, fallback):
        pw = domain._profile_env(rec["profile"]).get("BL_SITE_PANEL_PASSWORD") or fallback
        return ("panel-token", "") if pw == state["password"] else (None, f"panel login at {url} answered 401")

    def call(method, url, body=None, headers=None, **kw):
        state["calls"].append((method, url, body))
        if url.endswith("/api/auth/password") and headers == {"Authorization": "Bearer panel-token"}:
            if state["answer"] == 200:
                state["password"] = body["password"]
            return state["answer"], {"success": True} if state["answer"] == 200 else {}
        return 404, {}

    monkeypatch.setattr(chat, "_panel_token", token)
    monkeypatch.setattr(domain, "_json_call", call)
    return state


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(password.router)
    return TestClient(app, follow_redirects=False)


def _request(order_id="ord_bl", lang="es", exp=None):
    return order_link.mint_password(order_id, lang, exp or int(time.time()) + 3600)


def _set(order_id="ord_bl", lang="es", iat=None, exp=None):
    now = time.time() if iat is None else iat
    return order_link.mint_password_set(order_id, lang, now, exp or int(now) + 3600)


def _profile_password(home):
    return domain._profile_env("bl-tienda").get("BL_SITE_PANEL_PASSWORD")


# ── the links ───────────────────────────────────────────────────────────────

def test_each_password_link_is_its_own_credential(home):
    request, set_ = _request(), _set()
    assert order_link.verify_password(request)["order_id"] == "ord_bl"
    assert order_link.verify_password_set(set_)["order_id"] == "ord_bl"
    assert order_link.verify_password(set_) is None and order_link.verify_password_set(request) is None
    for other in (order_link.mint_domain("ord_bl", "es", int(time.time()) + 3600),
                  order_link.mint_rules("ord_bl", "es", int(time.time()) + 3600)):
        assert order_link.verify_password(other) is None and order_link.verify_password_set(other) is None
    assert order_link.verify(request) is None and order_link.verify_domain(request) is None
    assert order_link.verify_rules(set_) is None
    assert order_link.verify_password(_request(exp=int(time.time()) - 1)) is None
    assert order_link.verify_password_set(_set(exp=int(time.time()) - 1)) is None
    assert password.link_for("ord_bl").startswith("http://testserver/conectar/contrasena?o=")


def test_the_minimum_length_is_the_first_steps():
    assert (password.PASSWORD_MIN, password.PASSWORD_MAX) == (routes.PASSWORD_MIN, routes.PASSWORD_MAX)


def test_without_the_secret_there_is_no_link_and_no_page(client, monkeypatch, mails, site):
    request, set_ = _request(), _set()
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    assert password.link_for("ord_bl") is None
    assert client.get("/conectar/contrasena", params={"o": request}).status_code == 403
    assert client.post("/conectar/contrasena", data={"o": request}).status_code == 403
    assert client.post("/conectar/contrasena", data={"r": set_, "password": NEW, "password2": NEW}).status_code == 403
    assert mails == [] and site["calls"] == []


def test_only_genuine_tokens_open_anything(client, mails, site):
    request = _request()
    tampered = request[:-1] + ("A" if request[-1] != "A" else "B")
    for bad in ("", "no-es-un-token", tampered, _set(), order_link.mint_rules("ord_bl", "es", int(time.time()) + 60)):
        assert client.get("/conectar/contrasena", params={"o": bad}).status_code == 403
        assert client.post("/conectar/contrasena", data={"o": bad}).status_code == 403
    for bad in ("", tampered, request):
        assert client.post("/conectar/contrasena", data={"r": bad, "password": NEW, "password2": NEW}).status_code == 403
    assert client.get("/conectar/contrasena").status_code == 403
    assert mails == [] and site["calls"] == []


def test_only_a_site_launch_order_has_a_password_page(client, mails, site):
    for order_id in ("ord_wp", "ord_rental", "ord_nada"):
        assert client.get("/conectar/contrasena", params={"o": _request(order_id)}).status_code == 404
        assert client.post("/conectar/contrasena", data={"o": _request(order_id)}).status_code == 404
        answer = client.post("/conectar/contrasena", data={"r": _set(order_id), "password": NEW, "password2": NEW})
        assert answer.status_code == 404
    assert mails == [] and site["calls"] == []


# ── step 1: the e-mailed link ───────────────────────────────────────────────

def test_the_button_mails_the_set_link_to_the_orders_own_address_never_the_page(client, mails, site):
    page = client.get("/conectar/contrasena", params={"o": _request()})
    assert page.status_code == 200 and "Enviarme el enlace" in page.text
    assert page.headers["Cache-Control"] == "no-store" and page.headers["X-Frame-Options"] == "DENY"
    answer = client.post("/conectar/contrasena", data={"o": _request(), "to": "atacante@example.com"})
    assert answer.status_code == 200 and "Mira tu email" in answer.text
    assert len(mails) == 1 and mails[0]["to"] == "cliente@tienda.es" and mails[0]["lang"] == "es"
    assert mails[0]["link"].startswith("http://testserver/conectar/contrasena?r=")
    assert "?r=" not in answer.text and mails[0]["link"] not in answer.text
    assert site["calls"] == []  # asking for a link changes nothing


def test_a_second_request_within_ten_minutes_mails_nothing_but_says_the_same(client, mails, site):
    first = client.post("/conectar/contrasena", data={"o": _request()})
    second = client.post("/conectar/contrasena", data={"o": _request()})
    assert first.text == second.text and len(mails) == 1
    state = rental._load_state(password.PASSWORD_FILENAME)
    state["orders"]["ord_bl"]["sent_at"] -= password.SEND_EVERY
    rental._save_state(password.PASSWORD_FILENAME, state)
    client.post("/conectar/contrasena", data={"o": _request()})
    assert len(mails) == 2


def test_a_mail_that_does_not_leave_tells_the_ceo_and_not_the_visitor(client, monkeypatch, ceo):
    monkeypatch.setattr(password, "_mail", lambda email, lang, link: {"sent": False, "error": "smtp_error"})
    answer = client.post("/conectar/contrasena", data={"o": _request(lang="en")})
    assert answer.status_code == 200 and "Check your e-mail" in answer.text
    assert len(ceo) == 1 and "ord_bl" in ceo[0] and "smtp_error" in ceo[0]


# ── step 2: the new password ────────────────────────────────────────────────

def test_the_set_link_changes_the_site_and_the_profile_together(client, home, site, ceo):
    token = _set()
    page = client.get("/conectar/contrasena", params={"r": token})
    assert page.status_code == 200 and 'name="password2"' in page.text and 'autocomplete="new-password"' in page.text
    answer = client.post("/conectar/contrasena", data={"r": token, "password": NEW, "password2": NEW})
    assert answer.status_code == 200 and "Contraseña cambiada" in answer.text
    assert f"{SITE}/panel" in answer.text
    assert site["password"] == NEW and _profile_password(home) == NEW
    assert rental._load_state(rental.ORDERS_FILENAME)["ord_bl"]["result"]["panel_password"] == NEW
    assert domain._profile_env("bl-tienda")["MAINT_REPORT_EMAIL"] == "cliente@tienda.es"  # the rest of the .env kept
    assert ceo == [] and NEW not in answer.text


def test_the_set_link_works_once(client, home, site):
    token = _set()
    assert client.post("/conectar/contrasena", data={"r": token, "password": NEW, "password2": NEW}).status_code == 200
    again = client.post("/conectar/contrasena", data={"r": token, "password": "otra-mas-larga", "password2": "otra-mas-larga"})
    assert again.status_code == 403 and "Este enlace ya no sirve" in again.text
    assert client.get("/conectar/contrasena", params={"r": token}).status_code == 403
    assert site["password"] == NEW and _profile_password(home) == NEW
    # a link minted after the change still works
    later = _set(iat=time.time() + 1)
    assert client.post("/conectar/contrasena", data={"r": later, "password": "otra-mas-larga",
                                                     "password2": "otra-mas-larga"}).status_code == 200


@pytest.mark.parametrize(("first", "second", "problem"), [
    ("corta", "corta", "al menos 10 caracteres"),
    ("          ", "          ", "al menos 10 caracteres"),
    ("x" * 201, "x" * 201, "demasiado larga"),
    (NEW, NEW + "!", "no coinciden"),
])
def test_a_bad_password_changes_nothing_and_keeps_the_link(client, home, site, first, second, problem):
    token = _set()
    answer = client.post("/conectar/contrasena", data={"r": token, "password": first, "password2": second})
    assert answer.status_code == 400 and problem in answer.text and 'name="password"' in answer.text
    assert site["calls"] == [] and _profile_password(home) == "la-de-antes-123"
    assert client.get("/conectar/contrasena", params={"r": token}).status_code == 200


def test_an_old_site_changes_nothing_and_the_ceo_hears_without_the_password(client, home, site, ceo):
    site["answer"] = 404
    answer = client.post("/conectar/contrasena", data={"r": _set(), "password": NEW, "password2": NEW})
    assert answer.status_code == 502 and "necesita una actualización" in answer.text
    assert _profile_password(home) == "la-de-antes-123" and site["password"] == "la-de-antes-123"
    assert len(ceo) == 1 and "old_site" in ceo[0] and "bl-tienda" in ceo[0] and NEW not in ceo[0]


def test_a_refused_login_changes_nothing(client, home, site, ceo):
    site["password"] = "otra-que-no-es"
    answer = client.post("/conectar/contrasena", data={"r": _set(), "password": NEW, "password2": NEW})
    assert answer.status_code == 502 and "sigue sirviendo" in answer.text
    assert _profile_password(home) == "la-de-antes-123" and len(ceo) == 1 and "401" in ceo[0]


def test_a_failed_profile_write_puts_the_old_password_back_on_the_site(client, home, site, ceo, monkeypatch):
    def refuse(profile, key, value):
        raise ValueError("refused")

    monkeypatch.setattr(domain, "write_profile_env", refuse)
    token = _set()
    answer = client.post("/conectar/contrasena", data={"r": token, "password": NEW, "password2": NEW})
    assert answer.status_code == 502
    assert site["password"] == "la-de-antes-123" and _profile_password(home) == "la-de-antes-123"
    assert [body["password"] for _m, url, body in site["calls"] if url.endswith("/api/auth/password")] == \
        [NEW, "la-de-antes-123"]
    assert len(ceo) == 1 and "put back on the site" in ceo[0]
    assert NEW not in ceo[0] and "la-de-antes-123" not in ceo[0]
    assert client.get("/conectar/contrasena", params={"r": token}).status_code == 200  # not used up


def test_a_password_from_the_sites_environment_is_reported(client, home, site, ceo):
    site["answer"] = 409
    answer = client.post("/conectar/contrasena", data={"r": _set(), "password": NEW, "password2": NEW})
    assert answer.status_code == 502 and len(ceo) == 1 and "password_from_env" in ceo[0]
    assert _profile_password(home) == "la-de-antes-123"


# ── the welcome e-mail ──────────────────────────────────────────────────────

def test_the_welcome_email_carries_the_password_link(home, monkeypatch):
    sent = []
    monkeypatch.setattr(site_launch.maintenance_mail, "send",
                        lambda to, subject, body: sent.append(body) or {"sent": True, "to": to})
    order = {"order_id": "ord_bl", "client_name": "Tienda", "lang": "es", "agents": ["site-setup"]}
    payload = {"site_url": SITE, "panel_url": f"{SITE}/panel", "panel_password": "generada"}
    site_launch.send_panel_email(order, {"notify_email": "cliente@tienda.es"}, payload, chosen=True)
    assert "Si la olvidas, crea una nueva aquí:\nhttp://testserver/conectar/contrasena?o=" in sent[0]
    assert "responde a este correo" not in sent[0] and "generada" not in sent[0]
    token = sent[0].split("/conectar/contrasena?o=")[1].split()[0]
    assert order_link.verify_password(token.replace("%3D", "="))["order_id"] == "ord_bl"


def test_without_the_secret_the_welcome_email_keeps_the_reply_line(home, monkeypatch):
    sent = []
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    monkeypatch.setattr(site_launch.maintenance_mail, "send",
                        lambda to, subject, body: sent.append(body) or {"sent": True, "to": to})
    order = {"order_id": "ord_bl", "client_name": "Tienda", "lang": "en", "agents": ["site-setup"]}
    payload = {"site_url": SITE, "panel_url": f"{SITE}/panel", "panel_password": "generada"}
    site_launch.send_panel_email(order, {"notify_email": "cliente@tienda.es"}, payload, chosen=True)
    assert "If you forget it, reply to this e-mail." in sent[0] and "/conectar/contrasena" not in sent[0]
