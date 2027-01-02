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
from hermes_cli.bl_connect import flow, order_link, pages, routes, sessions, site_launch
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS
from scripts import bl_site_setup
from tools import maintenance_mail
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
    sent = []  # the new-order ping a first visit sends is notices.py's, pinned in its own tests
    monkeypatch.setattr(rental, "_notify_ceo", lambda text: text.startswith("🔔 Pedido nuevo") or sent.append(text))
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "wordpress", "site_url": SITE, "authorize": f"{SITE}/wp-admin/authorize-application.php",
        "problem": None})
    monkeypatch.setattr(flow, "check_wordpress", lambda url, user, pw: ([], ["live", "draft"]))
    monkeypatch.setattr(flow, "redeem_openrouter_code", lambda code, verifier: "sk-or-v1-test" if code == "good" else None)
    monkeypatch.setattr(flow, "check_openrouter_key", lambda key: KEY_CHECK.get(key, (None, "")))
    KEY_CHECK.clear()
    return sent


KEY_CHECK: dict = {}  # a connected key's check (flow.check_openrouter_key), by key; absent = it can spend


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
    def fake(order, session, mode, runs):
        calls.append({"order": order["order_id"], "mode": mode, "runs": runs,
                      "wp": session["wp"], "key": session["openrouter_key"]})
        return outcome or (None, "", {"profile": order["slug"], "jobs": [{"name": "bl-tienda-gap-hunter"}]})
    monkeypatch.setattr(flow, "provision_site", fake)


def _finish(client, **form):
    return client.post("/conectar", data={"csrf": _csrf(client), "action": "finish", "publish_mode": "draft",
                                          "runs_per_week": "3", **form})


def test_finishing_provisions_once_and_forgets_the_secrets(client, monkeypatch, tmp_path, notes):
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client)
    assert 'name="fal_key"' not in client.get("/conectar").text  # a rental pays images on its OpenRouter key
    _finish(client, fal_key=" fal-123 ")  # a stale form's FAL key goes nowhere
    assert calls == [{"order": "ord_1", "mode": "draft", "runs": 3,
                      "wp": {"user": "ana", "password": "abcd efgh ijkl mnop"}, "key": "sk-or-v1-test"}]
    session = _session(client)
    assert session["step"] == "done" and not {"wp", "openrouter_key"} & set(session)
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "provisioned" and order["via"] == "connect"
    assert order["result"]["platform"] == "wordpress"
    assert "3 veces por semana" in client.get("/conectar").text
    assert not any("provisioned" in n for n in notes)  # a success waits for the 09:00 digest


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



def test_an_agent_wordpress_cannot_run_is_refunded_and_the_rest_goes_on(client, monkeypatch, notes):
    """MoR: nothing by hand. The agent no connectable site runs is refunded (the CEO is told once),
    the rest of the order goes on, and the last page says so."""
    _open(client, agents=["gap-hunter", "seo-onsite"])
    session = _session(client)
    assert session["order"]["agents"] == ["gap-hunter"] and session["unavailable"] == ["Seo Onsite"]
    assert [n for n in notes if "seo-onsite" in n and "💸" in n]
    _open(TestClient(client.app, follow_redirects=False), agents=["gap-hunter", "seo-onsite"])
    assert len([n for n in notes if "💸" in n]) == 1  # once, however often the link opens
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client, {"agents": ["gap-hunter", "seo-onsite"]})
    _finish(client)
    assert len(calls) == 1
    assert "Seo Onsite no se puede poner en marcha en tu web, así que te devolvemos su parte" in client.get("/conectar").text


def test_an_order_with_nothing_this_page_can_set_up_is_refunded_before_any_step(client, notes):
    _open(client, agents=["seo-onsite"])
    page = client.get("/conectar").text
    assert _session(client)["step"] == "unsupported" and "Te devolvemos el pago" in page and "Seo Onsite" in page



def test_an_agent_dropped_after_the_link_opened_is_still_never_provisioned(client, monkeypatch, notes):
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client)
    monkeypatch.setattr(flow, "unsupported_agents", lambda agents, platform=None: ["gap-hunter"])
    _finish(client)
    assert calls == [] and _session(client)["step"] == "unsupported"
    assert "Te devolvemos el pago" in client.get("/conectar").text and any("💸" in n for n in notes)



def test_a_bad_key_goes_back_to_openrouter_and_can_be_retried(client, monkeypatch, tmp_path, notes):
    calls = []
    _stub_provision(monkeypatch, calls, outcome=("invalid_api_key", "OpenRouter said no", None))
    _to_choices(client)
    _finish(client)
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "failed" and order["code"] == "invalid_api_key" and not order.get("pending")
    session = _session(client)
    assert session["step"] == "openrouter" and "openrouter_key" not in session
    assert "Vuelve a conectar OpenRouter" in client.get("/conectar").text and notes == []
    _stub_provision(monkeypatch, calls)
    client.get("/conectar/openrouter", params={"code": "good"})
    _finish(client)
    assert len(calls) == 2 and _session(client)["step"] == "done"


def test_a_failed_provision_is_retried_by_itself_then_refunded(client, monkeypatch, tmp_path, notes):
    """MoR: a failure on the page is never handed to us. The sweep retries it; past 48 hours the
    customer is told the payment comes back and the CEO is told to refund it."""
    import asyncio

    from hermes_cli.bl_connect import pending

    mails = []
    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: mails.append(subject) or {
        "sent": True, "to": to, "error": None})
    calls = []
    _stub_provision(monkeypatch, calls, outcome=("site_unreachable", "timed out", None))
    _to_choices(client, {"email": "dueno@tienda.example"})
    _finish(client)
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["pending"] is True and record["connect_inputs"]["wp"]["user"] == "ana"
    session = _session(client)
    assert session["step"] == "pending" and not {"wp", "openrouter_key"} & set(session)
    page = client.get("/conectar").text
    assert "Tu pedido está pagado" in page and "se vuelve a intentar sola" in page and 'content="30"' in page
    assert len([n for n in notes if "will be retried" in n]) == 1

    start = record["failed_at"]
    assert asyncio.run(pending.sweep(start + 60)) == [] and len(calls) == 1  # not due yet
    asyncio.run(pending.sweep(start + pending.RETRY_EVERY + 1))  # due, fails again: quiet
    assert len(calls) == 2 and len([n for n in notes if "will be retried" in n]) == 1
    alerts = asyncio.run(pending.sweep(start + pending.GIVE_UP_AFTER))
    assert len(calls) == 2 and any("💸" in a and "ord_1" in a for a in alerts)
    assert mails == ["Te devolvemos el pago de tu pedido"]
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["refund_due"] and "connect_inputs" not in record
    assert "Te devolvemos el pago" in client.get("/conectar").text and _session(client)["step"] == "refund"


def test_a_pending_order_finishes_on_a_retry_and_the_page_follows(client, monkeypatch, tmp_path, notes):
    import asyncio

    from hermes_cli.bl_connect import pending

    mails = []
    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: mails.append(subject) or {
        "sent": True, "to": to, "error": None})
    calls = []
    _stub_provision(monkeypatch, calls, outcome=("internal", "boom", None))
    _to_choices(client, {"email": "dueno@tienda.example"})
    _finish(client)
    start = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]["failed_at"]
    _stub_provision(monkeypatch, calls)
    alerts = asyncio.run(pending.sweep(start + pending.RETRY_EVERY))
    assert any("automatic retry" in a for a in alerts) and mails == ["Tus agentes ya están en marcha"]
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["status"] == "provisioned" and "connect_inputs" not in record
    page = client.get("/conectar").text
    assert _session(client)["step"] == "done" and "Tus agentes ya están trabajando" in page
    assert asyncio.run(pending.sweep(start + 2 * pending.RETRY_EVERY)) == [] and len(calls) == 2


def _cut_short(tmp_path, monkeypatch, run):
    """Run ``run`` with Hermes stopping in the middle of provisioning: its claim stays behind."""
    import asyncio

    class Stopped(BaseException):
        """The process ends: no handler gets to write the order's record."""

    def stop(*args, **kwargs):
        raise Stopped

    with monkeypatch.context() as patch:
        patch.setattr("hermes_cli.bl_connect.flow.provision_site", stop)
        patch.setattr(rental, "_run_provision", stop)
        with pytest.raises(Stopped):
            asyncio.run(run())
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["status"] == "in_progress"
    return record


def test_a_retry_cut_short_by_a_restart_is_tried_again(client, monkeypatch, tmp_path, notes):
    import asyncio

    from hermes_cli.bl_connect import pending

    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: {"sent": True, "to": to, "error": None})
    calls = []
    _stub_provision(monkeypatch, calls, outcome=("internal", "boom", None))
    _to_choices(client, {"email": "dueno@tienda.example"})
    _finish(client)
    start = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]["failed_at"]
    due = start + pending.RETRY_EVERY
    _cut_short(tmp_path, monkeypatch, lambda: pending.sweep(due))
    _stub_provision(monkeypatch, calls)
    assert asyncio.run(pending.sweep(due + 600)) == [] and len(calls) == 1  # may still be running
    alerts = asyncio.run(pending.sweep(due + rental.STALE_IN_PROGRESS_SECONDS))
    assert any("automatic retry" in a for a in alerts) and len(calls) == 2


def test_an_order_cut_short_on_its_last_retry_is_still_refunded(client, monkeypatch, tmp_path, notes):
    import asyncio

    from hermes_cli.bl_connect import pending

    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: {"sent": True, "to": to, "error": None})
    _stub_provision(monkeypatch, [], outcome=("internal", "boom", None))
    _to_choices(client, {"email": "dueno@tienda.example"})
    _finish(client)
    start = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]["failed_at"]
    _cut_short(tmp_path, monkeypatch, lambda: pending.sweep(start + pending.RETRY_EVERY))
    assert any("💸" in a for a in asyncio.run(pending.sweep(start + pending.GIVE_UP_AFTER)))
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["status"] == "failed" and record["refund_due"] and "connect_inputs" not in record
    assert _session(client) and "Te devolvemos el pago" in client.get("/conectar").text


# ── 4. Public on purpose ────────────────────────────────────────────────────

def test_the_connect_paths_are_public_and_the_eval_agrees():
    connect = {"/conectar", "/conectar/wp", "/conectar/openrouter", "/conectar/reglas", "/conectar/nuevo-enlace",
               "/conectar/contrasena"}
    assert connect <= set(PUBLIC_API_PATHS) and connect <= set(EXPECTED_PUBLIC)


def test_every_look_preview_passes_the_panel_gate_and_nothing_else_under_it():
    """The previews were behind the dashboard's sign-in, so the customer saw five empty frames (2026-12-21)."""
    from hermes_cli.dashboard_auth.middleware import _path_is_public

    previews = {f"/conectar/estilo/{code}.webp" for code in site_launch.SITE_STYLES}
    assert previews <= set(PUBLIC_API_PATHS) and previews <= set(EXPECTED_PUBLIC)
    assert {p for p in PUBLIC_API_PATHS if p.startswith("/conectar/estilo/")} == previews
    assert all(_path_is_public(p) for p in previews) and not _path_is_public("/conectar/estilo/otro.webp")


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
    """Every WordPress agent is offered, Social Shorts too (Mixkit's free footage needs no key)."""
    assert flow.unsupported_agents(["gap-hunter", "seo", "maintenance", "shorts"]) == []
    assert flow.unsupported_agents(["product-sheet-writer"]) == ["product-sheet-writer"]
    assert not hasattr(flow, "needs_pexels")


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
    monkeypatch.setattr(flow, "provision_site", lambda order, session, mode, runs: (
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
    assert flow.provision_site(order, session, "live", 1)[0] is None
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
    assert flow.provision_site(order, session, "live", 1)[0] is None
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



def test_the_last_page_says_the_manual_agents_are_refunded(client, monkeypatch, notes):
    page = _done_page(client, monkeypatch, manual=["product-sheet-writer"])
    assert "Product Sheet Writer no se puede poner en marcha en tu web, así que te devolvemos su parte" in page
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened, manual=["product-sheet-writer"])  # the link opened again after it did its job
    assert "Product Sheet Writer no se puede poner en marcha" in reopened.get("/conectar").text
    assert len([n for n in notes if "💸" in n and "Product Sheet Writer" in n]) == 1



def test_several_manual_agents_read_as_one_sentence_and_junk_is_dropped():
    order = {"manual": ["chat-assistant", "product-sheet-writer", "new-thing", 7, "", "x" * 61, "chat-assistant"]}
    assert pages.manual_names(order) == ["Chat Assistant", "Product Sheet Writer", "New Thing"]
    session = {"order": order}
    assert ("Chat Assistant, Product Sheet Writer y New Thing no se pueden poner en marcha"
            in pages._manual(session))
    assert "Chat Assistant, Product Sheet Writer and New Thing can't run on your site" in pages._manual(
        {"order": {**order, "lang": "en"}})
    assert pages.manual_names({"manual": "chat-assistant"}) == [] and pages._manual({"order": {}}) == ""


def test_a_link_without_manual_agents_says_nothing_about_them(client, monkeypatch):
    page = _done_page(client, monkeypatch)
    assert "devolvemos" not in page


# ── 8. Social Shorts: no key of its own ─────────────────────────────────────

SHORTS = {"agents": ["gap-hunter", "shorts"]}


def test_an_order_with_shorts_asks_only_for_openrouter(client, monkeypatch):
    calls = []
    _stub_provision(monkeypatch, calls)
    _open(client, **SHORTS)
    assert "En cuatro pasos" in client.get("/conectar").text
    _to_choices(client, SHORTS)
    assert _session(client)["step"] == "choices" and "Pexels" not in client.get("/conectar").text
    _finish(client)
    assert len(calls) == 1 and _session(client)["step"] == "done"


# ── 9. English ──────────────────────────────────────────────────────────────


def test_an_english_link_renders_every_step_in_english(client, monkeypatch):
    order = {**SHORTS, "lang": "en", "manual": ["product-sheet-writer"]}
    _open(client, **order)
    first = client.get("/conectar").text
    assert '<html lang="en">' in first and "Connect your site" in first and "In four steps" in first
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "tienda.example"})
    assert "Authorize in my WordPress" in client.get("/conectar").text
    _to_choices(client, order)
    choices = client.get("/conectar").text
    assert "Last step" in choices and "2 times a week (recommended)" in choices
    monkeypatch.setattr(flow, "provision_site", lambda *a: (None, "", {"profile": "p", "jobs": [
        {"first_run_job_id": "b"}]}))
    _finish(client)
    done = client.get("/conectar").text
    assert "All set!" in done and "From then on, they will write 3 a week." in done
    assert "Product Sheet Writer can't run on your site, so we refund its part" in done
    for page in (first, choices, done):
        assert "<html lang=\"es\">" not in page and "Tu web" not in page and "Último paso" not in page


def test_english_notices_errors_and_refusals(client, monkeypatch, notes):
    _open(client, lang="en")
    assert "We couldn&#x27;t send the form" in client.post("/conectar", data={"csrf": "wrong", "action": "site"}).text
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "wordpress", "site_url": SITE, "authorize": None, "problem": "app_passwords_off"})
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "x"})
    assert "application passwords" in client.get("/conectar").text
    refused = TestClient(client.app, follow_redirects=False)
    _open(refused, agents=["seo-onsite"], lang="en")
    refused_page = refused.get("/conectar").text
    assert "We are refunding your order" in refused_page and '<html lang="en">' in refused_page
    expired = client.get("/conectar", params={"o": _token(lang="en", exp=int(time.time()) - 1)})
    assert expired.status_code == 403 and "This link no longer works" in expired.text
    assert "Este enlace ya no sirve" in client.get("/conectar", params={"o": _token(exp=1)}).text
    assert "Este enlace ya no sirve" in client.get("/conectar", params={"o": "%%%.x"}).text


def test_an_expired_link_e_mails_a_new_one_to_the_order_address_only(client, notes, monkeypatch):
    """MoR: no «escríbenos». The new link goes to the order's own address, never onto the page."""
    from urllib.parse import unquote

    mails = []
    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: mails.append((to, body)) or {
        "sent": True, "to": to, "error": None})
    old = _token(email="ana@tienda.example", exp=int(time.time()) - 60)
    page = client.get("/conectar", params={"o": old})
    assert page.status_code == 403 and "Enviarme un enlace nuevo" in page.text
    answer = client.post("/conectar/nuevo-enlace", data={"o": old})
    assert "Te hemos enviado un enlace nuevo" in answer.text and "/conectar?o=" not in answer.text
    [(to, body)] = mails
    assert to == "ana@tienda.example"
    new = unquote(body.split("http://testserver/conectar?o=")[1].split()[0])
    assert order_link.verify(new)["order_id"] == "ord_1"
    client.post("/conectar/nuevo-enlace", data={"o": old})
    assert len(mails) == 1  # once an hour: the button cannot flood the inbox
    assert "Este enlace ya no sirve" in client.post("/conectar/nuevo-enlace", data={"o": old + "x"}).text
    assert len(mails) == 1 and not notes


def test_an_expired_link_without_an_address_keeps_the_reply_text(client):
    old = _token(exp=int(time.time()) - 60)
    answer = client.post("/conectar/nuevo-enlace", data={"o": old})
    assert answer.status_code == 403 and "responde a ese correo" in answer.text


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
    assert flow.provision_site(order, session, "live", 1)[0] is None
    assert seen["customer_lang"] == expected and seen["report_email"] == "dueno@x.example"
    assert "geo-scout" not in flow.unsupported_agents(["geo-scout"])


# ── 8. bl-site-package sites, and sites that already have agents ────────────

BL_SITE = "https://web.cliente.example"
_REAL_CHECK_BL_SITE = flow.check_bl_site


def _bl_site(monkeypatch, accepted="panel-secreto"):
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": "bl-site", "site_url": BL_SITE, "authorize": None, "problem": None})
    checked = []

    def check(url, password):
        checked.append((url, password))
        return None if password == accepted else "panel_login_refused"
    monkeypatch.setattr(flow, "check_bl_site", check)
    return checked


def _stub_bl_provision(monkeypatch, calls):
    def fake(order, session, mode, runs):
        calls.append({"platform": session["site"]["platform"], "password": session.get("panel_password"),
                      "key": session["openrouter_key"], "mode": mode})
        return None, "", {"profile": order["slug"], "jobs": [{"first_run_job_id": "j1"}]}
    monkeypatch.setattr(flow, "provision_site", fake)


def _to_panel(client, order=None):
    _open(client, **(order or {}))
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "web.cliente.example"})
    return client.get("/conectar").text


def test_a_bl_site_is_asked_for_its_panel_password_not_told_to_write_to_us(client, monkeypatch):
    _bl_site(monkeypatch)
    page = _to_panel(client)
    assert "Autoriza a BigLobster en tu panel" in page and 'name="panel_password"' in page
    assert 'type="password"' in page and "De momento conectamos webs WordPress" not in page
    assert "Autorizar en mi WordPress" not in page


def test_a_wrong_panel_password_stays_on_the_step_and_a_right_one_moves_on(client, monkeypatch):
    checked = _bl_site(monkeypatch)
    _to_panel(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "mala"})
    page = client.get("/conectar").text
    assert "Tu panel no acepta esa contraseña" in page and _session(client)["step"] == "site"
    assert "panel_password" not in _session(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "panel-secreto"})
    assert checked == [(BL_SITE, "mala"), (BL_SITE, "panel-secreto")]
    session = _session(client)
    assert session["step"] == "openrouter" and session["panel_password"] == "panel-secreto"
    assert "Tu web está conectada." in client.get("/conectar").text


def test_a_bl_site_order_provisions_on_bl_site_and_forgets_the_password(client, monkeypatch, tmp_path, notes):
    _bl_site(monkeypatch)
    calls = []
    _stub_bl_provision(monkeypatch, calls)
    _to_panel(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "panel-secreto"})
    client.get("/conectar/openrouter", params={"code": "good"})
    choices = client.get("/conectar").text
    assert "desde tu panel (Blog)" in choices and "WordPress" not in choices
    _finish(client)
    assert calls == [{"platform": "bl-site", "password": "panel-secreto", "key": "sk-or-v1-test", "mode": "draft"}]
    session = _session(client)
    assert session["step"] == "done" and not {"panel_password", "openrouter_key"} & set(session)
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "provisioned" and order["result"]["platform"] == "bl-site"
    assert not any(n.startswith("✅") for n in notes)  # a success waits for the 09:00 digest
    done = client.get("/conectar").text
    assert "borrador en tu panel" in done and "contraseña de tu panel" in done and "WordPress" not in done
    assert "WordPress" not in _open_done(client)


def test_a_panel_we_cannot_check_reaches_us_and_the_customer_is_told(client, monkeypatch, notes):
    _bl_site(monkeypatch)
    monkeypatch.setattr(flow, "check_bl_site", lambda url, pw: "panel_check_failed")
    _to_panel(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "x"})
    assert "Vuelve a probar en unos minutos" in client.get("/conectar").text
    assert any("could not check the panel password" in n and BL_SITE in n for n in notes)


def test_panel_passwords_count_against_the_links_attempts(client, monkeypatch):
    _bl_site(monkeypatch)
    _to_panel(client)
    for _ in range(routes.MAX_SITE_ATTEMPTS):
        client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "mala"})
    assert "Demasiados intentos" in client.get("/conectar").text


class _Login:
    def __init__(self, status, body=b""):
        self.status, self.body, self.seen = status, body, []

    def __call__(self, method, url, headers, body):
        self.seen.append((method, url, headers, body))
        return self.status, {}, self.body


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, b'{"token": "jwt"}', None), (401, b"", "panel_login_refused"), (403, b"", "panel_login_refused"),
    (429, b"", "panel_rate_limited"), (200, b"{}", "panel_check_failed"), (400, b'{"error": "turnstile"}',
                                                                         "panel_check_failed"),
    (0, b"", "panel_check_failed")])
def test_the_panel_check_signs_in_like_the_agents_without_our_automation_key(monkeypatch, tmp_path, status, body,
                                                                            expected):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))  # an empty registry: BL_SITE is a host the customer typed
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", "fleet-secret")
    login = _Login(status, body)
    monkeypatch.setattr(flow, "_open", login)
    assert flow.check_bl_site(BL_SITE, "panel-secreto") == expected
    method, url, headers, sent = login.seen[0]
    assert (method, url) == ("POST", f"{BL_SITE}/api/auth/login")
    assert json.loads(sent) == {"password": "panel-secreto"}
    assert "fleet-secret" not in json.dumps(headers) and "X-Automation-Key" not in headers



@pytest.mark.parametrize("registered", ["pool", "profile"])
def test_a_site_in_our_registry_gets_the_automation_key_on_the_panel_check(monkeypatch, tmp_path, registered):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", "fleet-secret")
    if registered == "pool":
        (tmp_path / rental.INSTANCES_FILENAME).write_text(json.dumps(
            {"instances": [{"site_url": f"{BL_SITE}/", "status": "claimed"}]}))
    else:
        _existing_profile(tmp_path, BL_SITE)
    login = _Login(200, b'{"token": "jwt"}')
    monkeypatch.setattr(flow, "_open", login)
    assert flow.check_bl_site(BL_SITE, "panel-secreto") is None
    _method, _url, headers, sent = login.seen[0]
    assert headers["X-Automation-Key"] == "fleet-secret" and json.loads(sent) == {"password": "panel-secreto"}


def test_the_key_never_goes_to_another_host_or_when_unset(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / rental.INSTANCES_FILENAME).write_text(json.dumps(
        {"instances": [{"site_url": "https://s-abc123.sites.biglobster.top", "status": "free"}]}))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", "fleet-secret")
    assert flow.registry_automation_key(BL_SITE) is None
    assert flow.registry_automation_key("https://s-abc123.sites.biglobster.top.evil.example") is None
    assert flow.registry_automation_key("https://s-abc123.sites.biglobster.top") == "fleet-secret"
    monkeypatch.delenv("BL_SITE_AUTOMATION_KEY")
    assert flow.registry_automation_key("https://s-abc123.sites.biglobster.top") is None


def test_the_registry_key_is_read_without_a_profile_scope(monkeypatch, tmp_path):
    """The page and the sweeps run in no profile's secret scope: under multiplex get_env_value
    raises there (canary 2026-12-16), so the fleet-wide key comes from the process env."""
    from hermes_cli import config

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / rental.INSTANCES_FILENAME).write_text(json.dumps(
        {"instances": [{"site_url": "https://s-abc123.sites.biglobster.top", "status": "claimed"}]}))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", "fleet-secret")
    monkeypatch.setattr(config, "get_env_value", lambda key: (_ for _ in ()).throw(AssertionError(key)))
    assert flow.registry_automation_key("https://s-abc123.sites.biglobster.top") == "fleet-secret"


def test_an_empty_panel_password_is_refused_unsent(monkeypatch):
    login = _Login(200, b'{"token": "jwt"}')
    monkeypatch.setattr(flow, "_open", login)
    assert flow.check_bl_site(BL_SITE, "") == "panel_login_refused" and login.seen == []


def test_provisioning_a_bl_site_passes_the_panel_password_and_no_wordpress_login(monkeypatch):
    import scripts.provision_bl_client as mod

    seen = {}
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.update(kw) or {"profile": "p", "jobs": []})
    order = {"order_id": "o", "slug": "bl-x", "client_name": "X", "agents": ["gap-hunter"], "email": "a@b.example"}
    session = {"site": {"url": BL_SITE, "platform": "bl-site"}, "openrouter_key": "k", "panel_password": "pw"}
    assert flow.provision_site(order, session, "live", 2)[0] is None
    assert seen["platform"] == "bl-site" and seen["panel_password"] == "pw" and seen["site_url"] == BL_SITE
    assert seen["wp_user"] is None and seen["wp_app_password"] is None and seen["first_article_now"] is True and seen["report_email"] == "a@b.example"


def _existing_profile(tmp_path, url, name="bl-tienda-vieja"):
    home = tmp_path / "profiles" / name
    home.mkdir(parents=True)
    (home / ".env").write_text(f"BL_SITE_URL={url}\nOPENROUTER_API_KEY=sk-or-x\n")
    return name


def test_profile_for_site_matches_the_host_with_or_without_www(notes, tmp_path):
    _existing_profile(tmp_path, "https://www.tienda.example")
    (tmp_path / "profiles" / "otra").mkdir()
    assert flow.profile_for_site(SITE) == "bl-tienda-vieja"
    assert flow.profile_for_site("https://tienda.example/blog") == "bl-tienda-vieja"
    assert flow.profile_for_site("https://otra-tienda.example") is None


def _stub_add(monkeypatch, calls, outcome=None):
    def fake(order, session, runs):
        calls.append({"order": order["order_id"], "profile": session["site"]["add_to"], "runs": runs,
                      "wp": session.get("wp")})
        return outcome or (None, "", {"profile": session["site"]["add_to"], "jobs": [{"first_run_job_id": "j1"}],
                                      "env_keys_added": []})
    monkeypatch.setattr(flow, "add_site_agents", fake)


@pytest.mark.parametrize("platform", ["wordpress", "bl-site"])
def test_a_site_that_already_has_agents_gets_the_new_ones_after_the_same_proof(client, monkeypatch, tmp_path, notes,
                                                                              platform):
    provisioned, added = [], []
    _stub_provision(monkeypatch, provisioned)
    _stub_add(monkeypatch, added)
    _existing_profile(tmp_path, SITE if platform == "wordpress" else BL_SITE)
    if platform == "wordpress":
        _approve(client)  # WordPress's own authorize screen, as for a new profile
    else:
        _bl_site(monkeypatch)
        _to_panel(client)
        client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "panel-secreto"})
    session = _session(client)
    assert session["step"] == "choices" and session["site"]["add_to"] == "bl-tienda-vieja"  # no OpenRouter step
    page = client.get("/conectar").text
    assert "Publican igual que los agentes que ya tienes" in page and 'name="publish_mode"' not in page
    assert "OpenRouter" not in page
    _finish(client)
    assert provisioned == [] and [(a["profile"], a["runs"]) for a in added] == [("bl-tienda-vieja", 3)]
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "provisioned" and order["result"]["added_to_existing"] is True
    assert order["result"]["profile"] == "bl-tienda-vieja" and order["result"]["publish_mode"] == "live"
    assert not any(n.startswith(("✅", "➕")) for n in notes)  # a success waits for the 09:00 digest
    assert _session(client)["step"] == "done" and "panel_password" not in _session(client)



def test_an_agent_the_profile_already_runs_is_refunded_and_the_rest_added(client, monkeypatch, tmp_path, notes):
    """MoR: adding agents to a site that has agents is automatic; what cannot join is refunded."""
    added = []
    _stub_add(monkeypatch, added, (None, "", {"profile": "bl-tienda-vieja", "jobs": [], "env_keys_added": [],
                                              "dropped": {"gap-hunter": "already_present"}}))
    _existing_profile(tmp_path, SITE)
    _approve(client)
    _finish(client)
    page = client.get("/conectar").text
    assert _session(client)["step"] == "done" and "Gap Hunter ya estaba en tu web" in page
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "provisioned" and order["result"]["dropped"] == {"gap-hunter": "already_present"}
    assert any("💸" in n and "gap-hunter" in n for n in notes) and "wp" not in _session(client)
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened)
    assert "Gap Hunter ya estaba en tu web" in reopened.get("/conectar").text


def test_another_wordpress_user_is_sent_back_to_authorize_with_the_first_one(client, monkeypatch, tmp_path, notes):
    _stub_add(monkeypatch, [], ("not_owner", "another user", None))
    _existing_profile(tmp_path, SITE)
    _approve(client)
    _finish(client)
    session = _session(client)
    assert session["step"] == "site" and "wp" not in session and session["site"]["authorize_link"]
    assert "Autoriza con ese mismo usuario" in client.get("/conectar").text and notes == []



def test_a_failed_addition_is_retried_and_never_blames_the_customers_key(client, monkeypatch, tmp_path, notes):
    _stub_add(monkeypatch, [], ("invalid_api_key", "pin failed", None))
    _existing_profile(tmp_path, SITE)
    _approve(client)
    _finish(client)
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "failed" and order["pending"] and order["connect_inputs"]["site"]["add_to"] == "bl-tienda-vieja"
    assert any("will be retried" in n for n in notes) and _session(client)["step"] == "pending"


def test_a_profile_that_appears_before_the_last_step_gets_the_agents_not_a_twin(client, monkeypatch, tmp_path, notes):
    provisioned, added = [], []
    _stub_provision(monkeypatch, provisioned)
    _stub_add(monkeypatch, added)
    _to_choices(client)
    _existing_profile(tmp_path, SITE)
    _finish(client)
    assert provisioned == [] and [a["profile"] for a in added] == ["bl-tienda-vieja"]
    assert _session(client)["step"] == "done" and "openrouter_key" not in _session(client)


def test_a_bl_site_only_agent_opens_the_link_and_is_refused_only_on_wordpress(client, monkeypatch, notes):
    order = {"agents": ["translation-reviewer"]}
    _open(client, **order)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "site", "url": "tienda.example"})
    page = client.get("/conectar").text
    assert "Te devolvemos el pago" in page and "Translation Reviewer" in page
    assert any("💸" in n and "translation-reviewer" in n for n in notes)
    second = TestClient(client.app, follow_redirects=False)
    _bl_site(monkeypatch)
    assert 'name="panel_password"' in _to_panel(second, order)


def test_an_english_bl_site_link_is_english_throughout(client, monkeypatch):
    _bl_site(monkeypatch)
    page = _to_panel(client, {"lang": "en"})
    assert "Authorize BigLobster in your panel" in page and "Your panel password" in page


def test_a_second_browser_finishing_after_the_order_provisioned_lands_on_done_silently(
        client, monkeypatch, tmp_path, notes):
    """The profile the first browser created is the order's own: never «ya tienes agentes», never 🧩."""
    calls = []

    def fake(order, session, mode, runs):
        calls.append(order["order_id"])
        _existing_profile(tmp_path, SITE, name=order["slug"])  # what the real provisioner leaves behind
        return None, "", {"profile": order["slug"], "jobs": []}
    monkeypatch.setattr(flow, "provision_site", fake)
    second = TestClient(client.app, follow_redirects=False)
    _to_choices(client)
    _to_choices(second)
    _finish(client)
    _finish(second)
    assert calls == ["ord_1"] and _session(second)["step"] == "done"
    assert "wp" not in _session(second) and "openrouter_key" not in _session(second)
    assert not any("🧩" in n for n in notes)
    assert "Ya tienes agentes" not in second.get("/conectar").text
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["status"] == "provisioned"

# ── 9. The free website (site_launch): questionnaire, pool instance, panel ──


POOL_SITE = "https://bl-blank-01.example"
ANSWERS = {"company_name": "Tienda Ejemplo SL", "sector": "Distribución", "notify_email": "dueno@tienda.example",
           "legal_name": "Tienda Ejemplo SL", "legal_id": "B12345674", "legal_address": "Rúa Nova 1, 27001 Lugo",
           "biz_city": "Lugo"}


@pytest.fixture
def launch(notes, tmp_path, monkeypatch):
    """A pool with one blank instance, the provisioner and the mail stubbed."""
    (tmp_path / rental.INSTANCES_FILENAME).write_text(json.dumps(
        {"instances": [{"site_url": POOL_SITE, "status": "free"}]}))
    state = {"runs": [], "mails": [], "outcome": None}

    def run(order, site_url, panel_password):
        state["runs"].append({"order": order, "site_url": site_url, "password": panel_password})
        return state["outcome"] or (None, "", {"profile": order.slug, "jobs": [{"job_id": "j"}],
                                               "site_setup": {"setup_completed": True}})
    monkeypatch.setattr(rental, "_run_provision", run)
    # A claimed instance is probed before and after a failure: the stubbed provisioner never sets it up.
    monkeypatch.setattr(rental, "_setup_status", lambda url: {"configured": False, "company_name": ""})

    def send(to, subject, body, **kw):
        state["mails"].append({"to": to, "subject": subject, "body": body})
        return {"sent": True, "to": maintenance_mail.mask(to), "error": None}
    monkeypatch.setattr(maintenance_mail, "send", send)
    return state


PANEL_PW = "mi-clave-de-panel-1"


def _choose_password(client, password=PANEL_PW, again=None):
    client.post("/conectar", data={"csrf": _csrf(client), "action": "password", "password": password,
                                   "password2": password if again is None else again})
    return client.get("/conectar").text


def _open_launch(client, **order):
    _open(client, site_launch=True, email="dueno@tienda.example", **order)
    return _choose_password(client)  # the first step: the panel password


def _answer(client, **answers):
    client.post("/conectar", data={"csrf": _csrf(client), "action": "questionnaire", **ANSWERS, **answers})


def _launch_to_choices(client, **order):
    _open_launch(client, **order)
    _answer(client)
    client.get("/conectar/openrouter", params={"code": "good"})


def _pool(tmp_path):
    return json.loads((tmp_path / rental.INSTANCES_FILENAME).read_text())["instances"][0]


def _screen(client, screen, direction="next", **answers):
    data = {"csrf": _csrf(client), "action": "q_step", "screen": str(screen), **answers}
    if direction == "back":
        data["dir"] = "back"
    client.post("/conectar", data=data)
    return client.get("/conectar").text


def test_a_site_launch_starts_with_the_customers_own_panel_password(client, launch):
    _open(client, site_launch=True, email="dueno@tienda.example")
    page = client.get("/conectar").text
    assert "Crea la contraseña de tu panel" in page and 'name="password2"' in page and 'name="url"' not in page
    assert "En cuatro pasos tu web y tus agentes quedan en marcha" in page
    assert "Las dos contraseñas no coinciden" in _choose_password(client, again="otra-clave-larga")
    assert "al menos 10 caracteres" in _choose_password(client, "corta")
    assert "como mucho 200" in _choose_password(client, "x" * 201)
    assert "launch_password" not in _session(client) and _session(client)["step"] == "password"
    page = _choose_password(client)
    assert _session(client)["launch_password"] == PANEL_PW and "Cuéntanos sobre tu empresa" in page


def test_a_site_launch_link_asks_the_questionnaire_not_the_site(client, launch):
    page = _open_launch(client)
    assert "Cuéntanos sobre tu empresa" in page and 'name="url"' not in page
    assert "En cuatro pasos" not in page  # the greeting was on the password step
    assert "Son 11 preguntas cortas" in page and 'name="screen" value="0"' in page
    assert ">Tu web</li>" in page and "Autorizar" not in page


def test_the_questionnaire_asks_one_question_per_screen(client, launch):
    _open_launch(client)
    page = _screen(client, 0)
    assert "Pregunta 1 de 11" in page and "¿Cómo se llama tu empresa?" in page
    assert 'name="company_name"' in page and 'name="sector"' not in page and " required" in page
    page = _screen(client, 1, company_name="Tienda Ejemplo SL")
    assert "Pregunta 2 de 11" in page
    for sector in bl_site_setup.SECTORS:
        assert f'<option value="{sector}">' in page
    page = _screen(client, 2, sector="Distribución")
    assert "¿En qué idioma quieres tu web?" in page and 'name="default_language" value="es" checked' in page
    assert 'name="lang_de"' in page and "Deutsch" in page
    assert 'name="default_language" value="fr"' in page and 'name="lang_fr"' in page and "Français" in page
    page = _screen(client, 3, default_language="es")  # Spanish alone: the site of before
    assert "¿Qué aspecto quieres para tu web?" in page and 'name="site_style" value="calida" checked' in page
    for style in site_launch.SITE_STYLES:
        assert f'src="/conectar/estilo/{style}.webp"' in page
    page = _screen(client, 4, site_style="editorial")
    assert _session(client)["questionnaire"]["site_style"] == "editorial"
    assert 'name="notify_email"' in page and 'value="dueno@tienda.example"' in page  # prefilled from the order
    for screen, key in ((5, "notify_email"), (6, "legal_name"), (7, "legal_id"), (8, "legal_address")):
        page = _screen(client, screen, **{key: ANSWERS[key]})
    assert 'name="legal_email"' in page and " required" not in page.split('name="legal_email"')[1].split(">")[0]
    page = _screen(client, 9)  # optional: empty moves on
    page = _screen(client, 10, biz_phone="+34 982 000 000")
    assert "Más datos para tu web (opcional)" in page and 'name="logo_url"' in page and 'name="biz_city"' in page
    assert 'name="default_language"' not in page and _session(client)["step"] == "questionnaire"
    _screen(client, 11, biz_city="Lugo")
    session = _session(client)
    assert session["step"] == "openrouter" and "q_screen" not in session
    assert session["order"]["contact_email"] == "dueno@tienda.example"


def test_a_required_question_left_empty_stays_on_its_screen(client, launch):
    _open_launch(client)
    _screen(client, 0)
    page = _screen(client, 1, company_name="   ")
    assert "Esta pregunta es obligatoria" in page and _session(client)["q_screen"] == 1


def test_back_keeps_what_was_typed_without_checking_it(client, launch):
    _open_launch(client)
    _screen(client, 0)
    _screen(client, 1, company_name="Tienda Ejemplo SL")
    page = _screen(client, 2, direction="back", sector="Distribución")
    assert _session(client)["q_screen"] == 1 and 'value="Tienda Ejemplo SL"' in page
    assert _session(client)["questionnaire"]["sector"] == "Distribución"
    page = _screen(client, 1, direction="back", company_name="")  # back never asks for a required answer
    assert "obligatoria" not in page and _session(client)["q_screen"] == 0


def test_a_bad_email_on_its_screen_is_refused_there(client, launch):
    _open_launch(client)
    page = _screen(client, 5, notify_email="dos@a.example, tres@b.example")
    assert "Ese correo no parece válido" in page and _session(client)["q_screen"] == 5


def test_the_language_screen_keeps_the_main_language_and_the_others(client, launch):
    _open_launch(client)
    page = _screen(client, 3, default_language="de", lang_es="1", lang_en="1", lang_de="1")
    answers = _session(client)["questionnaire"]
    assert answers["default_language"] == "de" and answers["site_languages"] == "es,en"
    page = _screen(client, 4, direction="back", site_style="calida")
    assert 'name="default_language" value="de" checked' in page and 'name="lang_en" value="1" checked' in page
    assert 'name="lang_de" value="1">' in page  # the main one is never also an «other»
    page = _screen(client, 3, default_language="it")
    assert "Revisa el sector" in page and _session(client)["q_screen"] == 3


def test_an_english_link_starts_with_english_as_the_main_language(client, launch):
    _open_launch(client, lang="en")
    page = _screen(client, 2, sector="Distribución")
    assert 'name="default_language" value="en" checked' in page and "Which language do you want your website in?" in page


def test_the_chosen_languages_reach_the_sites_first_setup(client, launch, tmp_path, monkeypatch):
    """Both go to provision() in the questionnaire, which bl_site_setup sends to /setup."""
    _open_launch(client)
    _answer(client, default_language="de", lang_es="1", lang_en="1")
    assert _session(client)["questionnaire"]["site_languages"] == "es,en"
    assert bl_site_setup.site_languages(bl_site_setup.validate_answers(_session(client)["questionnaire"])) == (
        "de", ["de", "es", "en"])


def test_french_can_be_the_main_language_or_an_extra_one(client, launch):
    _open_launch(client)
    _answer(client, default_language="fr", lang_de="1")
    assert bl_site_setup.site_languages(bl_site_setup.validate_answers(_session(client)["questionnaire"])) == (
        "fr", ["fr", "de"])
    assert site_launch._with_languages({"default_language": "de", "lang_fr": "1"})["site_languages"] == "fr"


def test_languages_picked_screen_by_screen_survive_to_the_end(client, launch):
    """The final check re-reads the stored answers, which carry site_languages and no checkbox:
    it must not fold them again into an empty list (auditor, PR 710)."""
    _open_launch(client)
    _screen(client, 0)
    _screen(client, 1, company_name=ANSWERS["company_name"])
    _screen(client, 2, sector=ANSWERS["sector"])
    _screen(client, 3, default_language="de", lang_es="1", lang_en="1")
    _screen(client, 4, site_style="calida")
    for screen, key in ((5, "notify_email"), (6, "legal_name"), (7, "legal_id"), (8, "legal_address")):
        _screen(client, screen, **{key: ANSWERS[key]})
    _screen(client, 9)
    _screen(client, 10)
    _screen(client, 11)
    session = _session(client)
    assert session["step"] == "openrouter"
    assert session["questionnaire"]["default_language"] == "de"
    assert session["questionnaire"]["site_languages"] == "es,en"


def test_every_questionnaire_field_is_on_exactly_one_screen():
    flat = [key for keys in site_launch.SCREENS for key in keys]
    assert sorted(flat) == sorted({*site_launch.REQUIRED_FIELDS, *site_launch.OPTIONAL_FIELDS})
    assert len(flat) == len(set(flat)) and site_launch.SCREENS[0] == ()
    assert set(pages.QUESTIONS["es"]) == set(pages.QUESTIONS["en"]) == {keys[0] for keys in site_launch.SCREENS[1:-1]}


@pytest.mark.parametrize(("answers", "code_text", "key"), [
    ({"company_name": ""}, "el sector, el correo y los datos legales", "company_name"),
    ({"legal_id": ""}, "razón social, NIF o CIF y domicilio fiscal", "legal_id"),
    ({"notify_email": "dos@a.example, tres@b.example"}, "Ese correo no parece válido", "notify_email"),
    ({"sector": "Astronáutica"}, "Revisa el sector", "sector"),
    ({"biz_type": "Castle"}, "Revisa el sector y el tipo de negocio", "biz_type"),
    ({"logo_url": "ftp://tienda.example/logo.png"}, "debe empezar por https://", "logo_url"),
    ({"whatsapp_number": "https://wa.me/message/ABC"}, "Ese WhatsApp no parece válido", "whatsapp_number"),
    ({"biz_phone": "971 000 000 / 600 000 000"}, "Ese teléfono no parece válido", "biz_phone"),
    ({"legal_id": "B12345678"}, "no es correcto", "legal_id"),
    ({"logo_url": "https://127.0.0.1/logo.png"}, "debe empezar por https://", "logo_url"),
])
def test_a_questionnaire_that_cannot_be_used_stays_with_its_answers(client, launch, answers, code_text, key):
    """The whole questionnaire in one post (a tab open over the deploy): the problem's screen shows."""
    _open_launch(client)
    _answer(client, **answers)
    page = client.get("/conectar").text
    session = _session(client)
    assert code_text in page and session["step"] == "questionnaire"
    assert f'name="{key}"' in page and session["questionnaire"]["biz_city"] == "Lugo"  # what they typed is kept


def test_what_the_customer_pastes_reaches_the_site_in_its_right_form(client, launch):
    """A pasted wa.me link broke every WhatsApp link of a new site (2027-01-02)."""
    _open_launch(client)
    _answer(client, whatsapp_number="https://wa.me/34600000000", biz_phone="971000000", biz_instagram="@tienda",
            legal_id="b-12345674", biz_city="LUGO", notify_email="Dueno@Tienda.example")
    session = _session(client)
    answers = session["questionnaire"]
    assert session["step"] == "openrouter" and answers["whatsapp_number"] == "34600000000"
    assert answers["biz_phone"] == "+34 971 00 00 00" and answers["legal_id"] == "B12345674"
    assert answers["biz_instagram"] == "https://www.instagram.com/tienda" and answers["biz_city"] == "Lugo"
    assert answers["notify_email"] == session["order"]["contact_email"] == "dueno@tienda.example"


@pytest.mark.parametrize(("answer", "step"), [
    (None, "questionnaire"), ((404, ""), "questionnaire"), ((200, "<h1>Hola</h1>"), "openrouter"), ((403, ""), "openrouter")])
def test_a_current_website_that_does_not_open_is_asked_again(client, launch, monkeypatch, answer, step):
    monkeypatch.setattr(flow, "host_is_public", lambda url: url.startswith("https://"))
    asked = []
    monkeypatch.setattr(flow, "public_fetch", lambda url: asked.append(url) or answer)
    _open_launch(client)
    _answer(client, old_site_url="www.tienda.example")
    page = client.get("/conectar").text
    assert asked == ["https://www.tienda.example"] and _session(client)["step"] == step
    assert ("No hemos podido abrir la web que tienes ahora" in page) == (step == "questionnaire")


def test_the_questionnaire_asks_exactly_the_schema_and_labels_it_in_both_languages():
    asked = set(site_launch.REQUIRED_FIELDS) | set(site_launch.OPTIONAL_FIELDS)
    schema = (set(bl_site_setup.REQUIRED_ANSWERS) | set(bl_site_setup.VERBATIM_FIELDS) | {"logo_url", "old_site_url"}
              | set(bl_site_setup.LANGUAGE_ANSWERS) | {"site_style"})
    assert asked == schema and set(bl_site_setup.REQUIRED_ANSWERS) <= set(site_launch.REQUIRED_FIELDS)
    assert set(site_launch.REQUIRED_FIELDS) - set(bl_site_setup.REQUIRED_ANSWERS) == set(site_launch.LEGAL_FIELDS)
    assert set(site_launch.SHOWN_OPTIONAL) <= set(site_launch.OPTIONAL_FIELDS)
    assert set(pages.FIELD_LABELS["es"]) == set(pages.FIELD_LABELS["en"]) == schema
    assert set(pages.SECTOR_NAMES_EN) == set(bl_site_setup.SECTORS)
    assert set(pages.BIZ_TYPE_NAMES["es"]) == set(pages.BIZ_TYPE_NAMES["en"]) == set(bl_site_setup.BIZ_TYPES)


def test_a_site_launch_provisions_a_pool_instance_through_the_webhooks_path(client, launch, tmp_path, notes):
    _open_launch(client, agents=["gap-hunter", "maintenance"])
    _answer(client)
    assert "Tus datos están guardados." in client.get("/conectar").text  # the OpenRouter step
    client.get("/conectar/openrouter", params={"code": "good"})
    assert "desde tu panel (Blog)" in client.get("/conectar").text
    _finish(client, publish_mode="live", runs_per_week="2")
    [run] = launch["runs"]
    order = run["order"]
    assert run["site_url"] == POOL_SITE and run["password"] == PANEL_PW  # the customer's own
    assert order.agents == ["site-setup", "gap-hunter", "maintenance"]
    assert order.questionnaire == ANSWERS and order.openrouter_key == "sk-or-v1-test"
    assert (order.runs_per_week, order.publish_mode, order.customer_lang) == (2, "live", "es")
    assert _pool(tmp_path)["status"] == "claimed" and _pool(tmp_path)["order_id"] == "ord_1"
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["status"] == "provisioned" and record["via"] == "connect" and record["site_launch"] is True
    assert record["result"]["panel_url"] == f"{POOL_SITE}/panel"
    assert not any(n.startswith("✅") for n in notes)  # a success waits for the 09:00 digest
    [mail] = launch["mails"]
    # never the password (spam, 2026-12-21): the customer chose it on the first step
    assert mail["to"] == "dueno@tienda.example" and POOL_SITE in mail["body"] and PANEL_PW not in mail["body"]
    assert "Entra con la contraseña que elegiste al empezar" in mail["body"]
    assert record["result"]["panel_password"] == PANEL_PW and record["result"]["password_chosen"] is True
    session = _session(client)
    assert session["step"] == "done" and not {"openrouter_key", "questionnaire", "launch_password"} & set(session)
    done = client.get("/conectar").text
    assert "¡Tu web está lista!" in done and f"{POOL_SITE}/panel" in done and PANEL_PW not in done
    assert "Entra con la contraseña que elegiste al empezar." in done
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened, site_launch=True)
    again = reopened.get("/conectar").text
    assert "¡Tu web está lista!" in again and PANEL_PW not in again
    assert len(launch["runs"]) == 1 and len(launch["mails"]) == 1



def test_an_empty_pool_is_never_silent_and_the_retry_finishes_it(client, launch, tmp_path, notes):
    (tmp_path / rental.INSTANCES_FILENAME).write_text(json.dumps({"instances": []}))
    _launch_to_choices(client)
    _finish(client)
    page = client.get("/conectar").text
    assert "Tu pedido está pagado" in page and "te devolvemos el pago" in page and "24 horas" not in page
    assert launch["runs"] == [] and "openrouter_key" not in _session(client)
    assert [n for n in notes if "will be retried" in n and "no_instance_available" in n]
    assert not any("pool is empty" in n for n in notes)  # one notice, not one per retry
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["pending"] is True and record["connect_inputs"]["questionnaire"] == ANSWERS
    reopened = TestClient(client.app, follow_redirects=False)
    _open(reopened, site_launch=True)
    assert "Tu pedido está pagado" in reopened.get("/conectar").text

    (tmp_path / rental.INSTANCES_FILENAME).write_text(json.dumps(
        {"instances": [{"site_url": POOL_SITE, "status": "free"}]}))
    import asyncio

    outcome = asyncio.run(site_launch.retry("ord_1"))
    assert outcome["status"] == "provisioned" and outcome["emailed"] == "d***@tienda.example"
    assert launch["runs"][0]["order"].openrouter_key == "sk-or-v1-test"
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["status"] == "provisioned" and "connect_inputs" not in record
    assert "¡Tu web está lista!" in client.get("/conectar").text  # the waiting page moves on by itself
    final = TestClient(client.app, follow_redirects=False)
    _open(final, site_launch=True)
    assert "¡Tu web está lista!" in final.get("/conectar").text


def test_a_site_launch_retry_cut_short_keeps_what_the_customer_gave(client, launch, monkeypatch, tmp_path, notes):
    import asyncio
    import time

    from hermes_cli.bl_connect import pending

    launch["outcome"] = ("site_setup_failed", "the instance answered 500", None)
    _launch_to_choices(client)
    _finish(client)
    record = _cut_short(tmp_path, monkeypatch, lambda: site_launch.retry("ord_1"))
    assert record["pending"] and record["connect_inputs"]["questionnaire"] == ANSWERS

    launch["outcome"] = None
    orders = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())
    long_ago = int(time.time()) - rental.STALE_IN_PROGRESS_SECONDS
    orders["ord_1"].update(started_at=long_ago, last_try_at=long_ago)
    (tmp_path / rental.ORDERS_FILENAME).write_text(json.dumps(orders))
    assert any("automatic retry" in a for a in asyncio.run(pending.sweep()))
    record = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert record["status"] == "provisioned" and not {"pending", "connect_inputs"} & set(record)


def test_a_failed_site_launch_releases_its_instance_and_comes_to_us(client, launch, tmp_path, notes):
    launch["outcome"] = ("site_setup_failed", "the instance answered 500", None)
    _launch_to_choices(client)
    _finish(client)
    assert _pool(tmp_path)["status"] == "free"
    assert "Tu pedido está pagado" in client.get("/conectar").text
    assert any("will be retried" in n and "Site Launch" in n for n in notes)
    assert json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]["pending"] is True


def test_a_failed_site_launch_does_not_promise_the_chat(client, launch):
    """Canary 2026-12-16: the website failed, yet the page said the chat would be up in minutes."""
    launch["outcome"] = ("site_setup_failed", "the instance answered 500", None)
    _launch_to_choices(client, agents=["gap-hunter", "chat-assistant"])
    _finish(client)
    page = client.get("/conectar").text
    assert "Tu pedido está pagado" in page and "Tu chat se configura solo cuando tu web esté lista" in page
    assert "Tu chat aparece en tu web en unos minutos" not in page


def test_a_bad_key_of_the_customers_own_stays_on_the_last_step(client, launch, tmp_path):
    launch["outcome"] = ("invalid_api_key", "OpenRouter said no", None)
    _launch_to_choices(client)
    _finish(client)
    assert _session(client)["step"] == "openrouter" and _pool(tmp_path)["status"] == "free"
    assert "Vuelve a conectar OpenRouter" in client.get("/conectar").text


BUDGET = "Model 'm' is not callable on this key: HTTP 403 — Workspace daily budget of $2.00 exceeded"


def test_a_spending_limit_keeps_the_key_and_the_last_step(client, launch, tmp_path):
    """Smart Servicios, 2026-12-21: a workspace's daily budget read as «tu clave no funciona», and
    each reconnection minted another key under the same budget."""
    launch["outcome"] = ("openrouter_budget", BUDGET, None)
    _launch_to_choices(client)
    _finish(client)
    session = _session(client)
    assert session["step"] == "choices" and session["openrouter_key"] == "sk-or-v1-test"
    page = client.get("/conectar").text
    assert "límite de gasto" in page and "Vuelve a conectar OpenRouter" not in page
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["code"] == "openrouter_budget" and "Workspace daily budget" in order["detail"]
    launch["outcome"] = None  # the customer raised the limit: the same key, the same button
    _finish(client)
    assert _session(client)["step"] == "done" and launch["runs"][-1]["order"].openrouter_key == "sk-or-v1-test"


def test_the_refusal_is_recorded_without_the_key(client, launch, tmp_path):
    launch["outcome"] = ("invalid_api_key", "HTTP 401 — sk-or-v1-abcdef123 is not valid", None)
    _launch_to_choices(client)
    _finish(client)
    order = json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"]
    assert order["code"] == "invalid_api_key" and "HTTP 401" in order["detail"] and "abcdef123" not in order["detail"]


def test_a_spending_limit_shows_when_openrouter_is_connected(client, launch):
    KEY_CHECK["sk-or-v1-test"] = ("openrouter_budget", BUDGET)
    _launch_to_choices(client)
    session = _session(client)
    assert session["step"] == "choices" and session["openrouter_key"] == "sk-or-v1-test"
    assert "límite de gasto" in client.get("/conectar").text


def test_a_key_that_cannot_call_the_model_is_asked_again_when_connected(client, launch):
    KEY_CHECK["sk-or-v1-test"] = ("invalid_api_key", "HTTP 401 — User not found")
    _launch_to_choices(client)
    session = _session(client)
    assert session["step"] == "openrouter" and "openrouter_key" not in session
    assert "Vuelve a conectar OpenRouter" in client.get("/conectar").text


def test_the_email_question_no_longer_promises_the_password():
    for lang in ("es", "en"):
        hint = " ".join(pages.QUESTIONS[lang]["notify_email"]).lower()
        assert "contraseña" not in hint and "password" not in hint


def test_a_panel_email_that_does_not_leave_reaches_the_ceo(client, launch, monkeypatch, notes):
    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: {
        "sent": False, "to": None, "error": "smtp_not_configured", "detail": None})
    _launch_to_choices(client)
    _finish(client)
    done = client.get("/conectar").text
    assert "Entra con la contraseña que elegiste al empezar." in done
    assert any("did not leave (smtp_not_configured" in n for n in notes)
    assert not any(launch["runs"][0]["password"] in n for n in notes)


def test_a_session_from_before_the_password_step_still_gets_its_generated_password(monkeypatch):
    """A tab opened before the deploy has no chosen password: the webhook generates one, and the
    e-mail and the done page carry it as before, or the customer could never sign in."""
    sent = []
    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: sent.append(body) or {
        "sent": True, "to": "d***@tienda.example", "error": None})
    order = {"order_id": "ord_9", "client_name": "Tienda", "agents": [], "site_launch": True}
    payload = {"site_url": POOL_SITE, "panel_url": f"{POOL_SITE}/panel", "panel_password": "generada-123"}
    site_launch.send_panel_email(order, {"notify_email": "dueno@tienda.example"}, payload)
    site_launch.send_panel_email(order, {"notify_email": "dueno@tienda.example"}, payload, chosen=True)
    assert "Contraseña: generada-123" in sent[0] and "generada-123" not in sent[1]
    record = {"status": "provisioned", "result": {**payload, "site_launch": True}}
    assert routes._done_facts(record)["panel_password"] == "generada-123"
    record["result"]["password_chosen"] = True
    assert "panel_password" not in routes._done_facts(record)


def test_an_english_site_launch_is_english_throughout(client, launch):
    page = _open_launch(client, lang="en")
    assert "Tell us about your company" in page and ">Start</button>" in page
    page = _screen(client, 1, company_name="Tienda Ejemplo SL")
    assert "Question 2 of 11" in page and ">Distribution</option>" in page and 'value="Distribución"' in page
    page = _screen(client, 10)  # the last optional question, left empty
    assert "More details for your site (optional)" in page and "Last of 11, optional" in page
    _answer(client)
    client.get("/conectar/openrouter", params={"code": "good"})
    _finish(client)
    assert launch["runs"][0]["order"].customer_lang == "en"
    assert "Your BigLobster website is ready" == launch["mails"][0]["subject"]
    assert "Your website is ready!" in client.get("/conectar").text


def test_a_site_launch_link_takes_bl_site_agents_and_refuses_unknown_ones(client, launch, notes):
    assert "Cuéntanos sobre tu empresa" in _open_launch(client, agents=["translation-reviewer", "seo"])
    other = TestClient(client.app, follow_redirects=False)
    _open(other, site_launch=True, agents=["made-up-agent"])  # the free website still goes on, the agent refunded
    assert _session(other)["step"] == "password" and _session(other)["unavailable"] == ["Made Up Agent"]
    assert any("💸" in n and "made-up-agent" in n for n in notes)


def test_the_retry_script_never_prints_the_password_and_refuses_what_is_not_pending(notes):
    import asyncio

    from scripts import bl_site_launch_retry

    printed = bl_site_launch_retry.summary({"status": "provisioned", "payload": {
        "panel_password": "secreto", "panel_url": "https://x/panel", "site_url": "https://x"}})
    assert "secreto" not in json.dumps(printed) and printed["panel_url"] == "https://x/panel"
    assert asyncio.run(site_launch.retry("nope"))["code"] == "not_pending"


def test_the_hand_made_link_refuses_agents_that_race_each_other(notes):
    """Second sign-up test, 2026-12-20: onboarding-content in a Site Launch link (site-setup) failed at the end."""
    from scripts.bl_connect_link import build_link

    with pytest.raises(ValueError, match="site-setup"):
        build_link("o1", "bl-x", "X", ["onboarding-content"], 2, 7, site_launch=True)
    with pytest.raises(ValueError):
        build_link("o2", "bl-y", "Y", ["site-setup", "onboarding-content"], 2, 7)


def test_the_hand_made_link_can_be_a_site_launch(notes):
    from scripts.bl_connect_link import build_link

    link = build_link("o1", "bl-x", "X", ["translation-reviewer"], 2, 7, site_launch=True)
    assert order_link.verify(parse_qs(urlparse(link).query)["o"][0])["site_launch"] is True
    # The shop sends chat-assistant under agents and the page sets it up itself (chat.split).
    chat_link = build_link("o1", "bl-x", "X", ["gap-hunter", "chat-assistant"], 2, 7, site_launch=True)
    assert order_link.verify(parse_qs(urlparse(chat_link).query)["o"][0])["agents"] == ["gap-hunter", "chat-assistant"]
    with pytest.raises(ValueError):
        build_link("o1", "bl-x", "X", ["no-such-agent"], 2, 7, site_launch=True)


def test_a_site_launch_token_matches_biglobsters_byte_for_byte():
    """The same vector is pinned in biglobster scripts/connect-link.test.mjs (a free-website pack)."""
    payload = {"order_id": "cs_test_pack9Z", "slug": "bl-ana-garcia-7c1d", "client_name": "Ana García · Ñ",
               "agents": ["gap-hunter", "seo", "maintenance"], "exp": 1767225600, "email": "ana@tienda.es",
               "lang": "es", "manual": ["chat-assistant"], "site_launch": True}
    assert order_link.mint(payload, b"test-secret-not-real") == (
        "eyJvcmRlcl9pZCI6ImNzX3Rlc3RfcGFjazlaIiwic2x1ZyI6ImJsLWFuYS1nYXJjaWEtN2MxZCIsImNsaWVudF9uYW1lIjoiQW5hIEdhcmPDrWEgwrcgw5EiLCJhZ2VudHMiOlsiZ2FwLWh1bnRlciIsInNlbyIsIm1haW50ZW5hbmNlIl0sImV4cCI6MTc2NzIyNTYwMCwiZW1haWwiOiJhbmFAdGllbmRhLmVzIiwibGFuZyI6ImVzIiwibWFudWFsIjpbImNoYXQtYXNzaXN0YW50Il0sInNpdGVfbGF1bmNoIjp0cnVlfQ"
        ".5CV_AhufMkPm4Cqi-Y2AmS4NAFlYE96fw2wqugbIaQA")


def test_biglobsters_site_launch_agents_all_run_on_a_fresh_bl_site():
    """biglobster src/connect-link.js SITE_LAUNCH_AGENT_BY_SKU sends these keys."""
    assert flow.unsupported_agents(["gap-hunter", "seo", "maintenance", "content-updater", "infographic",
                                    "geo-scout"], "bl-site") == []


def test_a_second_browser_finishing_while_the_order_is_provisioning_changes_nothing(
        client, monkeypatch, tmp_path, notes):
    """The profile a running provision just created is not «another profile» for the site."""
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client)
    _existing_profile(tmp_path, SITE, name="bl-tienda")
    claim = {"status": "in_progress", "started_at": int(time.time()), "via": "connect"}
    (tmp_path / rental.ORDERS_FILENAME).write_text(json.dumps({"ord_1": claim}))
    _finish(client)
    assert calls == [] and not any("🧩" in n for n in notes)
    assert json.loads((tmp_path / rental.ORDERS_FILENAME).read_text())["ord_1"] == claim
    assert _session(client)["step"] == "choices"
    assert "Ya estamos preparando tus agentes" in client.get("/conectar").text


def test_an_over_long_panel_password_is_refused_not_truncated(client, monkeypatch):
    _bl_site(monkeypatch)
    login = _Login(200, b'{"token": "jwt"}')
    monkeypatch.setattr(flow, "_open", login)
    monkeypatch.setattr(flow, "check_bl_site", _REAL_CHECK_BL_SITE)  # _bl_site stubbed it
    _to_panel(client)
    client.post("/conectar", data={"csrf": _csrf(client), "action": "panel", "panel_password": "x" * 250})
    assert login.seen == [] and _session(client)["step"] == "site"
    assert "Tu panel no acepta esa contraseña" in client.get("/conectar").text


def test_a_restart_in_a_site_launch_goes_back_to_the_questionnaire_not_a_site(client, launch):
    _open_launch(client)
    _answer(client)
    client.post("/conectar", data={"csrf": _session(client)["csrf"], "action": "restart"})  # a forged form
    session = _session(client)
    assert session["step"] == "questionnaire" and "pkce_verifier" not in session
    page = client.get("/conectar").text
    assert 'name="url"' not in page and session["questionnaire"]["company_name"] == "Tienda Ejemplo SL"


def test_a_site_launch_with_the_receptionist_names_it_and_its_call_cost(client, launch):
    """The receptionist is set up by the page itself, so the order is still «alone» for the
    provisioner; the words must not read as a website-only order."""
    _open(client, site_launch=True, email="dueno@tienda.example", agents=["ai-receptionist"])
    page = client.get("/conectar").text
    assert "En cuatro pasos quedan en marcha tu web y tu recepcionista telefónica." in page
    _choose_password(client)
    _answer(client)
    openrouter = client.get("/conectar").text
    assert "cada llamada se paga por minuto de conversación" in openrouter
    client.get("/conectar/openrouter", params={"code": "good"})
    choices = client.get("/conectar").text
    assert "Ponerlo todo en marcha" in choices and "preparamos tu recepcionista telefónica" in choices
    assert "Poner en marcha mi web" not in choices


def test_a_site_launch_without_the_receptionist_never_mentions_calls(client, launch):
    _open_launch(client, agents=[], manual=["website-launch"])
    _answer(client)
    assert "llamada" not in client.get("/conectar").text


def test_a_site_launch_sold_alone_is_a_valid_order_with_nothing_to_choose(client, launch):
    """BigLobster's ``agent-website-launch`` with no add-on: no agents, ``website-launch`` in manual."""
    _open(client, site_launch=True, email="dueno@tienda.example", agents=[], manual=["website-launch"])
    page = client.get("/conectar").text
    assert "En cuatro pasos tu web queda en marcha." in page and "tus agentes" not in page
    _choose_password(client)
    _answer(client)
    client.get("/conectar/openrouter", params={"code": "good"})
    choices = client.get("/conectar").text
    assert "Poner en marcha mi web" in choices and 'name="runs_per_week"' not in choices
    assert 'name="publish_mode"' not in choices and 'name="fal_key"' not in choices
    client.post("/conectar", data={"csrf": _csrf(client), "action": "finish"})
    [run] = launch["runs"]
    assert run["order"].agents == ["site-setup"]
    done = client.get("/conectar").text
    assert "¡Tu web está lista!" in done and run["password"] not in done
    assert "activamos" not in done and "Escribirán" not in done  # no «Site Launch lo activamos nosotros»
    [mail] = launch["mails"]
    assert "tus agentes" not in mail["body"] and "a partir de tus respuestas.\n" in mail["body"]
    # the next step, the customer's own domain (domain.py): a link of its own, on the page and in the e-mail
    assert "/conectar/dominio?o=" in done and "/conectar/dominio?o=" in mail["body"]
    token = mail["body"].split("/conectar/dominio?o=")[1].split()[0]
    assert order_link.verify_domain(token)["order_id"] == run["order"].order_id and order_link.verify(token) is None
    assert site_launch.alone({"site_launch": True, "agents": []})
    assert not site_launch.alone({"site_launch": True, "agents": ["seo"]})


def test_a_site_launch_with_agents_still_names_the_ones_we_activate_by_hand(client, launch):
    _open_launch(client, agents=["seo"], manual=["website-launch", "product-sheet-writer"])
    assert pages.manual_names(_session(client)["order"]) == ["Product Sheet Writer"]
    assert pages.manual_names({"manual": ["website-launch"]}) == ["Site Launch"]  # not a Site Launch link


# ── 9. One screen per service after the done page (guides.py) ───────────────

def test_the_done_page_lists_each_service_and_each_has_its_own_screen(client, monkeypatch, notes):
    calls = []
    _stub_provision(monkeypatch, calls)
    _to_choices(client, {"agents": ["maintenance", "gap-hunter", "geo-scout"]})
    _finish(client)
    page = client.get("/conectar").text
    assert "Tus servicios, uno a uno" in page
    order = [page.index(f"/conectar?g={key}") for key in ("gap-hunter", "geo-scout", "maintenance")]
    assert order == sorted(order)  # gap-hunter first: guides.ORDER, not the order link's
    first = client.get("/conectar", params={"g": "gap-hunter"}).text
    assert "Content Gap Hunter" in first and "1 de 3" in first and "en tu WordPress, en Entradas" in first
    assert "3 veces por semana" in first and "Siguiente: Off-Site GEO Scout" in first
    assert "Nada. Ya está trabajando" in first and "youtube" not in first.lower()
    scout = client.get("/conectar", params={"g": "geo-scout"}).text
    assert "date de alta en los sitios que te propone" in scout
    last = client.get("/conectar", params={"g": "maintenance"}).text
    assert "Volver al resumen" in last and "TEST:" not in last  # the TEST e-mails are bl-site only


def test_a_screen_of_a_service_the_order_lacks_shows_the_done_page(client, monkeypatch, notes):
    _stub_provision(monkeypatch, [])
    _to_choices(client)
    _finish(client)
    page = client.get("/conectar", params={"g": "voice"}).text
    assert "Recepcionista" not in page and "Tus agentes ya están trabajando" in page


def test_a_screen_is_only_for_a_done_order(client, notes):
    _open(client)
    assert "Content Gap Hunter" not in client.get("/conectar", params={"g": "gap-hunter"}).text


def test_an_order_link_can_open_one_screen_directly(client, notes):
    response = client.get("/conectar", params={"o": _token(), "g": "gap-hunter"})
    assert response.status_code == 303 and response.headers["location"] == "/conectar?g=gap-hunter"
    odd = client.get("/conectar", params={"o": _token(), "g": "../x"})
    assert odd.headers["location"] == "/conectar"


def test_a_video_shows_only_for_an_https_youtube_link(client, monkeypatch, tmp_path, notes):
    from hermes_cli.bl_connect import guides

    _stub_provision(monkeypatch, [])
    _to_choices(client)
    _finish(client)
    videos = tmp_path / guides.VIDEOS_FILENAME
    videos.write_text(json.dumps({"gap-hunter": {"es": "https://evil.example/x"}}))
    assert "Ver el vídeo" not in client.get("/conectar", params={"g": "gap-hunter"}).text
    videos.write_text(json.dumps({"gap-hunter": {"es": "https://youtu.be/abc123", "en": "http://youtu.be/x"}}))
    page = client.get("/conectar", params={"g": "gap-hunter"}).text
    assert 'href="https://youtu.be/abc123"' in page and "Ver el vídeo en YouTube" in page
    assert guides.video_for("gap-hunter", "en") is None
    videos.write_text("{broken")
    assert guides.video_for("gap-hunter", "es") is None


def test_every_service_has_its_texts_in_both_languages():
    from hermes_cli.bl_connect import guides

    for key in guides.ORDER:
        for lang in ("es", "en"):
            for bl_site in (True, False):
                parts = guides.parts(key, lang, bl_site)
                assert parts["name"] and parts["what"] and parts["when"] and "{" not in parts["when"]


def test_the_openrouter_step_explains_the_steps_and_the_spend(client, notes):
    _approve(client)
    page = client.get("/conectar").text
    assert "openrouter.ai/settings/credits" in page and "Add credits" in page and "¿Cuánto vas a gastar?" in page and "Límite recomendado" in page
    assert "Recepcionista telefónica" not in page  # its minutes only when the order has it
    assert page.index("Conectar OpenRouter</a>") < page.index("¿Cuánto vas a gastar?")


def test_starting_answers_at_once_and_the_setup_runs_after_the_response(client, monkeypatch, notes):
    """A Site Launch takes minutes: held inside the request, a proxy cut it with a 502."""
    ran = []

    async def later(session_id):
        ran.append(session_id)

    monkeypatch.setattr(routes, "_launch", later)
    _stub_provision(monkeypatch, [])
    _to_choices(client)
    response = _finish(client)
    assert response.status_code == 303 and ran == [client.cookies.get(sessions.COOKIE)]
    page = client.get("/conectar").text
    assert "Estamos poniéndolo todo en marcha" in page and 'http-equiv="refresh"' in page
    assert _session(client)["step"] == "launching"
    again = client.post("/conectar", data={"csrf": _session(client)["csrf"], "action": "finish",
                                           "publish_mode": "draft", "runs_per_week": "3"})
    assert again.status_code == 303 and len(ran) == 1  # a second press queues nothing


def test_a_setup_that_crashes_after_the_response_never_leaves_the_page_spinning(client, monkeypatch, notes):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(flow, "provision_site", boom)
    _to_choices(client)
    _finish(client)
    session = _session(client)
    assert session["step"] != "launching" and "launch_form" not in session
    assert "Estamos poniéndolo todo en marcha" not in client.get("/conectar").text


def test_a_launching_page_whose_setup_was_lost_goes_back_after_half_an_hour(client, monkeypatch, notes):
    async def lost(session_id):
        return None

    monkeypatch.setattr(routes, "_launch", lost)
    _to_choices(client)
    _finish(client)
    sid = client.cookies.get(sessions.COOKIE)
    session = _session(client)
    session["launching_since"] -= routes.LAUNCH_GIVE_UP + 1
    sessions.save(sid, session)
    page = client.get("/conectar").text
    assert _session(client)["step"] == "choices" and "No hemos podido terminar la puesta en marcha" in page


def test_screens_the_customer_enters_have_a_back_link(client, monkeypatch, notes):
    from starlette.requests import Request

    _stub_provision(monkeypatch, [])
    _to_choices(client, {"agents": ["gap-hunter", "maintenance"]})
    _finish(client)
    first = client.get("/conectar", params={"g": "gap-hunter"}).text
    assert '<p class="back"><a href="/conectar">← Volver</a></p>' in first
    second = client.get("/conectar", params={"g": "maintenance"}).text
    assert 'href="/conectar?g=gap-hunter">← Volver' in second

    def request(cookie):
        headers = [(b"cookie", f"{sessions.COOKIE}={cookie}".encode())] if cookie else []
        return Request({"type": "http", "headers": headers})

    sid = client.cookies.get(sessions.COOKIE)
    assert routes.back_to_connect(request(sid), "ord_1") == "/conectar"
    assert routes.back_to_connect(request(sid), "ord_1", "chat") == "/conectar"  # no chat in this order
    assert routes.back_to_connect(request(sid), "ord_2") is None  # another order's page
    assert routes.back_to_connect(request(None), "ord_1") is None  # opened from an e-mail


def test_a_site_launch_writes_to_the_questionnaires_address_not_the_buyers(client, launch, tmp_path):
    """Test order 2026-12-20: the chat and receptionist mails went to the link's address and the panel
    mail to the one typed in the questionnaire. Every mail now goes to the typed one."""
    from hermes_cli.bl_connect import chat, voice

    _open(client, site_launch=True, email="comprador@pago.example",
          agents=["gap-hunter", "chat-assistant", "ai-receptionist"])
    _choose_password(client)
    _answer(client, notify_email="avisos@tienda.example")
    client.get("/conectar/openrouter", params={"code": "good"})
    _finish(client)
    assert launch["mails"][0]["to"] == "avisos@tienda.example"
    assert json.loads((tmp_path / chat.CHAT_FILENAME).read_text())["chats"]["ord_1"]["email"] == "avisos@tienda.example"
    assert json.loads((tmp_path / voice.VOICE_FILENAME).read_text())["voices"]["ord_1"]["email"] == "avisos@tienda.example"
    assert flow._report_email({"email": "comprador@pago.example", "contact_email": "no es un correo"}) == "comprador@pago.example"


def test_a_site_launch_gives_the_user_guide_on_the_page_and_by_mail(client, launch):
    from hermes_cli.bl_connect import guides

    _launch_to_choices(client)
    _finish(client)
    done = client.get("/conectar").text
    url = "https://biglobster.top/guia-uso.pdf"
    assert f'<a href="{url}" rel="noreferrer">descarga la guía de uso (PDF)</a>' in done
    assert f"Guía de uso de tu web y su panel (PDF):\n{url}" in launch["mails"][0]["body"]
    assert guides.user_guide_url("es") == url


def test_an_english_site_launch_gets_the_english_guide(client, launch):
    _launch_to_choices(client, lang="en")
    _finish(client)
    url = "https://biglobster.top/user-guide.pdf"
    assert f"User guide for your website and its panel (PDF):\n{url}" in launch["mails"][0]["body"]
    assert f'<a href="{url}" rel="noreferrer">download the user guide (PDF)</a>' in client.get("/conectar").text


def test_a_look_preview_is_served_for_the_five_styles_only(client):
    for style in site_launch.SITE_STYLES:
        answer = client.get(f"/conectar/estilo/{style}.webp")
        assert answer.status_code == 200 and answer.headers["content-type"] == "image/webp"
        assert answer.content[:4] == b"RIFF" and answer.content[8:12] == b"WEBP"
    assert client.get("/conectar/estilo/..%2Froutes.webp").status_code == 404
    assert client.get("/conectar/estilo/other.webp").status_code == 404
    assert set(site_launch.SITE_STYLES) == set(bl_site_setup.SITE_STYLES) == set(pages.STYLE_NAMES["es"])


def test_an_unknown_look_stays_on_its_screen(client, launch):
    _open_launch(client)
    page = _screen(client, 4, site_style="brutalist")
    assert "Revisa el sector" in page and _session(client)["q_screen"] == 4
