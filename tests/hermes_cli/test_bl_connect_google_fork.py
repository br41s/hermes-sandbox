"""«Dar permiso con Google» (hermes_cli/bl_connect/google_access.py): two public addresses, so what
they refuse matters most. Google is faked at the HTTP call; the state files are real."""

import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import flow, google_access, order_link, search_console
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS
from tools import search_console_access as access

SITE = "https://www.tienda.example"


class Answer:
    def __init__(self, body, status=200):
        self.status_code, self.body, self.text = status, body, str(body)

    def json(self):
        return self.body


@pytest.fixture
def google(monkeypatch):
    """The account signing in: what it sees, the scope it grants, and what we sent."""
    state = {"sites": ["sc-domain:tienda.example", "https://otra.example/"], "scope": access.SCOPE, "sent": []}

    def post(url, data, timeout):
        state["sent"].append(data)
        return Answer({"access_token": "acceso", "refresh_token": "refresco", "scope": state["scope"]})

    monkeypatch.setattr(access.requests, "post", post)
    monkeypatch.setattr(access.requests, "request", lambda *a, **kw: Answer(
        {"siteEntry": [{"siteUrl": s, "permissionLevel": "siteFullUser"} for s in state["sites"]]}))
    return state


@pytest.fixture
def client(tmp_path, monkeypatch, google):
    for name, value in {"HERMES_HOME": str(tmp_path), order_link.SECRET_ENV_VAR: "s", "GSC_OAUTH_CLIENT_ID": "id",
                        flow.BASE_URL_ENV: "http://testserver", "GSC_OAUTH_CLIENT_SECRET": "SECRETO",
                        "GSC_CUSTOMER_SIGNIN": "on"}.items():
        monkeypatch.setenv(name, value)
    rental._save_state(rental.ORDERS_FILENAME, {"ord_1": {"status": "provisioned", "result": {
        "site_url": SITE, "profile": "bl-t", "platform": "wordpress"}}})
    app = FastAPI()
    app.include_router(google_access.router)
    return TestClient(app, follow_redirects=False)


def _begin(client, link):
    answer = client.get(link)
    assert answer.status_code == 303 and answer.headers["location"].startswith(access.AUTH_URL)
    return {k: v[0] for k, v in parse_qs(urlparse(answer.headers["location"]).query).items()}


def _back(client, state, **params):
    return client.get(google_access.RETURN_PATH, params={"state": state, **params})


def test_a_customer_grants_their_own_site_and_nothing_else(client, google, tmp_path):
    asked = _begin(client, google_access.link_for("ord_1"))
    assert asked["scope"] == access.SCOPE and asked["access_type"] == "offline" and "SECRETO" not in str(asked)
    page = _back(client, asked["state"], code="c")
    assert "Permiso guardado" in page.text and "refresco" not in page.text and "otra.example" not in page.text
    assert access.load(tmp_path, "tienda.example") == "refresco"
    files = list((tmp_path / "search-console" / "access").iterdir())
    assert [f.name for f in files] == ["tienda.example.json"] and files[0].stat().st_mode & 0o077 == 0
    assert google["sent"][0]["code_verifier"]


def test_the_owner_sees_which_sites_the_alert_will_read(client, tmp_path):
    page = _back(client, _begin(client, google_access.owner_link())["state"], code="c")
    assert "otra.example, tienda.example" in page.text and access.load(tmp_path, access.OWNER) == "refresco"


def test_a_second_account_is_added_and_signing_in_again_renews_it(tmp_path, monkeypatch):
    """The permission already in production is a plain owner.json: it must survive untouched."""
    accounts = {"uno": {"a.example"}, "dos": {"b.example"}, "dos-nuevo": {"b.example"}, "tres": {"c.example"}}
    broken = {}

    def reader(token):
        if token in broken:
            raise broken[token]
        return lambda method, path: {"siteEntry": [{"siteUrl": f"sc-domain:{h}"} for h in accounts[token]]}

    monkeypatch.setattr(access, "reader", reader)
    stored = lambda: {name: access.load(tmp_path, name) for name in access.owners(tmp_path)}
    access.save(tmp_path, access.OWNER, "uno")
    assert access.save_owner(tmp_path, "dos", accounts["dos"]) == {"a.example", "b.example"}
    assert stored() == {"owner": "uno", "owner-2": "dos"}
    access.save_owner(tmp_path, "dos-nuevo", accounts["dos-nuevo"])
    assert stored() == {"owner": "uno", "owner-2": "dos-nuevo"}
    broken["uno"] = access.requests.ConnectionError()
    access.save_owner(tmp_path, "tres", accounts["tres"])
    assert stored() == {"owner": "uno", "owner-2": "dos-nuevo", "owner-3": "tres"}, "unreachable is not withdrawn"
    broken["uno"] = access.AccessError("withdrawn")
    accounts["uno-otra-vez"] = {"a.example"}
    access.save_owner(tmp_path, "uno-otra-vez", accounts["uno-otra-vez"])
    assert stored() == {"owner": "uno-otra-vez", "owner-2": "dos-nuevo", "owner-3": "tres"}


@pytest.mark.parametrize(("change", "params", "says"), [
    ({"sites": ["sc-domain:otra.example"]}, {"code": "c"}, "Tu web no está en esa cuenta"),
    ({"scope": "openid"}, {"code": "c"}, "No se ha dado el permiso"),
    ({}, {"error": "access_denied"}, "No se ha dado el permiso"),
])
def test_nothing_is_kept_without_the_permission_for_that_site(client, google, tmp_path, change, params, says):
    google.update(change)
    assert says in _back(client, _begin(client, google_access.link_for("ord_1"))["state"], **params).text
    assert not (tmp_path / "search-console").exists()


def test_a_return_from_another_browser_or_with_another_token_is_refused(client, google, tmp_path):
    link = google_access.owner_link()
    state = _begin(client, link)["state"]
    client.cookies.clear()
    assert _back(client, state, code="c").status_code == 403, "no cookie: not the browser that started"
    _begin(client, link)
    start_token = parse_qs(urlparse(link).query)["o"][0]
    for forged in (start_token, state, state[:-2] + "xx", "", None):
        assert _back(client, forged, code="c").status_code == 403
    assert not google["sent"] and not (tmp_path / "search-console").exists()


def test_only_our_own_signed_links_start_a_sign_in(client):
    exp = int(time.time()) + 60
    for token in (order_link.mint_rules("ord_1", "es", exp), order_link.mint_google({"owner": True, "exp": 1}),
                  order_link.mint_google({"owner": True, "order_id": "ord_1", "exp": exp}),
                  order_link.mint_google({"exp": exp}), "x", None):
        assert client.get(google_access.PATH, params={"o": token}).status_code == 403


def test_customers_stay_off_until_the_switch_but_the_owner_does_not_need_it(client, monkeypatch):
    link = google_access.link_for("ord_1")
    monkeypatch.delenv("GSC_CUSTOMER_SIGNIN")
    assert google_access.link_for("ord_1") is None and client.get(link).status_code == 403
    _begin(client, google_access.owner_link())
    monkeypatch.delenv("GSC_OAUTH_CLIENT_SECRET")
    with pytest.raises(RuntimeError):
        google_access.owner_link()


@pytest.mark.parametrize("lang", ["es", "en"])
def test_the_done_page_offers_the_button_then_says_it_is_granted(client, tmp_path, lang):
    session = {"order": {"order_id": "ord_1"},
               "done": {"site_url": SITE, "google_link": google_access.link_for("ord_1", lang)}}
    label = {"es": "Dar permiso con Google", "en": "Give permission with Google"}[lang]
    card = search_console.card(lang, session)
    assert label in card and "/conectar/google?o=" in card and "tienda.example" in card
    access.save(tmp_path, "tienda.example", "r")
    assert label not in search_console.card(lang, session)
    session["done"]["google_link"] = None  # what link_for gives while the button is off
    assert "/conectar/google" not in search_console.card(lang, session)


def test_the_real_done_page_carries_the_button(client):
    """Through the connect page itself, which is what puts the link on the card."""
    from hermes_cli.bl_connect import router

    client.app.include_router(router)
    token = order_link.mint({"order_id": "ord_1", "slug": "bl-t", "client_name": "T", "agents": ["gap-hunter"],
                             "exp": int(time.time()) + 60})
    client.get("/conectar", params={"o": token})
    page = client.get("/conectar").text
    link = page.split('href="http://testserver/conectar/google?')[1].split('"')[0]
    _begin(client, f"/conectar/google?{link}")


def test_both_addresses_are_reachable_without_a_dashboard_login():
    assert {google_access.PATH, google_access.RETURN_PATH} <= set(PUBLIC_API_PATHS)


def test_a_withdrawn_permission_says_so_and_keeps_googles_words_out(monkeypatch):
    monkeypatch.setattr(access.requests, "post", lambda *a, **kw: Answer({"error": "invalid_grant", "x": "SECRETO"}, 400))
    with pytest.raises(access.AccessError, match="^withdrawn$"):
        access.reader("r")


@pytest.mark.parametrize("name", ["../x", "sin-punto", "owner-x", "owner/../x", "a.example/../owner", ""])
def test_a_permission_file_is_only_ever_a_host(tmp_path, name):
    with pytest.raises(ValueError):
        access.save(tmp_path, name, "r")
