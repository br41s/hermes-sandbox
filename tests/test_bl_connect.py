"""The self-serve connect page, /conectar (hermes_cli/bl_connect).

What these pin, in order of blast radius:

1. Nothing happens without a genuine, unexpired order link; the link becomes an HttpOnly
   cookie and every form needs the session's CSRF token.
2. The WordPress return is accepted only with this session's state and for the site the
   customer typed; the OpenRouter return only for a session waiting on it.
3. A paid order provisions once, records itself in the rental webhook's order file, and an
   agent WordPress cannot run is never provisioned silently.
4. The pages are public on purpose, so the dashboard gate and its eval must list them.
5. The WordPress helpers: where to approve, and a real write probe that cleans up.
"""

import hashlib
import hmac
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fork_evals.checks.dashboard_gate import EXPECTED_PUBLIC
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import flow, order_link, pages, routes, sessions
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS
from tools.site_adapters import wordpress as wp

SECRET = "test-webhook-secret"
SITE = "https://tienda.example"
ORDER = {"order_id": "ord_1", "slug": "bl-tienda", "client_name": "Tienda Ejemplo",
         "agents": ["gap-hunter"], "runs_per_week": 3}


def _token(**overrides):
    return order_link.mint({**ORDER, "exp": int(time.time()) + 3600, **overrides})


@pytest.fixture
def notes(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "http://testserver")
    sent = []
    monkeypatch.setattr(rental, "_notify_ceo", sent.append)
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "wordpress", "site_url": SITE, "authorize": f"{SITE}/wp-admin/authorize-application.php",
        "problem": None})
    monkeypatch.setattr(flow, "check_wordpress", lambda url, user, pw: ([], ["live", "draft"]))
    monkeypatch.setattr(flow, "redeem_openrouter_code", lambda code, verifier: "sk-or-v1-test" if code == "good" else None)
    return sent


@pytest.fixture
def client(notes):
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, follow_redirects=False)


def _csrf(client):
    page = client.get("/conectar").text
    return re.search(r'name="csrf" value="([^"]+)"', page).group(1)


def _open(client, **overrides):
    response = client.get("/conectar", params={"o": _token(**overrides)})
    assert response.status_code == 303 and response.headers["location"] == "/conectar"
    return response


def _to_wordpress(client, order=None):
    _open(client, **(order or {}))
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "tienda.example"})
    page = client.get("/conectar").text
    link = re.search(r'class="button" href="([^"]+)"', page).group(1).replace("&amp;", "&")
    return parse_qs(urlparse(link).query)


def _approve(client, order=None, **params):
    state = _to_wordpress(client, order)["success_url"][0].split("s=")[1]
    query = {"s": state, "site_url": SITE, "user_login": "ana", "password": "abcd efgh ijkl mnop", **params}
    return client.get("/conectar/wp", params=query)


def _to_choices(client, order=None):
    _approve(client, order)
    client.get("/conectar/openrouter", params={"code": "good"})


def _session(client):
    """The stored session behind this client's cookie."""
    return sessions.load(client.cookies.get(sessions.COOKIE))


# ── 1. The link, the cookie, the CSRF token ─────────────────────────────────

def test_order_link_round_trips_and_refuses_tampering_and_expiry(notes):
    token = _token()
    assert order_link.verify(token)["order_id"] == "ord_1"
    body, sig = token.split(".")
    assert order_link.verify(f"{body}x.{sig}") is None
    assert order_link.verify(_token(exp=int(time.time()) - 1)) is None
    assert order_link.verify(token, now=time.time() + 7200) is None


def test_order_link_is_refused_by_everyone_without_a_secret(notes, monkeypatch):
    token = _token()
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    assert order_link.verify(token) is None
    with pytest.raises(RuntimeError):
        order_link.mint({**ORDER, "exp": 1})


def test_a_webhook_signature_never_verifies_as_a_connect_token(notes):
    body = order_link._b64(json.dumps({**ORDER, "exp": int(time.time()) + 60}).encode())
    plain = order_link._b64(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest())
    assert order_link.verify(f"{body}.{plain}") is None


def test_an_invalid_link_or_no_cookie_is_a_403(client):
    assert client.get("/conectar", params={"o": "nonsense.token"}).status_code == 403
    assert client.get("/conectar").status_code == 403


def test_the_link_becomes_an_httponly_cookie_and_leaves_the_address(client):
    response = _open(client)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{sessions.COOKIE}=") and "HttpOnly" in cookie and "Path=/conectar" in cookie
    assert "samesite=lax" in cookie.lower()
    assert "Tienda Ejemplo" in client.get("/conectar").text


def test_a_form_without_the_csrf_token_changes_nothing(client, tmp_path):
    _open(client)
    for csrf in ("", "wrong", "ñandú"):
        response = client.post("/conectar", data={"csrf": csrf, "action": "site", "url": "tienda.example"})
        assert response.status_code == 400
    assert "site" not in _session(client)


def test_responses_are_uncacheable_unframeable_and_scriptless(client):
    _open(client)
    headers = client.get("/conectar").headers
    assert headers["cache-control"] == "no-store" and headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "no-referrer"
    assert "script-src" not in headers["content-security-policy"]
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "<script" not in client.get("/conectar").text


def test_a_platform_we_cannot_connect_yet_is_told_so(client, monkeypatch):
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "shopify", "site_url": "https://tienda.myshopify.com", "authorize": None, "problem": None})
    _open(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "tienda.myshopify.com"})
    page = client.get("/conectar").text
    assert "Shopify" in page and "Autorizar en mi WordPress" not in page


def test_detection_problems_reach_the_page_as_fixed_text(client, monkeypatch):
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "wordpress", "site_url": SITE, "authorize": None, "problem": "app_passwords_off"})
    _open(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "<b>x</b>"})
    page = client.get("/conectar").text
    assert "contraseñas de aplicación" in page and "<b>x</b>" not in page


# ── 2. The two return addresses ─────────────────────────────────────────────

def test_the_wordpress_link_comes_back_to_this_engine_with_a_state(client):
    params = _to_wordpress(client)
    assert params["app_name"] == ["BigLobster"] and params["app_id"] == [flow.APP_ID]
    assert params["success_url"][0].startswith("http://testserver/conectar/wp?s=")
    assert params["reject_url"] == params["success_url"]


def test_a_wordpress_return_with_another_state_is_refused(client, tmp_path):
    _to_wordpress(client)
    response = client.get("/conectar/wp", params={"s": "forged", "site_url": SITE, "user_login": "a", "password": "p"})
    assert response.status_code == 403 and "wp" not in _session(client)


def test_a_wordpress_return_for_another_site_is_refused(client, tmp_path):
    _approve(client, site_url="https://otra.example")
    session = _session(client)
    assert "wp" not in session and session["step"] == "site"
    assert "otra web distinta" in client.get("/conectar").text


def test_a_cancelled_authorization_says_so(client, tmp_path):
    _approve(client, success="false", password="")
    assert "wp" not in _session(client)
    assert "Has cancelado" in client.get("/conectar").text


def test_an_approved_wordpress_moves_on_to_openrouter_and_spends_its_state(client, tmp_path):
    state = _to_wordpress(client)["success_url"][0].split("s=")[1]
    query = {"s": state, "site_url": "https://www.tienda.example", "user_login": "ana", "password": "abcd efgh"}
    assert client.get("/conectar/wp", params=query).headers["location"] == "/conectar"
    session = _session(client)
    assert session["step"] == "openrouter" and session["wp"] == {"user": "ana", "password": "abcd efgh"}
    assert "openrouter.ai/auth" in client.get("/conectar").text
    assert client.get("/conectar/wp", params=query).status_code == 403


def test_a_wordpress_that_refuses_the_write_probe_stays_on_step_one(client, monkeypatch, tmp_path):
    monkeypatch.setattr(flow, "check_wordpress", lambda url, user, pw: (["media_write_failed"], []))
    _approve(client)
    assert _session(client)["step"] == "site"
    assert "subir una imagen de prueba" in client.get("/conectar").text


def test_openrouter_returns_only_to_a_session_waiting_for_it(client, tmp_path):
    _open(client)
    assert client.get("/conectar/openrouter", params={"code": "good"}).status_code == 403
    _approve(client)
    client.get("/conectar/openrouter", params={"code": "bad"})
    assert _session(client)["step"] == "openrouter"
    client.get("/conectar/openrouter", params={"code": "good"})
    session = _session(client)
    assert session["step"] == "choices" and session["openrouter_key"] == "sk-or-v1-test"
    assert "pkce_verifier" not in session


# ── 3. Provisioning ─────────────────────────────────────────────────────────

def _stub_provision(monkeypatch, calls, outcome=None):
    def fake(order, session, mode, runs, fal_key):
        calls.append({"order": order["order_id"], "mode": mode, "runs": runs, "fal": fal_key,
                      "wp": session["wp"], "key": session["openrouter_key"]})
        return outcome or (None, "", {"profile": order["slug"], "jobs": [{"name": "bl-tienda-gap-hunter"}]})
    monkeypatch.setattr(flow, "provision_wordpress", fake)


def _finish(client, **form):
    return client.post("/conectar", data={"csrf": _csrf(client), "action": "finish", "publish_mode": "draft",
                                          "runs_per_week": "3", **form})


def test_finishing_provisions_once_and_forgets_the_secrets(client, monkeypatch, tmp_path, notes):
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client)
    _finish(client, fal_key=" fal-123 ")
    assert calls == [{"order": "ord_1", "mode": "draft", "runs": 3, "fal": "fal-123",
                      "wp": {"user": "ana", "password": "abcd efgh ijkl mnop"}, "key": "sk-or-v1-test"}]
    session = _session(client)
    assert session["step"] == "done" and not {"wp", "openrouter_key"} & set(session)
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "provisioned" and order["via"] == "connect"
    assert order["result"]["platform"] == "wordpress"
    assert "3 veces por semana" in client.get("/conectar").text
    assert any("provisioned" in n for n in notes)


def test_a_provisioned_order_is_never_provisioned_again(client, monkeypatch, notes):
    calls = []
    _stub_provision(monkeypatch, calls)
    second = TestClient(client.app, follow_redirects=False)
    _to_choices(client)
    _to_choices(second)  # the same link, open in two browsers
    _finish(client)
    _finish(second)
    assert len(calls) == 1 and _session(second)["step"] == "done"
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened)
    assert "3 veces por semana" in reopened.get("/conectar").text


def test_live_is_downgraded_to_draft_when_the_user_may_not_publish(client, monkeypatch):
    calls = []
    _stub_provision(monkeypatch, calls)
    monkeypatch.setattr(flow, "check_wordpress", lambda url, user, pw: ([], ["draft"]))
    _to_choices(client)
    _finish(client, publish_mode="live", runs_per_week="99")
    assert calls[0]["mode"] == "draft" and calls[0]["runs"] == 7


def test_an_agent_wordpress_cannot_run_is_not_provisioned_and_we_hear_of_it(client, monkeypatch, notes):
    response = client.get("/conectar", params={"o": _token(agents=["gap-hunter", "seo-onsite"])})
    assert response.status_code == 200 and "seo-onsite" in response.text
    assert sessions.COOKIE not in response.headers.get("set-cookie", "")
    assert any("seo-onsite" in n for n in notes)


def test_an_agent_dropped_after_the_link_opened_is_still_never_provisioned(client, monkeypatch, notes):
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client)
    monkeypatch.setattr(flow, "unsupported_agents", lambda agents: ["gap-hunter"])
    _finish(client)
    assert calls == [] and "te escribimos hoy mismo" in client.get("/conectar").text


def test_a_failed_provision_is_recorded_and_can_be_retried(client, monkeypatch, tmp_path, notes):
    calls = []
    _stub_provision(monkeypatch, calls, outcome=("invalid_api_key", "FAL said no", None))
    _to_choices(client)
    _finish(client, fal_key="bad")
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "failed" and order["code"] == "invalid_api_key"
    assert _session(client)["step"] == "choices" and any("FAILED" in n for n in notes)
    _stub_provision(monkeypatch, calls)
    _finish(client)
    assert len(calls) == 2 and _session(client)["step"] == "done"


# ── 4. Public on purpose ────────────────────────────────────────────────────

def test_the_connect_paths_are_public_and_the_eval_agrees():
    connect = {"/conectar", "/conectar/wp", "/conectar/openrouter"}
    assert connect <= set(PUBLIC_API_PATHS) and connect <= set(EXPECTED_PUBLIC)


# ── 5. WordPress helpers ────────────────────────────────────────────────────

def test_authorize_url_reads_the_index_and_wants_https():
    index = {"authentication": {"application-passwords": {"endpoints": {
        "authorization": f"{SITE}/wp-admin/authorize-application.php"}}}}
    assert wp.authorize_url(index) == f"{SITE}/wp-admin/authorize-application.php"
    assert wp.authorize_url({"authentication": []}) is None
    index["authentication"]["application-passwords"]["endpoints"]["authorization"] = "http://x/a.php"
    assert wp.authorize_url(index) is None


class _Probe:
    """A WordPress for verify_write_access: records requests, fails what ``fail`` names."""

    def __init__(self, caps=None, fail=()):
        self.caps = caps if caps is not None else {"edit_posts": True, "upload_files": True}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, method, url, headers, body):
        path = urlparse(url).path.removeprefix("/wp-json")
        self.calls.append((method, path, parse_qs(urlparse(url).query).get("force")))
        if (method, path) in self.fail:
            return 403, {}, json.dumps({"code": "rest_forbidden"}).encode()
        answers = {"/": {"home": SITE, "namespaces": ["wp/v2"]}, "/wp/v2/users/me": {"capabilities": self.caps}}
        value = answers.get(path, {"id": 7})
        return 200, {}, json.dumps(value).encode()


def test_the_write_probe_creates_and_deletes_a_draft_and_an_image():
    probe = _Probe()
    assert wp.verify_write_access(wp.WordPressSite(SITE, "ana", "pw", probe)) == []
    writes = [c for c in probe.calls if c[0] != "GET"]
    assert writes == [("POST", "/wp/v2/posts", None), ("DELETE", "/wp/v2/posts/7", ["true"]),
                      ("POST", "/wp/v2/media", None), ("DELETE", "/wp/v2/media/7", ["true"])]


def test_the_write_probe_names_what_is_missing():
    assert wp.verify_write_access(wp.WordPressSite(SITE, "a", "p", _Probe(caps={"edit_posts": True}))) == ["cannot_upload"]
    failing = _Probe(fail={("POST", "/wp/v2/media")})
    assert wp.verify_write_access(wp.WordPressSite(SITE, "a", "p", failing)) == ["media_write_failed"]


def test_private_and_plain_http_hosts_are_never_fetched():
    for url in ("http://tienda.example", "https://localhost", "https://127.0.0.1", "https://10.0.0.1",
                "https://user:pw@tienda.example", "https://router.local", "https://169.254.169.254"):
        assert flow.host_is_public(url) is False, url


def test_same_site_ignores_www_only():
    assert flow.same_site("https://www.tienda.example/", "https://tienda.example")
    assert not flow.same_site("https://tienda.example.evil.com", "https://tienda.example")
    assert not flow.same_site("", "")


def test_the_page_sets_up_only_agents_it_can_finish():
    """Every WordPress agent is offered, Social Shorts too (the page asks for its Pexels key)."""
    assert flow.unsupported_agents(["gap-hunter", "seo", "maintenance", "shorts"]) == []
    assert flow.unsupported_agents(["product-sheet-writer"]) == ["product-sheet-writer"]
    assert flow.needs_pexels(["gap-hunter", "shorts"]) and not flow.needs_pexels(["gap-hunter"])


def test_the_settings_step_recommends_one_or_two_articles_a_week():
    session = {"order": {"order_id": "o", "runs_per_week": 2}, "csrf": "x", "publish_modes": ["live", "draft"]}
    page = pages._choices_step(session, None)
    assert '<option value="1">1 vez por semana (recomendado)</option>' in page
    assert '<option value="2" selected>2 veces por semana (recomendado)</option>' in page
    assert '<option value="3">3 veces por semana</option>' in page
    assert "Recomendado: 1 o 2 artículos por semana" in page


def test_the_done_page_says_the_first_article_starts_in_five_minutes(client, monkeypatch, notes):
    calls = []
    jobs = [{"name": "Content Gap Hunter — Tienda", "job_id": "a", "first_run_job_id": "b"}]
    monkeypatch.setattr(flow, "provision_wordpress", lambda order, session, mode, runs, fal: (
        calls.append(runs) or (None, "", {"profile": order["slug"], "jobs": jobs})))
    _to_choices(client)
    _finish(client)
    for page in (client.get("/conectar").text,
                 _open_done(client)):  # a second visit reads the stored order, not the session
        assert "Tu primer artículo empieza a escribirse en 5 minutos" in page
        assert "A partir de ahí, escribirán 3 por semana." in page
        assert "esperarán a que lo tenga" in page


def _open_done(client):
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened)
    return reopened.get("/conectar").text


def test_the_connect_page_asks_for_the_first_article_now(monkeypatch):
    import scripts.provision_bl_client as mod

    seen = {}
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.update(kw) or {"profile": "p", "jobs": []})
    order = {"order_id": "o", "slug": "bl-x", "client_name": "X", "agents": ["gap-hunter"]}
    session = {"site": {"url": "https://x.example"}, "openrouter_key": "k", "wp": {"user": "u", "password": "p"}}
    assert flow.provision_wordpress(order, session, "live", 1, None)[0] is None
    assert seen["first_article_now"] is True and seen["runs_per_week"] == 1


@pytest.mark.parametrize(("email", "expected"), [
    ("cliente@tienda.example", "cliente@tienda.example"), (" cliente@tienda.example ", "cliente@tienda.example"),
    (None, None), ("no es un correo", None), ("a@b.example, c@d.example", None)])
def test_the_buyers_email_becomes_the_maintenance_report_address(monkeypatch, email, expected):
    import scripts.provision_bl_client as mod

    seen = {}
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.update(kw) or {"profile": "p", "jobs": []})
    order = {"order_id": "o", "slug": "bl-x", "client_name": "X", "agents": ["maintenance"], "email": email}
    session = {"site": {"url": "https://x.example"}, "openrouter_key": "k", "wp": {"user": "u", "password": "p"}}
    assert flow.provision_wordpress(order, session, "live", 1, None)[0] is None
    assert seen["report_email"] == expected


# ── 6. The token both repos mint ────────────────────────────────────────────

def test_the_token_matches_biglobsters_connect_link_byte_for_byte():
    """The same vector is pinned in biglobster scripts/connect-link.test.mjs (src/connect-link.js
    mintToken), with the optional ``lang`` and ``manual`` fields in the order BigLobster adds them."""
    payload = {"order_id": "cs_test_a1B2c3", "slug": "bl-jose-munoz-1f2e", "client_name": "José Muñoz · Tienda/Ñ?",
               "agents": ["gap-hunter", "product-articles"], "exp": 1767225600, "email": "jose@tienda.es",
               "lang": "en", "manual": ["chat-assistant", "offsite-geo-scout"]}
    assert order_link.mint(payload, b"test-secret-not-real") == (
        "eyJvcmRlcl9pZCI6ImNzX3Rlc3RfYTFCMmMzIiwic2x1ZyI6ImJsLWpvc2UtbXVub3otMWYyZSIsImNsaWVudF9uYW1lIjoiSm9zw6kgTXXDsW96IMK3IFRpZW5kYS_DkT8iLCJhZ2VudHMiOlsiZ2FwLWh1bnRlciIsInByb2R1Y3QtYXJ0aWNsZXMiXSwiZXhwIjoxNzY3MjI1NjAwLCJlbWFpbCI6Impvc2VAdGllbmRhLmVzIiwibGFuZyI6ImVuIiwibWFudWFsIjpbImNoYXQtYXNzaXN0YW50Iiwib2Zmc2l0ZS1nZW8tc2NvdXQiXX0"
        ".N6PMdycflQ565y0s8mLZtf6GwQM85KskRql-5_d4cgc")


# ── 7. Agents we activate by hand ───────────────────────────────────────────

def _done_page(client, monkeypatch, **order):
    _stub_provision(monkeypatch, [])
    _to_choices(client, order)
    _finish(client)
    return client.get("/conectar").text


def test_the_last_page_names_the_agents_we_activate_ourselves(client, monkeypatch):
    page = _done_page(client, monkeypatch, manual=["chat-assistant"])
    assert "Chat Assistant lo activamos nosotros: te escribimos en menos de 24 horas laborables" in page
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened, manual=["chat-assistant"])  # the link opened again after it did its job
    assert "Chat Assistant lo activamos nosotros" in reopened.get("/conectar").text


def test_several_manual_agents_read_as_one_sentence_and_junk_is_dropped():
    order = {"manual": ["chat-assistant", "product-sheet-writer", "new-thing", 7, "", "x" * 61, "chat-assistant"]}
    assert pages.manual_names(order) == ["Chat Assistant", "Product Sheet Writer", "New Thing"]
    session = {"order": order}
    assert ("Chat Assistant, Product Sheet Writer y New Thing los activamos nosotros"
            in pages._manual(session))
    assert "We set up Chat Assistant, Product Sheet Writer and New Thing ourselves" in pages._manual(
        {"order": {**order, "lang": "en"}})
    assert pages.manual_names({"manual": "chat-assistant"}) == [] and pages._manual({"order": {}}) == ""


def test_a_link_without_manual_agents_says_nothing_about_them(client, monkeypatch):
    page = _done_page(client, monkeypatch)
    assert "activamos nosotros" not in page


# ── 8. Social Shorts: the Pexels step ───────────────────────────────────────

SHORTS = {"agents": ["gap-hunter", "shorts"]}


def _pexels(client, key):
    return client.post("/conectar", data={"csrf": _csrf(client), "action": "pexels", "pexels_key": key})


def test_an_order_with_shorts_asks_for_pexels_between_openrouter_and_the_settings(client, monkeypatch):
    seen = []
    monkeypatch.setattr(flow, "check_pexels_key", lambda key: seen.append(key) or (None if key == "good" * 6 else "pexels_invalid"))
    _open(client, **SHORTS)
    assert "En cinco pasos" in client.get("/conectar").text
    _to_choices(client, SHORTS)
    page = client.get("/conectar").text
    assert _session(client)["step"] == "pexels" and "Conecta Pexels" in page and 'name="pexels_key"' in page
    assert page.count("<li") == 5
    _pexels(client, "nope")
    assert _session(client)["step"] == "pexels" and "Pexels no acepta esa clave" in client.get("/conectar").text
    _pexels(client, " " + "good" * 6 + " ")
    assert _session(client)["step"] == "choices" and seen == ["nope", "good" * 6]
    assert "Pexels está conectado." in client.get("/conectar").text


def test_the_pexels_key_reaches_provisioning_and_is_then_forgotten(client, monkeypatch):
    monkeypatch.setattr(flow, "check_pexels_key", lambda key: None)
    seen = []
    monkeypatch.setattr(flow, "provision_wordpress", lambda order, session, mode, runs, fal: (
        seen.append(session.get("pexels_key")) or (None, "", {"profile": order["slug"], "jobs": []})))
    _to_choices(client, SHORTS)
    _pexels(client, "k" * 56)
    _finish(client)
    assert seen == ["k" * 56]
    assert _session(client)["step"] == "done" and "pexels_key" not in _session(client)


def test_shorts_is_never_provisioned_without_its_key(client, monkeypatch):
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client, SHORTS)
    _finish(client)  # skipping the Pexels step
    assert calls == [] and _session(client)["step"] == "pexels"


def test_an_order_without_shorts_never_sees_the_pexels_step(client):
    _open(client)
    assert "En cuatro pasos" in client.get("/conectar").text
    _to_choices(client)
    assert _session(client)["step"] == "choices" and "Pexels" not in client.get("/conectar").text
    _pexels(client, "k" * 56)  # a forged step does nothing
    assert _session(client)["step"] == "choices" and "pexels_key" not in _session(client)


class _Answer:
    def close(self):
        pass


@pytest.mark.parametrize(("outcome", "expected"), [
    (None, None), (401, "pexels_invalid"), (403, "pexels_invalid"), (429, "pexels_limited"), (500, None),
    ("down", None)])
def test_the_pexels_check_reads_pexels_own_answer(monkeypatch, outcome, expected):
    import urllib.error

    requests = []

    def fake_urlopen(req, timeout):
        requests.append(req)
        if outcome == "down":
            raise urllib.error.URLError("unreachable")
        if outcome:
            raise urllib.error.HTTPError(req.full_url, outcome, "x", {}, None)
        return _Answer()

    monkeypatch.setattr(flow.urllib.request, "urlopen", fake_urlopen)
    assert flow.check_pexels_key("A" * 56) == expected
    assert requests[0].full_url == flow.PEXELS_CHECK_URL and requests[0].get_header("Authorization") == "A" * 56


def test_a_pexels_key_that_is_not_a_plain_token_is_refused_unsent(monkeypatch):
    monkeypatch.setattr(flow.urllib.request, "urlopen", lambda *a, **k: pytest.fail("no request"))
    for key in ("", "short", "a" * 56 + "\r\nX: y", "ñ" * 30):
        assert flow.check_pexels_key(key) == "pexels_invalid"


def test_the_connect_page_passes_the_pexels_key_to_the_provisioner(monkeypatch):
    import scripts.provision_bl_client as mod

    seen = {}
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.update(kw) or {"profile": "p", "jobs": []})
    order = {"order_id": "o", "slug": "bl-x", "client_name": "X", "agents": ["shorts"]}
    session = {"site": {"url": "https://x.example"}, "openrouter_key": "k", "wp": {"user": "u", "password": "p"},
               "pexels_key": "P" * 56}
    assert flow.provision_wordpress(order, session, "live", 1, None)[0] is None
    assert seen["pexels_key"] == "P" * 56 and seen["agents"] == ["shorts"]
    del session["pexels_key"]
    flow.provision_wordpress({**order, "agents": ["gap-hunter"]}, session, "live", 1, None)
    assert seen["pexels_key"] is None


# ── 9. English ──────────────────────────────────────────────────────────────

def test_an_english_link_renders_every_step_in_english(client, monkeypatch):
    monkeypatch.setattr(flow, "check_pexels_key", lambda key: None)
    order = {**SHORTS, "lang": "en", "manual": ["chat-assistant"]}
    _open(client, **order)
    first = client.get("/conectar").text
    assert '<html lang="en">' in first and "Connect your site" in first and "In five steps" in first
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "tienda.example"})
    assert "Authorize in my WordPress" in client.get("/conectar").text
    _to_choices(client, order)
    assert "Connect Pexels" in client.get("/conectar").text
    _pexels(client, "k" * 56)
    choices = client.get("/conectar").text
    assert "Last step" in choices and "2 times a week (recommended)" in choices and "Pexels is connected." in choices
    monkeypatch.setattr(flow, "provision_wordpress", lambda *a: (None, "", {"profile": "p", "jobs": [
        {"first_run_job_id": "b"}]}))
    _finish(client)
    done = client.get("/conectar").text
    assert "All set!" in done and "From then on, they will write 3 a week." in done
    assert "We set up Chat Assistant ourselves" in done
    for page in (first, choices, done):
        assert "<html lang=\"es\">" not in page and "Tu web" not in page and "Último paso" not in page


def test_english_notices_errors_and_refusals(client, monkeypatch, notes):
    _open(client, lang="en")
    assert "We couldn&#x27;t send the form" in client.post("/conectar", data={"csrf": "wrong", "action": "site"}).text
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "wordpress", "site_url": SITE, "authorize": None, "problem": "app_passwords_off"})
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "x"})
    assert "application passwords" in client.get("/conectar").text
    refused = client.get("/conectar", params={"o": _token(agents=["seo-onsite"], lang="en")})
    assert "We set up this order ourselves" in refused.text and '<html lang="en">' in refused.text
    expired = client.get("/conectar", params={"o": _token(lang="en", exp=int(time.time()) - 1)})
    assert expired.status_code == 403 and "This link no longer works" in expired.text
    assert "Este enlace ya no sirve" in client.get("/conectar", params={"o": _token(exp=1)}).text
    assert "Este enlace ya no sirve" in client.get("/conectar", params={"o": "%%%.x"}).text


def test_every_message_and_sentence_exists_in_both_languages():
    assert set(pages.MESSAGES) == set(pages.MESSAGES_EN)
    assert set(pages._T["es"]) == set(pages._T["en"])
    assert pages.lang_of({"lang": "fr"}) == "es" and pages.lang_of({"lang": "en"}) == "en" and pages.lang_of(None) == "es"


def test_the_hand_made_link_carries_lang_manual_and_shorts(notes):
    from scripts.bl_connect_link import build_link

    url = build_link("o1", "bl-x", "X", ["gap-hunter", "shorts"], 2, 14, lang="en", manual=["chat-assistant"])
    payload = order_link.verify(parse_qs(urlparse(url).query)["o"][0])
    assert payload["lang"] == "en" and payload["manual"] == ["chat-assistant"] and payload["agents"][-1] == "shorts"
    plain = order_link.verify(parse_qs(urlparse(build_link("o2", "bl-y", "Y", ["seo"], 2, 14)).query)["o"][0])
    assert "lang" not in plain and "manual" not in plain
    with pytest.raises(ValueError):
        build_link("o3", "bl-z", "Z", ["seo"], 2, 14, lang="fr")


@pytest.mark.parametrize(("lang", "expected"), [("en", "en"), ("es", "es"), (None, "es"), ("fr", "es")])
def test_the_geo_scout_writes_to_the_buyer_in_the_checkouts_language(monkeypatch, lang, expected):
    import scripts.provision_bl_client as mod

    seen = {}
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.update(kw) or {"profile": "p", "jobs": []})
    order = {"order_id": "o", "slug": "bl-x", "client_name": "X", "agents": ["geo-scout"],
             "email": "dueno@x.example", "lang": lang}
    session = {"site": {"url": "https://x.example"}, "openrouter_key": "k", "wp": {"user": "u", "password": "p"}}
    assert flow.provision_wordpress(order, session, "live", 1, None)[0] is None
    assert seen["customer_lang"] == expected and seen["report_email"] == "dueno@x.example"
    assert "geo-scout" not in flow.unsupported_agents(["geo-scout"])
