"""The Chat Assistant's self-install (``hermes_cli/bl_connect/chat.py``), end to end.

The connect page takes the order, the sites runner is faked through the real signed ops routes
(``bl_site_ops``), and the site (home page, bl-site panel) through ``flow.public_fetch`` and
``domain._json_call``. Nothing here reaches the network.
"""

import asyncio
import hashlib
import hmac
import json
import re
import time
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_chat_registry, bl_site_ops
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, flow, notices, order_link, pages, routes, sessions
from tools import maintenance_mail

LINK_SECRET = "test-webhook-secret"
RUNNER_SECRET = "runner-secret-test"
WP = "https://tienda.example"
BL = "https://web.cliente.example"
BOT_TOKEN = "botTokenAbc123xyz789"
WEBSITE_TOKEN = "WebTok123abc"
CHATWOOT = "https://chat.biglobster.top"
DAY = 86400


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, LINK_SECRET)
    monkeypatch.setenv(bl_site_ops.SECRET_ENV_VAR, RUNNER_SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "https://hermes.test")
    # "notices": the panel's answer to POST /api/site/notices; 404 is a site older than 1.46.0.
    state = {"ceo": [], "mails": [], "home": {}, "panel": [], "version": "1.39.0", "notices": 404, "tmp": tmp_path}
    monkeypatch.setattr(rental, "_notify_ceo",  # the new-order ping is notices.py's, pinned there
                        lambda text: text.startswith("🔔 Pedido nuevo") or state["ceo"].append(text))
    monkeypatch.setattr(flow, "redeem_openrouter_code", lambda code, verifier: "sk-or-v1-customer")
    monkeypatch.setattr(flow, "check_wordpress", lambda url, user, pw: ([], ["live", "draft"]))
    monkeypatch.setattr(flow, "check_bl_site", lambda url, password: None)
    monkeypatch.setattr(flow, "registry_automation_key", lambda url: "auto-key")
    monkeypatch.setattr(flow, "public_fetch", lambda url: (200, state["home"].get(url.rstrip("/"), "<html></html>")))

    def send(to, subject, body, **kw):
        state["mails"].append({"to": to, "subject": subject, "body": body})
        return {"sent": True, "to": to, "error": None}
    monkeypatch.setattr(maintenance_mail, "send", send)

    def panel(method, url, body=None, headers=None, **kw):
        state["panel"].append({"method": method, "url": url, "body": body, "headers": headers})
        if url.endswith("/api/auth/login"):
            return 200, {"token": "panel-token"}
        if url.endswith("/api/site/status"):
            return 200, {"version": state["version"]}
        if url.endswith("/api/site/texts"):
            return 200, {"success": True}
        if url.endswith("/api/site/notices"):
            return state["notices"], ({"success": True} if state["notices"] == 200 else None)
        return 404, {}
    monkeypatch.setattr(domain, "_json_call", panel)
    return state


@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(bl_site_ops.router)
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def _profile(tmp_path, name, **values):
    home = tmp_path / "profiles" / name
    home.mkdir(parents=True, exist_ok=True)
    (home / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    return name


def _env_of(tmp_path, name):
    lines = (tmp_path / "profiles" / name / ".env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line)


def _detect(monkeypatch, platform, url):
    monkeypatch.setattr(flow, "detect_site", lambda typed: {
        "platform": platform, "site_url": url, "problem": None,
        "authorize": f"{url}/wp-admin/authorize-application.php" if platform == "wordpress" else None})


def _stub_provision(monkeypatch, env, platform, url):
    def fake(order, session, mode, runs):
        values = {"BL_SITE_URL": url, "OPENROUTER_API_KEY": session["openrouter_key"]}
        if platform == "bl-site":
            values["BL_SITE_PANEL_PASSWORD"] = session["panel_password"]
        _profile(env["tmp"], order["slug"], **values)
        return None, "", {"profile": order["slug"], "jobs": [{"name": f"{order['slug']}-seo"}]}
    monkeypatch.setattr(flow, "provision_site", fake)


def _order(**overrides):
    return {"order_id": "ord_c", "slug": "bl-tienda", "client_name": "Tienda Ejemplo", "email": "ana@tienda.example",
            "agents": ["seo", "chat-assistant"], "runs_per_week": 2, "exp": int(time.time()) + 3600, **overrides}


def _csrf(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/conectar").text).group(1)


def _post(client, **form):
    return client.post("/conectar", data={"csrf": _csrf(client), **form})


def _session(client):
    return sessions.load(client.cookies.get(sessions.COOKIE))


def _connect(client, platform, **order):
    """The page up to the step after the site's proof."""
    assert client.get("/conectar", params={"o": order_link.mint(_order(**order))}).status_code == 303
    _post(client, action="site", url="tienda.example")
    if platform == "wordpress":
        link = re.search(r'class="button" href="([^"]+)"', client.get("/conectar").text).group(1).replace("&amp;", "&")
        state = parse_qs(urlparse(link).query)["success_url"][0].split("s=")[1]
        client.get("/conectar/wp", params={"s": state, "site_url": WP, "user_login": "ana",
                                           "password": "abcd efgh ijkl mnop"})
    else:
        _post(client, action="panel", panel_password="panel-secreto")


def _finish(client):
    if _session(client)["step"] == "openrouter":
        client.get("/conectar/openrouter", params={"code": "good"})
    return _post(client, action="finish", publish_mode="draft", runs_per_week="2")


def _signed(body):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(RUNNER_SECRET.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"content": raw, "headers": {"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"}}


def _runner(client, ok=True, **report):
    """The sites runner's round: take the chat task, report it."""
    tasks = [t for t in client.post("/api/bl/ops/pending", **_signed({})).json()["tasks"]
             if t["type"] == "create_chat_inbox"]
    assert len(tasks) == 1
    body = {"id": tasks[0]["id"], "ok": ok}
    body.update({"account_id": "7", "inbox_id": "12", "website_token": WEBSITE_TOKEN, "base_url": CHATWOOT,
                 "agent_bot_token": BOT_TOKEN, **report} if ok else {"error": "Chatwoot POST /platform/api/v1/accounts answered 500"})
    assert client.post("/api/bl/ops/result", **_signed(body)).status_code == 200
    return tasks[0]


def _sweep(now=None):
    return asyncio.run(chat.sweep(now))


def _record(order_id="ord_c"):
    return rental._load_state(chat.CHAT_FILENAME)["chats"][order_id]


def _registry():
    return rental._load_state(bl_chat_registry.REGISTRY_FILENAME).get("entries", {})


# ── order links ─────────────────────────────────────────────────────────────

def test_the_chat_is_split_off_the_order_from_either_list():
    assert chat.split({"agents": ["seo", "chat-assistant"], "manual": ["x"]}) == (
        {"agents": ["seo"], "manual": ["x"]}, True)
    assert chat.split({"agents": [], "manual": ["chat-assistant", "x"]}) == ({"agents": [], "manual": ["x"]}, True)
    order = {"agents": ["seo"]}
    assert chat.split(order) == (order, False)
    assert "chat-assistant" not in pages.MANUAL_AGENT_NAMES


# ── WordPress ───────────────────────────────────────────────────────────────

def test_a_wordpress_order_gets_its_inbox_bot_entry_snippet_and_reminders(client, env, monkeypatch):
    _detect(monkeypatch, "wordpress", WP)
    _stub_provision(monkeypatch, env, "wordpress", WP)
    _connect(client, "wordpress")
    _finish(client)
    assert _session(client)["step"] == "done" and _record()["status"] == "creating"
    assert "Estamos preparando tu chat" in client.get("/conectar").text

    task = _runner(client)
    assert task["site_url"] == WP and task["customer_email"] == "ana@tienda.example"
    secret = _record()["webhook_secret"]
    assert task["bot_webhook_url"] == chat.BOT_WEBHOOK + secret and len(secret) >= 32
    now = int(time.time())
    assert _sweep(now) == []

    rec = _record()
    assert rec["status"] == "created" and rec["website_token"] == WEBSITE_TOKEN and rec["done"]["registry"]
    knowledge = _env_of(env["tmp"], "bl-tienda")[chat.KNOWLEDGE_ENV]
    assert re.fullmatch(r"[0-9a-f]{64}", knowledge)
    assert _registry()["7"] == {"profile": "bl-tienda", "updated_at": _registry()["7"]["updated_at"], "entry": {
        "siteUrl": WP, "openrouterApiKey": "sk-or-v1-customer", "alertEmail": "ana@tienda.example",
        "companyName": "Tienda Ejemplo", "webhookSecret": secret, "agentBotToken": BOT_TOKEN, "enabled": True,
        "knowledgeUrl": "https://hermes.test/api/bl/knowledge?client=bl-tienda", "knowledgeToken": knowledge}}
    # the bot token lives in the registry only now
    for name in (bl_site_ops.OPS_FILENAME, chat.CHAT_FILENAME):
        assert BOT_TOKEN not in (env["tmp"] / name).read_text()
    assert BOT_TOKEN not in json.dumps(bl_site_ops.status())

    [ready] = env["mails"]
    assert ready["to"] == "ana@tienda.example" and "WPCode" in ready["body"]
    assert f"websiteToken: '{WEBSITE_TOKEN}'" in ready["body"] and f'BASE_URL="{CHATWOOT}"' in ready["body"]
    assert "/conectar/reglas?o=" in ready["body"] and "escríbele sus reglas aquí" in ready["body"]
    page = client.get("/conectar").text
    assert "Tu chat está listo" in page and WEBSITE_TOKEN in page and "WPCode" in page

    _sweep(now + DAY)
    assert len(env["mails"]) == 1  # nothing before day 3
    _sweep(now + 3 * DAY + 60)
    _sweep(now + 3 * DAY + 600)  # once
    assert len(env["mails"]) == 2 and "Falta pegar" in env["mails"][1]["subject"]
    assert "/conectar/reglas?o=" not in env["mails"][1]["body"]
    _sweep(now + 10 * DAY + 60)
    assert len(env["mails"]) == 3 and _record()["reminded"] == [3, 10]

    env["home"][WP] = f"<script>websiteToken: '{WEBSITE_TOKEN}'</script>"
    _sweep(now + 11 * DAY)
    assert _record()["status"] == "live" and len(env["mails"]) == 3
    assert "Tu chat ya aparece en tu web" in client.get("/conectar").text
    _sweep(now + 30 * DAY)  # a live chat is done: no stuck alert, no mail
    assert len(env["mails"]) == 3 and not env["ceo"]


def test_a_knowledge_token_already_in_the_profile_is_kept(env):
    _profile(env["tmp"], "p1", BL_SITE_URL=WP, CHAT_KNOWLEDGE_TOKEN="a" * 64)
    assert chat.knowledge_token("p1") == "a" * 64
    _profile(env["tmp"], "p2", BL_SITE_URL=WP)
    made = chat.knowledge_token("p2")
    assert chat.knowledge_token("p2") == made == _env_of(env["tmp"], "p2")[chat.KNOWLEDGE_ENV]


# ── bl-site ─────────────────────────────────────────────────────────────────

def test_a_bl_site_order_sets_the_widget_through_the_panel(client, env, monkeypatch):
    _detect(monkeypatch, "bl-site", BL)
    _stub_provision(monkeypatch, env, "bl-site", BL)
    _connect(client, "bl-site")
    _finish(client)
    assert "Tu chat aparece en tu web en unos minutos" in client.get("/conectar").text
    _runner(client)
    _sweep()

    login, status, texts = env["panel"]
    assert login["url"] == f"{BL}/api/auth/login" and login["body"] == {"password": "panel-secreto"}
    assert login["headers"] == {"X-Automation-Key": "auto-key"}
    assert status["url"] == f"{BL}/api/site/status" and status["headers"] == {"Authorization": "Bearer panel-token"}
    assert texts["url"] == f"{BL}/api/site/texts" and texts["body"] == {
        "chat_widget_base_url": CHATWOOT, "chat_widget_website_token": WEBSITE_TOKEN, "whatsapp_bot_enabled": "1"}
    rec = _record()
    assert rec["done"] == {"registry": True, "widget": True} and rec["status"] == "created"
    entry = _registry()["7"]["entry"]
    assert "knowledgeUrl" not in entry and entry["siteUrl"] == BL  # a bl-site answers from its own API
    assert not env["mails"]  # nothing for the customer to paste

    env["home"][BL] = f'<div data-token="{WEBSITE_TOKEN}"></div>'
    _sweep()
    assert _record()["status"] == "live"
    assert [c["url"] for c in env["panel"][3:]] == [f"{BL}/api/auth/login", f"{BL}/api/site/notices"]  # widget set once
    [live] = env["mails"]  # it set itself up: the customer is told, once
    assert live["subject"] == "Tu chat ya está en tu web" and BL in live["body"]
    rec = _record()
    assert rec["done"]["live_notice"] and rec["errors"] == 0  # this site predates notices: its 404 is no error
    assert env["ceo"] == []
    _sweep()
    assert len(env["mails"]) == 1 and len(env["panel"]) == 5


def test_a_live_bl_site_chat_leaves_a_notice_in_the_customers_panel_once(client, env, monkeypatch):
    env["notices"] = 200
    _detect(monkeypatch, "bl-site", BL)
    _stub_provision(monkeypatch, env, "bl-site", BL)
    _connect(client, "bl-site")
    _finish(client)
    _runner(client)
    _sweep()
    assert not [c for c in env["panel"] if c["url"].endswith("/api/site/notices")]  # not before it shows
    env["home"][BL] = f'<div data-token="{WEBSITE_TOKEN}"></div>'
    _sweep()
    [notice] = [c for c in env["panel"] if c["url"].endswith("/api/site/notices")]
    assert notice["headers"] == {"Authorization": "Bearer panel-token"}
    assert notice["body"]["key"] == "chat-assistant" and notice["body"]["level"] == "success"
    assert notice["body"]["title"] == "Tu chat ya está en tu web" and "link" not in notice["body"]
    _sweep()
    assert len([c for c in env["panel"] if c["url"].endswith("/api/site/notices")]) == 1


def test_a_failed_panel_notice_is_logged_never_retried_and_never_alerts(client, env, monkeypatch, caplog):
    env["notices"] = 500
    _detect(monkeypatch, "bl-site", BL)
    _stub_provision(monkeypatch, env, "bl-site", BL)
    _connect(client, "bl-site")
    _finish(client)
    _runner(client)
    _sweep()
    env["home"][BL] = f'<div data-token="{WEBSITE_TOKEN}"></div>'
    with caplog.at_level("WARNING", logger=chat.__name__):
        _sweep()
    assert "panel notice at https://web.cliente.example answered 500" in caplog.text
    assert "panel-secreto" not in caplog.text and "panel-token" not in caplog.text
    rec = _record()
    assert rec["status"] == "live" and rec["done"]["live_notice"] and rec["errors"] == 0 and env["ceo"] == []


def test_an_older_bl_site_waits_with_a_reason_and_the_ceo_hears_it_once(client, env, monkeypatch):
    env["version"] = "1.38.4"
    _detect(monkeypatch, "bl-site", BL)
    _stub_provision(monkeypatch, env, "bl-site", BL)
    _connect(client, "bl-site")
    _finish(client)
    _runner(client)
    first = _sweep()
    rec = _record()
    assert rec["status"] == "created" and rec["old_site"] == "1.38.4" and "1.39.0" in rec["last_error"]
    assert not any(c["url"].endswith("/api/site/texts") for c in env["panel"])
    assert len(first) == 1 and "1.38.4" in first[0] and "needs 1.39.0" in first[0]
    second = _sweep()
    assert len(second) == 1 and "2 errors in a row" in second[0]  # the error count's own alert
    assert _sweep() == []  # then quiet

    env["version"] = "1.39.0"
    _sweep()
    rec = _record()
    assert rec["done"]["widget"] and "old_site" not in rec and rec["errors"] == 0
    assert rec["alerted"] == {}  # cleared: a later problem is heard again


# ── the OpenRouter key ──────────────────────────────────────────────────────

def test_a_profile_without_an_openrouter_key_is_asked_for_one(client, env, monkeypatch):
    _profile(env["tmp"], "bl-vieja", BL_SITE_URL=WP)  # an earlier order, no agents run on its key
    _detect(monkeypatch, "wordpress", WP)
    _connect(client, "wordpress", agents=[], manual=["chat-assistant"])
    assert _session(client)["step"] == "openrouter"
    _finish(client)
    session = _session(client)
    assert session["step"] == "done" and "openrouter_key" not in session
    assert "Tu Chat Assistant ya está en marcha" in client.get("/conectar").text
    order = rental._load_state(rental.ORDERS_FILENAME)["ord_c"]
    assert order["status"] == "provisioned" and order["result"]["chat_only"] and order["result"]["profile"] == "bl-vieja"
    assert _record()["openrouter_key"] == "sk-or-v1-customer"  # kept until the registry has it

    _runner(client)
    _sweep()
    assert _registry()["7"]["entry"]["openrouterApiKey"] == "sk-or-v1-customer"
    assert "openrouter_key" not in _record() and "sk-or-v1-customer" not in (env["tmp"] / chat.CHAT_FILENAME).read_text()


def test_a_profile_with_a_key_is_not_asked_again(client, env, monkeypatch):
    _profile(env["tmp"], "bl-vieja", BL_SITE_URL=WP, OPENROUTER_API_KEY="sk-or-v1-own")
    _detect(monkeypatch, "wordpress", WP)
    _connect(client, "wordpress", agents=["chat-assistant"])
    assert _session(client)["step"] == "choices"
    _finish(client)
    _runner(client)
    _sweep()
    assert _registry()["7"]["entry"]["openrouterApiKey"] == "sk-or-v1-own"


def test_the_chat_alone_for_a_site_with_no_profile_gets_a_profile_of_its_own(client, env, monkeypatch):
    """No hand-over (MoR: nothing is set up by hand): a profile with no agents, then the chat."""
    _detect(monkeypatch, "wordpress", WP)
    _connect(client, "wordpress", agents=["chat-assistant"])
    calls = []

    def provision_site(order, session, mode, runs):
        calls.append(order["agents"])
        return None, "", {"profile": "bl-nueva", "jobs": []}

    monkeypatch.setattr(flow, "provision_site", provision_site)
    _finish(client)
    session = _session(client)
    assert calls == [[]] and session["step"] == "done"
    order = rental._load_state(rental.ORDERS_FILENAME)["ord_c"]
    assert order["status"] == "provisioned" and order["result"]["chat_only"] and order["result"]["profile"] == "bl-nueva"
    assert "Tu Chat Assistant ya está en marcha" in client.get("/conectar").text
    assert not any("alone" in n for n in env["ceo"])
    assert "ord_c" in rental._load_state(chat.CHAT_FILENAME).get("chats", {})


# ── failures ────────────────────────────────────────────────────────────────

def test_a_failed_task_is_queued_again_then_blocked_and_the_ceo_hears_it(client, env, monkeypatch):
    _detect(monkeypatch, "wordpress", WP)
    _stub_provision(monkeypatch, env, "wordpress", WP)
    _connect(client, "wordpress")
    _finish(client)
    _runner(client, ok=False)
    assert _sweep() == [] and _record()["status"] == "creating" and _record()["attempts"] == 2
    _runner(client, ok=False)
    [alert] = _sweep()
    assert "2 errors in a row" in alert and "answered 500" in alert
    _runner(client, ok=False)
    [blocked] = _sweep()
    assert _record()["status"] == "blocked" and "bl_chat_retry.py ord_c" in blocked
    assert _sweep() == [] and not [t for t in rental._load_state(bl_site_ops.OPS_FILENAME).get("queue", [])]

    assert asyncio.run(chat.retry("ord_c")) and _record()["status"] == "creating"
    assert not asyncio.run(chat.retry("ord_c"))  # only a blocked one
    _runner(client)
    _sweep()
    assert _record()["status"] == "created" and _registry()["7"]


def test_a_lost_task_is_asked_for_again(client, env, monkeypatch):
    _detect(monkeypatch, "wordpress", WP)
    _stub_provision(monkeypatch, env, "wordpress", WP)
    _connect(client, "wordpress")
    _finish(client)
    ops = rental._load_state(bl_site_ops.OPS_FILENAME)
    ops["queue"] = []  # e.g. the state was restored from a backup
    rental._save_state(bl_site_ops.OPS_FILENAME, ops)
    _sweep()
    rec = _record()
    assert rec["status"] == "creating" and rec["attempts"] == 2 and "lost" in rec["last_error"]


def test_a_report_whose_token_is_gone_asks_the_runner_again(client, env, monkeypatch):
    _detect(monkeypatch, "wordpress", WP)
    _stub_provision(monkeypatch, env, "wordpress", WP)
    _connect(client, "wordpress")
    _finish(client)
    task = _runner(client)
    ops = rental._load_state(bl_site_ops.OPS_FILENAME)
    bl_site_ops.drop_task_secret(ops, task["id"])
    rental._save_state(bl_site_ops.OPS_FILENAME, ops)
    _sweep()
    assert _record()["status"] == "creating" and not _registry()  # queued again, nothing half-written


def test_the_order_sweep_survives_a_failing_chat_step(env, monkeypatch):
    async def boom(now=None):
        raise RuntimeError("chat down")
    monkeypatch.setattr(chat, "sweep", boom)
    alerts = asyncio.run(notices.sweep())["alerts"]
    assert any("Chat Assistant set-up failed this round (RuntimeError: chat down)" in a for a in alerts)


def test_a_wordpress_site_already_showing_the_widget_gets_no_paste_mail(client, env, monkeypatch):
    _detect(monkeypatch, "wordpress", WP)
    _stub_provision(monkeypatch, env, "wordpress", WP)
    env["home"][WP] = f"<script>websiteToken: '{WEBSITE_TOKEN}'</script>"  # set up by hand before
    _connect(client, "wordpress")
    _finish(client)
    _runner(client)
    _sweep()
    assert _record()["status"] == "live" and not env["mails"] and _registry()["7"]
