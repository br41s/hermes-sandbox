"""A Site Launch panel password, shown once from the welcome e-mail (hermes_cli/bl_connect/password_link.py).

The page is public, so its signed link is the whole boundary: another kind of token opens
nothing, the GET never shows the password (mail scanners fetch every link), and the POST shows it
once. The state files are real.
"""

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import flow, order_link, password_link

SECRET = "connect-secret-test"
SITE = "https://s-ab12cd.sites.biglobster.top"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "http://testserver")
    rental._save_state(rental.ORDERS_FILENAME, {
        "ord_bl": {"status": "provisioned", "result": {
            "site_launch": True, "site_url": SITE, "panel_url": f"{SITE}/panel", "profile": "bl-tienda",
            "panel_password": "Panel<pw>&1"}},
        "ord_wp": {"status": "provisioned", "result": {"site_url": "https://tienda.example", "profile": "bl-wp"}},
    })
    return tmp_path


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(password_link.router)
    return TestClient(app, follow_redirects=False)


def _token(link):
    return link.split("?o=")[1]


def test_the_link_is_its_own_credential(home):
    link = password_link.link_for("ord_bl")
    assert link.startswith("http://testserver/conectar/contrasena?o=")
    token = _token(link)
    payload = order_link.verify_password(token)
    assert payload["order_id"] == "ord_bl" and payload["exp"] > time.time() + 6 * 86400
    assert order_link.verify(token) is None and order_link.verify_domain(token) is None
    assert order_link.verify_rules(token) is None
    assert order_link.verify_password(order_link.mint_domain("ord_bl", "es", int(time.time()) + 60)) is None
    assert _token(password_link.link_for("ord_bl")) != token  # a fresh nonce every time


def test_without_the_secret_there_is_no_link(home, monkeypatch):
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    assert password_link.link_for("ord_bl") is None


def test_the_get_shows_a_button_and_the_post_shows_the_password_once(client, home):
    token = _token(password_link.link_for("ord_bl"))
    for _ in range(2):  # a scanner's GET spends nothing
        page = client.get("/conectar/contrasena", params={"o": token})
        assert page.status_code == 200 and "Ver mi contraseña" in page.text and "Panel&lt;pw" not in page.text
        assert page.headers["cache-control"] == "no-store"
    shown = client.post("/conectar/contrasena", data={"o": token})
    assert shown.status_code == 200 and "Panel&lt;pw&gt;&amp;1" in shown.text and f"{SITE}/panel" in shown.text
    again = client.post("/conectar/contrasena", data={"o": token})
    assert again.status_code == 410 and "Panel&lt;pw" not in again.text and "ya se usó" in again.text
    assert client.get("/conectar/contrasena", params={"o": token}).status_code == 410
    state = json.loads((home / password_link.LINKS_FILENAME).read_text())
    assert "Panel" not in json.dumps(state)  # nonces only, never the password


def test_expired_forged_and_other_orders_show_nothing(client, home):
    expired = order_link.mint_password("ord_bl", "en", int(time.time()) - 1, "n1")
    page = client.post("/conectar/contrasena", data={"o": expired})
    assert page.status_code == 403 and "already been used or has expired" in page.text
    forged = order_link.mint_password("ord_bl", "es", int(time.time()) + 60, "n2", secret=b"otro")
    assert client.post("/conectar/contrasena", data={"o": forged}).status_code == 403
    domain = order_link.mint_domain("ord_bl", "es", int(time.time()) + 60)
    assert client.post("/conectar/contrasena", data={"o": domain}).status_code == 403
    wp = _token(password_link.link_for("ord_wp"))
    assert client.post("/conectar/contrasena", data={"o": wp}).status_code == 404


def test_old_spent_nonces_are_forgotten(home):
    state = {"spent": {"old": int(time.time()) - 30 * 86400, "recent": int(time.time()) - 86400}}
    password_link._spend(state, "new", int(time.time()))
    assert set(state["spent"]) == {"recent", "new"}
