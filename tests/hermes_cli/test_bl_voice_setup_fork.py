"""The phone receptionist's self-install (``hermes_cli/bl_connect/voice.py``), end to end.

The sites runner is faked through the real signed ops routes (``bl_site_ops``); the order record is
written the way ``chat.py``'s tests do. Nothing here reaches the network.
"""

import asyncio
import hashlib
import hmac
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_chat_registry, bl_site_ops
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, flow, voice
from tools import maintenance_mail

RUNNER_SECRET = "runner-secret-test"
BL = "https://web.cliente.example"
OID = "ord_v"
PROFILE = "bl-tienda"
EMAIL = "ana@tienda.example"
KEY = "sk-or-v1-customer"
NUMBER = "+34986123456"
SIP_USER = "ali3fk29dm4x"
SIP_PASSWORD = "Pw" + "x9" * 15  # 32 alnum
SIP = {"sip_user": SIP_USER, "sip_password": SIP_PASSWORD}
CHAT_ENTRY = {"siteUrl": BL, "openrouterApiKey": KEY, "alertEmail": EMAIL, "companyName": "Tienda Ejemplo",
              "enabled": True, "webhookSecret": "w" * 40, "agentBotToken": "bot-token-test"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(bl_site_ops.SECRET_ENV_VAR, RUNNER_SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "https://hermes.test")
    # "notices": the panel's answer to POST /api/site/notices; 404 is a site older than 1.46.0.
    state = {"ceo": [], "mails": [], "tmp": tmp_path, "panel": [], "notices": 404}
    monkeypatch.setattr(rental, "_notify_ceo", state["ceo"].append)
    monkeypatch.setattr(flow, "registry_automation_key", lambda url: "auto-key")

    def panel(method, url, body=None, headers=None, **kw):
        state["panel"].append({"method": method, "url": url, "body": body, "headers": headers})
        if url.endswith("/api/auth/login"):
            return 200, {"token": "panel-token"}
        if url.endswith("/api/site/notices"):
            return state["notices"], ({"success": True} if state["notices"] == 200 else None)
        return 404, None
    monkeypatch.setattr(domain, "_json_call", panel)

    def send(to, subject, body, **kw):
        state["mails"].append({"to": to, "subject": subject, "body": body})
        return {"sent": True, "to": to, "error": None}
    monkeypatch.setattr(maintenance_mail, "send", send)
    return state


@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(bl_site_ops.router)
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def _profile(tmp_path, name=PROFILE, **values):
    home = tmp_path / "profiles" / name
    home.mkdir(parents=True, exist_ok=True)
    (home / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))


def _provision(order_id=OID, profile=PROFILE):
    orders = rental._load_state(rental.ORDERS_FILENAME)
    orders[order_id] = {"status": "provisioned", "result": {"profile": profile, "site_url": BL, "site_launch": True}}
    rental._save_state(rental.ORDERS_FILENAME, orders)


def _order(**overrides):
    return {"order_id": OID, "client_name": "Tienda Ejemplo", "email": EMAIL, "agents": ["ai-receptionist"],
            "lang": "es", **overrides}


def _signed(body):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(RUNNER_SECRET.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"content": raw, "headers": {"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"}}


def _take(client, task_type):
    """The runner's poll: the one task it is handed, of ``task_type``."""
    tasks = client.post("/api/bl/ops/pending", **_signed({})).json()["tasks"]
    assert [t["type"] for t in tasks] == [task_type]
    return tasks[0]


def _report(client, task, ok=True, **fields):
    body = {"id": task["id"], "ok": ok, **fields}
    assert client.post("/api/bl/ops/result", **_signed(body)).status_code == 200


def _runner(client, task_type, ok=True, **fields):
    task = _take(client, task_type)
    _report(client, task, ok, **fields)
    return task


def _sweep(now=None):
    return asyncio.run(voice.sweep(now))


def _rec(order_id=OID):
    return rental._load_state(voice.VOICE_FILENAME)["voices"][order_id]


def _registry():
    return rental._load_state(bl_chat_registry.REGISTRY_FILENAME).get("entries", {})


def _ops():
    return rental._load_state(bl_site_ops.OPS_FILENAME)


def _to_needs_number(client, env, now=None, **order):
    """The voice-only order up to the customer's number; ``now`` is the sweep's clock."""
    _profile(env["tmp"], BL_SITE_URL=BL)
    _provision()
    now = now or int(time.time())
    asyncio.run(voice.request(_order(**order), openrouter_key=KEY, now=now))
    _runner(client, "create_voice_flow", workflow_id="5")
    _sweep(now)
    _runner(client, "create_phone_inbox", account_id="7", inbox_id="12")
    _sweep(now)
    assert _rec()["status"] == "needs_number"


def _to_testing(client, env, now):
    _to_needs_number(client, env, now)
    assert asyncio.run(voice.set_number(OID, "forward", "0034 986-123-456")) is None
    _runner(client, "set_voice_number", phone_number_id="9", **SIP)
    _sweep(now)
    assert _rec()["status"] == "testing"


# ── a) the whole way for a voice-only order ─────────────────────────────────

def test_a_voice_only_order_goes_from_the_request_to_a_registry_entry_without_leaving_secrets(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL)  # no OpenRouter key in the profile: the page's key is used
    now = int(time.time())
    asyncio.run(voice.request(_order(), openrouter_key=KEY, now=now))
    assert _rec()["status"] == "waiting_order" and not _ops().get("queue")
    secret = _rec()["voice_webhook_secret"]
    assert len(secret) >= 32 and _rec()["openrouter_key"] == KEY

    _provision()
    _sweep(now)
    assert _rec()["status"] == "creating_flow"
    task = _take(client, "create_voice_flow")
    assert task["openrouter_key"] == KEY and task["voice_webhook_secret"] == secret
    raw = (env["tmp"] / bl_site_ops.OPS_FILENAME).read_text()
    assert KEY not in raw and secret not in raw  # handed out once, never kept
    _report(client, task, workflow_id="5")
    raw = (env["tmp"] / bl_site_ops.OPS_FILENAME).read_text()
    assert KEY not in raw and secret not in raw

    _sweep(now)
    assert _rec()["status"] == "creating_inbox" and _rec()["workflow_id"] == "5"
    inbox = _take(client, "create_phone_inbox")
    assert inbox["customer_email"] == EMAIL and inbox["site_url"] == BL
    _report(client, inbox, account_id="7", inbox_id="12")
    _sweep(now)

    rec = _rec()
    assert rec["status"] == "needs_number" and rec["account_id"] == "7" and "openrouter_key" not in rec
    entry = _registry()["7"]["entry"]
    assert _registry()["7"]["profile"] == PROFILE
    assert entry["voiceWebhookSecret"] == secret and entry["voiceLive"] is False
    assert entry["openrouterApiKey"] == KEY and entry["siteUrl"] == BL
    assert KEY not in (env["tmp"] / voice.VOICE_FILENAME).read_text()


def test_catch_up_settles_a_finished_runner_task_at_once_and_does_nothing_while_it_runs(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL)
    _provision()
    now = int(time.time())
    asyncio.run(voice.request(_order(), openrouter_key=KEY, now=now))
    assert _rec()["status"] == "creating_flow"
    before = _rec()
    asyncio.run(voice.catch_up(OID))  # the task is still queued: nothing to settle
    assert _rec() == before
    _runner(client, "create_voice_flow", workflow_id="5")
    asyncio.run(voice.catch_up(OID))  # done since the last sweep: settled now, the next task queued
    assert _rec()["status"] == "creating_inbox" and _rec()["workflow_id"] == "5"
    asyncio.run(voice.catch_up("no-such-order"))



def test_catch_up_moves_a_receptionist_waiting_on_its_order_once_the_profile_exists(client, env):
    """Second sign-up test, 2026-12-20: the order provisioned, yet the page waited for the 10-minute sweep."""
    _profile(env["tmp"], BL_SITE_URL=BL)
    asyncio.run(voice.request(_order(), openrouter_key=KEY, now=int(time.time())))
    asyncio.run(voice.catch_up(OID))  # no profile for the order yet: still waiting
    assert _rec()["status"] == "waiting_order"
    _provision()
    asyncio.run(voice.catch_up(OID))
    assert _rec()["status"] == "creating_flow"


def test_the_customer_is_e_mailed_a_fresh_link_when_the_number_is_due(client, env, monkeypatch):
    from hermes_cli.bl_connect import notices, order_link

    monkeypatch.setenv(order_link.SECRET_ENV_VAR, "s" * 40)
    expired = order_link.mint({"order_id": OID, "slug": "bl-tienda", "client_name": "Tienda", "agents": [],
                               "exp": int(time.time()) - 60})
    rental._save_state(notices.NOTICES_FILENAME, {"orders": {OID: {"token": expired}}})
    _to_needs_number(client, env)
    [mail] = env["mails"]
    assert mail["to"] == EMAIL and "falta tu número" in mail["subject"]
    link = mail["body"].split("https://hermes.test/conectar?o=")[1].split()[0]
    from urllib.parse import unquote

    payload = order_link.verify(unquote(link))
    assert payload["order_id"] == OID and payload["exp"] > time.time() + 13 * 86400
    _sweep()
    assert len(env["mails"]) == 1  # once

def _notices(env):
    return [c["body"] for c in env["panel"] if c["url"] == f"{BL}/api/site/notices"]


def test_a_bl_site_panel_is_told_the_number_is_due_then_the_line_is_live_once_each(client, env, monkeypatch):
    from hermes_cli.bl_connect import notices, order_link

    env["notices"] = 200
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, "s" * 40)
    rental._save_state(notices.NOTICES_FILENAME, {"orders": {OID: {"token": order_link.mint(
        {"order_id": OID, "slug": "bl-tienda", "client_name": "Tienda", "agents": [], "exp": int(time.time()) + 60})}}})
    now = int(time.time())
    _profile(env["tmp"], BL_SITE_URL=BL, BL_SITE_PANEL_PASSWORD="panel-secreto")
    _provision()
    asyncio.run(voice.request(_order(), openrouter_key=KEY, now=now))
    _runner(client, "create_voice_flow", workflow_id="5")
    _sweep(now)
    _runner(client, "create_phone_inbox", account_id="7", inbox_id="12")
    _sweep(now)

    login = env["panel"][0]
    assert login["url"] == f"{BL}/api/auth/login" and login["body"] == {"password": "panel-secreto"}
    assert login["headers"] == {"X-Automation-Key": "auto-key"}
    [due] = _notices(env)
    assert env["panel"][1]["headers"] == {"Authorization": "Bearer panel-token"}
    assert due["key"] == "ai-receptionist" and due["level"] == "warning" and "falta tu número" in due["title"]
    assert due["link"].startswith("https://hermes.test/conectar?o=")
    assert _rec()["done"] == {"number_notice": True}
    _sweep(now + 60)
    assert len(_notices(env)) == 1  # once

    assert asyncio.run(voice.set_number(OID, "forward", "0034 986-123-456")) is None
    _runner(client, "set_voice_number", phone_number_id="9", **SIP)
    _sweep(now + 120)
    assert asyncio.run(voice.request_test(OID)) is None
    _runner(client, "check_voice_test", calls=1)
    _sweep(now + 180)
    assert _rec()["status"] == "live"
    due, live = _notices(env)
    assert live["key"] == "ai-receptionist" and live["level"] == "success"  # the same key: it replaces «due»
    assert "atiende el teléfono" in live["title"] and NUMBER in live["text"] and "link" not in live
    assert _rec()["done"] == {"number_notice": True, "live_notice": True}
    assert SIP_PASSWORD not in json.dumps(env["panel"])


def test_a_site_without_panel_notices_answers_404_and_the_setup_carries_on(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL, BL_SITE_PANEL_PASSWORD="panel-secreto")
    _provision()
    asyncio.run(voice.request(_order(), openrouter_key=KEY))
    _runner(client, "create_voice_flow", workflow_id="5")
    _sweep()
    _runner(client, "create_phone_inbox", account_id="7", inbox_id="12")
    _sweep()
    assert _rec()["status"] == "needs_number"
    assert len(_notices(env)) == 1  # tried once, the 404 left alone
    rec = _rec()
    assert rec["done"] == {"number_notice": True} and rec["errors"] == 0 and not rec.get("last_error")
    assert len(env["mails"]) == 1 and env["ceo"] == []
    _sweep()
    assert len(_notices(env)) == 1


def test_a_wordpress_receptionist_leaves_no_panel_notice(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL, BL_SITE_PANEL_PASSWORD="panel-secreto")
    orders = rental._load_state(rental.ORDERS_FILENAME)
    orders[OID] = {"status": "provisioned", "result": {"profile": PROFILE, "site_url": BL, "platform": "wordpress"}}
    rental._save_state(rental.ORDERS_FILENAME, orders)
    asyncio.run(voice.request(_order(), openrouter_key=KEY))
    _runner(client, "create_voice_flow", workflow_id="5")
    _sweep()
    _runner(client, "create_phone_inbox", account_id="7", inbox_id="12")
    _sweep()
    assert _rec()["status"] == "needs_number" and env["panel"] == [] and "done" not in _rec()


# ── b) the number ───────────────────────────────────────────────────────────

def test_a_number_is_checked_normalised_and_sent_to_the_runner(client, env):
    assert asyncio.run(voice.set_number(OID, "forward", NUMBER)) == "not_ready"  # no such order
    _to_needs_number(client, env)
    for kind, number in (("fax", NUMBER), ("forward", "12345"), ("forward", "abc"), ("sip", ""), ("sip", NUMBER)):
        assert asyncio.run(voice.set_number(OID, kind, number)) == "bad_number"
    assert _rec()["status"] == "needs_number"
    assert voice.normalize_number("0034 986-123-456") == NUMBER
    assert voice.normalize_number("+34 (986) 123.456") == NUMBER

    state = rental._load_state(voice.VOICE_FILENAME)
    state["voices"]["ord_other"] = {"status": "testing", "number": NUMBER}
    rental._save_state(voice.VOICE_FILENAME, state)
    assert asyncio.run(voice.set_number(OID, "twilio", "0034 986-123-456")) == "number_taken"
    state["voices"].pop("ord_other")
    rental._save_state(voice.VOICE_FILENAME, state)

    assert asyncio.run(voice.set_number(OID, "twilio", "0034 986-123-456")) is None
    assert _rec()["status"] == "adding_number" and _rec()["number"] == NUMBER and _rec()["number_kind"] == "twilio"
    task = _take(client, "set_voice_number")
    assert task["number"] == NUMBER and task["workflow_id"] == "5" and task["profile"] == PROFILE
    assert asyncio.run(voice.set_number(OID, "twilio", NUMBER)) == "not_ready"  # no longer waiting for one


# ── c) the number is set, or refused ────────────────────────────────────────

def test_a_number_set_goes_to_testing_and_a_taken_one_back_to_asking(client, env):
    now = int(time.time())
    _to_needs_number(client, env, now)
    asyncio.run(voice.set_number(OID, "forward", NUMBER))
    _runner(client, "set_voice_number", phone_number_id="9", **SIP)
    _sweep(now + 5)
    rec = _rec()
    assert rec["status"] == "testing" and rec["number_set_at"] == now + 5 and rec["phone_number_id"] == "9"
    assert rec["sip_user"] == SIP_USER and rec["sip_password"] == SIP_PASSWORD

    state = rental._load_state(voice.VOICE_FILENAME)  # the customer starts over with another number
    state["voices"][OID].update(status="needs_number", number="")
    rental._save_state(voice.VOICE_FILENAME, state)
    asyncio.run(voice.set_number(OID, "forward", "+34986000111"))
    _runner(client, "set_voice_number", ok=False, untouched=True,
            error="number_taken: Dograh routes this number to another flow")
    _sweep(now + 10)
    rec = _rec()
    assert rec["status"] == "needs_number" and rec["number_error"] == "number_taken" and rec["number"] == ""
    assert rec["attempts"] == 0
    assert voice.facts(OID)["number_error"] == "number_taken"


# ── d) the test call ────────────────────────────────────────────────────────

def test_the_test_call_is_looked_for_on_request_and_every_30_minutes_then_the_receptionist_goes_live(client, env):
    now = int(time.time())
    _to_testing(client, env, now)
    assert _rec()["number_set_at"] == now
    _sweep(now + 1000)
    assert not _ops().get("queue") and not _rec().get("task_id")  # no check before 30 minutes

    assert asyncio.run(voice.request_test(OID)) is None
    assert voice.facts(OID)["test_pending"] is True
    task = _take(client, "check_voice_test")
    assert task["since"] == now and task["workflow_id"] == "5"
    _report(client, task, calls=0)  # zero is a count, not a failure
    finished = _ops()["task"]
    assert finished["status"] == "done" and finished["calls"] == "0"
    _sweep(now + 1100)
    facts = voice.facts(OID)
    assert facts["test_seen"] is False and facts["test_checked_at"] == now + 1100 and facts["test_pending"] is False
    assert _rec()["status"] == "testing" and _rec()["errors"] == 0

    later = int(_rec()["test_queued_at"]) + voice.TEST_CHECK_EVERY
    _sweep(later - 1)
    assert not _ops().get("queue") and not _rec().get("task_id")
    _sweep(later)
    task = _take(client, "check_voice_test")
    _report(client, task, calls=1)
    alerts = _sweep(later + 10)
    assert _rec()["status"] == "live" and voice.facts(OID)["status"] == "live"
    assert "voiceLive" not in _registry()["7"]["entry"]  # the bot reads a missing one as live
    assert [m["to"] for m in env["mails"]] == [EMAIL, EMAIL]  # «falta tu número», then live
    assert "atiende el teléfono" in env["mails"][1]["subject"] and NUMBER in env["mails"][1]["body"]
    assert any("✅ Phone receptionist live" in a for a in alerts)
    assert _sweep(later + 2000) == [] and len(env["mails"]) == 2  # live is done


def test_a_failed_check_never_blocks_the_test(client, env):
    now = int(time.time())
    _to_testing(client, env, now)
    asyncio.run(voice.request_test(OID))
    _runner(client, "check_voice_test", ok=False, error="Dograh gave no result (exit 1)")
    _sweep(now + 60)
    rec = _rec()
    assert rec["status"] == "testing" and rec["errors"] == 1 and rec.get("attempts", 0) == 0


# ── e) an order with the Chat Assistant too ─────────────────────────────────

def test_with_a_chat_the_receptionist_uses_the_chats_account_once_its_entry_exists(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL, OPENROUTER_API_KEY=KEY)
    _provision()
    now = int(time.time())
    asyncio.run(voice.request(_order(), now=now))
    _runner(client, "create_voice_flow", workflow_id="5")
    chats = {OID: {"status": "creating", "done": {}}}
    rental._save_state(chat.CHAT_FILENAME, {"chats": chats})
    _sweep(now)
    assert _rec()["status"] == "waiting_chat" and not _ops().get("queue")  # the chat's entry comes first
    _sweep(now + 600)
    assert _rec()["status"] == "waiting_chat"

    asyncio.run(bl_chat_registry.upsert(PROFILE, "7", CHAT_ENTRY))
    chats[OID] = {"status": "created", "account_id": "7", "done": {"registry": True}}
    rental._save_state(chat.CHAT_FILENAME, {"chats": chats})
    _sweep(now + 1200)
    rec = _rec()
    assert rec["status"] == "needs_number" and rec["account_id"] == "7"
    assert not _ops().get("queue")  # no «Teléfono»-only account: the chat's is used
    secret = rec["voice_webhook_secret"]
    entry = _registry()["7"]["entry"]
    assert entry["voiceWebhookSecret"] == secret and entry["voiceLive"] is False
    assert entry["webhookSecret"] == "w" * 40 and entry["openrouterApiKey"] == KEY  # the chat's own keys stay

    asyncio.run(bl_chat_registry.upsert(PROFILE, "7", {**CHAT_ENTRY, "companyName": "Otro nombre"}))
    entry = _registry()["7"]["entry"]
    assert entry["companyName"] == "Otro nombre" and entry["voiceWebhookSecret"] == secret and entry["voiceLive"] is False


# ── f) failures ─────────────────────────────────────────────────────────────

def test_a_step_failing_three_times_is_blocked_alerted_once_and_retried_from_the_pod(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL, OPENROUTER_API_KEY=KEY)
    _provision()
    now = int(time.time())
    asyncio.run(voice.request(_order(), now=now))
    alerts = []
    for step in range(3):
        _runner(client, "create_voice_flow", ok=False, error="Dograh gave no result (exit 1)")
        alerts += _sweep(now + step)
    rec = _rec()
    assert rec["status"] == "blocked" and rec["blocked_status"] == "creating_flow" and rec["attempts"] == 3
    blocked = [a for a in alerts if "failed 3 times" in a]
    assert len(blocked) == 1 and f"scripts/bl_voice_retry.py {OID}" in blocked[0]
    assert any("2 errors in a row" in a for a in alerts)
    assert _sweep(now + 100) == [] and not _ops().get("queue")

    assert asyncio.run(voice.retry(OID)) is True
    rec = _rec()
    assert rec["status"] == "creating_flow" and rec["attempts"] == 0 and rec["errors"] == 0
    assert "blocked" not in rec["alerted"]
    assert asyncio.run(voice.retry(OID)) is False  # only a blocked one
    assert asyncio.run(voice.retry("ord_nope")) is False
    _runner(client, "create_voice_flow", workflow_id="5")  # queued again by the retry


# ── g) a profile key that is not OpenRouter's ───────────────────────────────

def test_a_profile_key_that_is_not_openrouters_queues_nothing_and_alerts_after_two_rounds(client, env):
    _profile(env["tmp"], BL_SITE_URL=BL, OPENROUTER_API_KEY="not-an-openrouter-key")
    _provision()
    now = int(time.time())
    asyncio.run(voice.request(_order(), now=now))
    rec = _rec()
    assert rec["status"] == "creating_flow" and rec["errors"] == 1 and not rec.get("task_id")
    assert not _ops().get("queue") and "not-an-openrouter-key" not in rec["last_error"]
    [alert] = _sweep(now + 600)
    assert _rec()["errors"] == 2 and "2 errors in a row" in alert and "OpenRouter" in alert
    assert _sweep(now + 1200) == [] and not _ops().get("queue")  # said once


# ── h) facts ────────────────────────────────────────────────────────────────

def test_facts_are_none_for_an_unknown_order_and_show_a_pending_check(client, env):
    assert voice.facts("ord_nope") is None
    now = int(time.time())
    _to_testing(client, env, now)
    assert voice.facts(OID) == {"status": "testing", "number": NUMBER, "number_kind": "forward", "number_error": "",
                                "test_checked_at": 0, "test_pending": False, "test_seen": False,
                                "sip_user": SIP_USER, "sip_password": SIP_PASSWORD,
                                "after_dial_url": voice.after_dial_url(_rec())}
    asyncio.run(voice.request_test(OID))
    assert voice.facts(OID)["test_pending"] is True
    assert asyncio.run(voice.request_test("ord_nope")) == "not_ready"


def test_the_voicemail_url_carries_a_derived_token_never_the_webhook_secret():
    # The lead bot derives the same token: voice.test.mjs holds the same vector.
    url = voice.after_dial_url({"voice_webhook_secret": "a" * 64, "lang": "en"})
    assert url == "https://wa.biglobster.top/voice/after-dial/64507b19839972df873e152d416b9be9d6527b25?l=en"
    assert voice.after_dial_url({}) == ""


def test_facts_expose_the_sip_password_only_while_testing(client, env):
    _to_testing(client, env, int(time.time()))
    assert voice.facts(OID)["sip_user"] == SIP_USER and voice.facts(OID)["sip_password"] == SIP_PASSWORD
    state = rental._load_state(voice.VOICE_FILENAME)
    for status in ("needs_number", "adding_number", "live", "blocked"):
        state["voices"][OID]["status"] = status
        rental._save_state(voice.VOICE_FILENAME, state)
        facts = voice.facts(OID)
        assert facts["sip_user"] == "" and facts["sip_password"] == "" and SIP_PASSWORD not in repr(facts)


def test_split_takes_the_receptionist_off_the_order_from_either_list():
    assert voice.split({"agents": ["seo", "ai-receptionist"], "manual": ["x"]}) == ({"agents": ["seo"], "manual": ["x"]}, True)
    assert voice.split({"agents": [], "manual": ["ai-receptionist", "x"]}) == ({"agents": [], "manual": ["x"]}, True)
    order = {"agents": ["seo"]}
    assert voice.split(order) == (order, False)


# ── i) the SIP password's way through the state files ───────────────────────

def test_the_sip_password_waits_in_the_ops_secrets_then_on_the_record_while_testing_and_nowhere_after_live(client, env):
    now = int(time.time())
    _to_needs_number(client, env, now)
    asyncio.run(voice.set_number(OID, "twilio", NUMBER))
    task = _take(client, "set_voice_number")
    _report(client, task, phone_number_id="9", **SIP)
    ops_file, voice_file = env["tmp"] / bl_site_ops.OPS_FILENAME, env["tmp"] / voice.VOICE_FILENAME
    # reported, not yet swept: only the ops secrets hold it, never the task itself or the record
    assert _ops()["secrets"][task["id"]] == SIP_PASSWORD
    assert SIP_PASSWORD not in json.dumps(_ops()["task"]) and _ops()["task"]["sip_user"] == SIP_USER
    assert SIP_PASSWORD not in voice_file.read_text()

    _sweep(now + 5)  # the record settles it: the secret leaves the ops file, the record keeps it
    assert _rec()["sip_password"] == SIP_PASSWORD and _rec()["sip_user"] == SIP_USER
    assert SIP_PASSWORD not in ops_file.read_text() and task["id"] not in _ops().get("secrets", {})
    assert voice.facts(OID)["sip_password"] == SIP_PASSWORD

    asyncio.run(voice.request_test(OID))
    _runner(client, "check_voice_test", calls=1)
    _sweep(now + 60)
    assert _rec()["status"] == "live" and "sip_password" not in _rec()
    assert SIP_PASSWORD not in voice_file.read_text() and SIP_PASSWORD not in ops_file.read_text()
    assert voice.facts(OID)["sip_password"] == "" and SIP_PASSWORD not in repr(_registry())
    assert all(SIP_PASSWORD not in m["body"] for m in env["mails"]) and not any(SIP_PASSWORD in c for c in env["ceo"])


def test_a_set_number_report_without_a_password_is_a_failure_not_a_testing_record(client, env):
    now = int(time.time())
    _to_needs_number(client, env, now)
    asyncio.run(voice.set_number(OID, "forward", NUMBER))
    _runner(client, "set_voice_number", phone_number_id="9", sip_user=SIP_USER)
    _sweep(now + 5)
    rec = _rec()
    assert rec["status"] != "testing" and rec["errors"] == 1 and "sip_password" not in rec
    assert "set_voice_number" in rec["last_error"] and SIP_PASSWORD not in rec["last_error"]


def test_the_ceo_is_no_longer_told_to_send_sip_details(client, env):
    now = int(time.time())
    _to_needs_number(client, env, now)
    assert asyncio.run(voice.set_number(OID, "sip", NUMBER)) == "bad_number"
    alerts = _sweep(now + 5)
    assert not any("SIP" in a for a in alerts) and not any("SIP" in a for a in env["ceo"])
