"""The customer's WhatsApp number (``hermes_cli/bl_connect/whatsapp.py``) and its place on the connect page.

The sites runner is faked through the real signed ops routes; the page through the real ``/conectar``
routes. Nothing here reaches the network.
"""

import asyncio
import hashlib
import hmac
import json
import re
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_purge, bl_site_ops
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, flow, order_link, routes, voice, voice_page, whatsapp, whatsapp_page
from tools import maintenance_mail

RUNNER_SECRET = "runner-secret-test"
OID, PROFILE, NUMBER = "ord_wa", "bl-tienda", "+34986123456"
PHONE_ID, WABA_ID, TOKEN, VERIFY = "106540352242922", "102290129340398", "EAAG" + "z9" * 60, "v" * 32
DONE = {"inbox_id": "40", "number": NUMBER, "calls": "live", "base_url": "https://chat.test", "verify_token": VERIFY}
CHAT = {"status": "live", "profile": PROFILE, "account_id": "7", "done": {"registry": True}, "email": "ana@t.example",
        "company_name": "Tienda", "lang": "es"}
VOICE = {"status": "needs_number", "profile": PROFILE, "account_id": "7", "workflow_id": "5", "email": "ana@t.example",
         "company_name": "Tienda", "lang": "es", "voice_webhook_secret": "s" * 40}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(bl_site_ops.SECRET_ENV_VAR, RUNNER_SECRET)
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, "s" * 40)
    monkeypatch.setenv(flow.BASE_URL_ENV, "https://hermes.test")
    monkeypatch.setenv("BL_WHATSAPP_CONNECT", "on")
    state = {"ceo": [], "mails": [], "tmp": tmp_path}
    monkeypatch.setattr(rental, "_notify_ceo", state["ceo"].append)

    def send(to, subject, body, **kw):
        state["mails"].append({"to": to, "subject": subject, "body": body})
        return {"sent": True, "to": to, "error": None}
    monkeypatch.setattr(maintenance_mail, "send", send)
    return state


@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(bl_site_ops.router)
    app.include_router(routes.router)
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def _customer(chats=None, voices=None, profiles=None):
    """Provisioned orders with their chat and receptionist records: ``{order id: record}``."""
    chats, voices = chats or {}, voices or {}
    rental._save_state(rental.ORDERS_FILENAME, {oid: {"status": "provisioned", "result": {
        "profile": (profiles or {}).get(oid, PROFILE), "site_url": "https://tienda.example", "platform": "wordpress"}}
        for oid in {**chats, **voices}})
    rental._save_state(chat.CHAT_FILENAME, {"chats": chats})
    rental._save_state(voice.VOICE_FILENAME, {"voices": voices})


def _signed(body):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(RUNNER_SECRET.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"content": raw, "headers": {"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"}}


def _take(client):
    [task] = client.post("/api/bl/ops/pending", **_signed({})).json()["tasks"]
    assert task["type"] == "connect_whatsapp"
    return task


def _run(client, ok=True, **fields):
    task = _take(client)
    client.post("/api/bl/ops/result", **_signed({"id": task["id"], "ok": ok, **fields}))
    return task


def _connect(order_id=OID, phone=PHONE_ID, waba=WABA_ID, token=TOKEN):
    return asyncio.run(whatsapp.connect(order_id, phone, waba, token))


def _rec(order_id=OID):
    return rental._load_state(whatsapp.WHATSAPP_FILENAME)["numbers"][order_id]


def _voice(order_id=OID):
    return rental._load_state(voice.VOICE_FILENAME)["voices"][order_id]


def _files(env):
    return "".join(p.read_text() for p in env["tmp"].glob("*.json"))


# ── the whole way ───────────────────────────────────────────────────────────

def test_a_number_goes_to_the_runner_once_and_its_token_is_never_kept(client, env):
    _customer(chats={OID: CHAT}, voices={OID: VOICE})
    assert _connect() is None and _rec()["status"] == "connecting"
    assert TOKEN not in (env["tmp"] / whatsapp.WHATSAPP_FILENAME).read_text()
    task = _run(client, **DONE)
    assert task["whatsapp_token"] == TOKEN and task["account_id"] == "7" and task["workflow_id"] == "5"
    assert task["order_id"] == OID and task["profile"] == PROFILE
    assert TOKEN not in _files(env)

    alerts = asyncio.run(whatsapp.sweep())
    rec = _rec()
    assert rec["status"] == "connected" and rec["number"] == NUMBER and rec["calls"] == "live"
    assert rec["callback_url"] == f"https://chat.test/webhooks/whatsapp/{NUMBER}" and rec["verify_token"] == VERIFY
    assert bl_site_ops.task_secret(rental._load_state(bl_site_ops.OPS_FILENAME), task["id"]) is None
    assert len(alerts) == 1 and VERIFY not in alerts[0]
    [mail] = env["mails"]
    assert mail["to"] == "ana@t.example" and NUMBER in mail["body"] and VERIFY not in mail["body"]
    assert asyncio.run(whatsapp.sweep()) == [] and len(env["mails"]) == 1  # once


def test_a_receptionist_without_a_number_moves_on_to_its_test_call_over_whatsapp(client, env):
    _customer(voices={OID: VOICE})
    _connect()
    _run(client, **DONE)
    asyncio.run(whatsapp.sweep())
    rec = _voice()
    assert rec["status"] == "testing" and rec["number"] == NUMBER and rec["number_kind"] == "whatsapp"
    assert rec["number_set_at"] and "sip_password" not in rec


def test_a_receptionist_with_its_own_phone_number_keeps_it(client, env):
    phone = {**VOICE, "status": "live", "number": "+34986999888", "number_kind": "twilio"}
    _customer(voices={OID: phone})
    _connect()
    _run(client, **DONE)
    asyncio.run(whatsapp.sweep())
    assert _voice() == phone


@pytest.mark.parametrize("calls", ["limit", "failed", "unavailable"])
def test_calls_that_did_not_connect_leave_the_receptionist_waiting_for_a_number(client, env, calls):
    _customer(voices={OID: VOICE})
    _connect()
    _run(client, **{**DONE, "calls": calls})
    [alert] = asyncio.run(whatsapp.sweep())
    assert _voice()["status"] == "needs_number" and _rec()["status"] == "connected"
    assert alert.startswith("✅" if calls == "limit" else "⚠️")


def test_a_chat_bought_first_and_a_receptionist_later_share_one_number(client, env):
    _customer(chats={"ord_1": CHAT})
    assert _connect("ord_1") is None
    assert _run(client, **{**DONE, "calls": "skipped"})["workflow_id"] == ""
    asyncio.run(whatsapp.sweep())
    _customer(chats={"ord_1": CHAT}, voices={"ord_2": {**VOICE, "account_id": "8"}})
    assert whatsapp.facts("ord_2")["status"] == "connected"
    assert _connect("ord_2") is None
    task = _run(client, **DONE)
    assert (task["order_id"], task["account_id"], task["workflow_id"]) == ("ord_1", "7", "5")  # the chat's account
    asyncio.run(whatsapp.sweep())
    assert list(rental._load_state(whatsapp.WHATSAPP_FILENAME)["numbers"]) == ["ord_1"]
    assert _voice("ord_2")["status"] == "testing"


# ── what is refused ─────────────────────────────────────────────────────────

def test_nothing_is_offered_until_every_service_of_the_customer_is_ready(env):
    assert whatsapp.facts(OID) is None and _connect() == "not_ready"
    for chats, voices in (({OID: {**CHAT, "done": {}}}, {OID: VOICE}), ({OID: CHAT}, {OID: {**VOICE, "status": "waiting_chat"}})):
        _customer(chats=chats, voices=voices)
        assert whatsapp.facts(OID) is None and _connect() == "not_ready"
    _customer(chats={OID: CHAT}, voices={OID: {**VOICE, "status": "blocked"}})  # ours to fix: the chat does not wait
    assert whatsapp.facts(OID)["voice"] is False


def test_it_is_off_until_the_owner_turns_it_on(client, env, monkeypatch):
    _customer(chats={OID: CHAT})
    assert "/conectar?o=" not in chat._rules_paragraph(CHAT, OID)  # no order notice, no link
    monkeypatch.delenv("BL_WHATSAPP_CONNECT")
    assert whatsapp.facts(OID) is None and _connect() == "not_ready"
    assert "whatsapp_token" not in _open(client, ["chat-assistant"])


@pytest.mark.parametrize("value, offered", [
    (OID, True), (f"ord_x, {OID}", True), ("ON", True), ("ord_x", False), (f"{OID}2", False), ("off", False), ("", False)])
def test_it_can_be_offered_to_some_orders_only(client, env, monkeypatch, value, offered):
    _customer(chats={OID: CHAT})
    monkeypatch.setattr(voice, "_number_link", lambda oid: "https://hermes.test/conectar?o=x")
    monkeypatch.setenv("BL_WHATSAPP_CONNECT", value)
    assert ("whatsapp_token" in _open(client, ["chat-assistant"])) is offered
    assert ("WhatsApp" in chat._rules_paragraph(CHAT, OID)) is offered
    assert _connect() == (None if offered else "not_ready")


def test_messages_can_be_offered_to_everyone_while_the_calls_are_not(client, env, monkeypatch):
    monkeypatch.setenv("BL_WHATSAPP_CONNECT", "messages, ord_x")
    _customer(voices={OID: VOICE})
    assert whatsapp.facts(OID) is None and _connect() == "not_ready"  # only a receptionist: nothing to offer yet
    _customer(chats={OID: CHAT}, voices={OID: VOICE})
    info = whatsapp.facts(OID)
    assert info["chat"] is True and info["voice"] is False
    assert _connect() is None
    assert _run(client, **{**DONE, "calls": "skipped"})["workflow_id"] == ""  # the runner then leaves the calls alone
    monkeypatch.setenv("BL_WHATSAPP_CONNECT", f"messages, {OID}")
    assert whatsapp.facts(OID)["voice"] is True


def test_the_chats_ready_e_mail_links_to_it_only_while_it_is_on(env, monkeypatch):
    monkeypatch.setattr(voice, "_number_link", lambda oid: "https://hermes.test/conectar?o=x")
    assert "https://hermes.test/conectar?o=x" in chat._rules_paragraph(CHAT, OID)
    monkeypatch.setenv("BL_WHATSAPP_CONNECT", "off")
    assert "WhatsApp" not in chat._rules_paragraph(CHAT, OID)


def test_what_the_customer_types_is_checked_before_it_is_queued(client, env):
    _customer(chats={OID: CHAT})
    assert _connect(phone=NUMBER) == "bad_ids" and _connect(waba=PHONE_ID) == "bad_ids"
    assert _connect(token="EAAG corta") == "bad_token"
    assert not rental._load_state(bl_site_ops.OPS_FILENAME).get("queue")
    assert _connect(phone=f" {PHONE_ID} ") is None
    assert _connect() == "not_ready"  # one at a time


def test_a_number_another_customer_connected_is_refused(client, env):
    _customer(chats={OID: CHAT, "ord_b": {**CHAT, "profile": "bl-otra", "account_id": "9"}}, profiles={"ord_b": "bl-otra"})
    assert _connect() is None
    assert _connect("ord_b") == "taken"


@pytest.mark.parametrize(("error", "shown", "ceo"), [
    ("token: Meta refused the phone number (HTTP 401, code 190)", "token", False),
    ("ids: Meta refused the phone number (not one of that WhatsApp account's)", "ids", False),
    ("number_taken: Chatwoot POST /inboxes answered 422", "number_taken", True),
    ("Chatwoot GET /inboxes answered 500", "failed", True)])
def test_a_failure_is_told_to_whoever_can_fix_it_and_can_be_tried_again(client, env, error, shown, ceo):
    _customer(chats={OID: CHAT})
    _connect()
    _run(client, ok=False, error=error)
    assert bool(asyncio.run(whatsapp.sweep())) is ceo
    assert _rec()["error"] == shown and "falta" not in env["mails"][0]["subject"]
    assert _connect() is None


def test_a_deleted_customer_leaves_no_whatsapp_record(client, env):
    _customer(chats={OID: CHAT})
    _connect()
    assert (whatsapp.WHATSAPP_FILENAME, "numbers", OID) in bl_purge._records({"orders": [OID]})


# ── an ordinary number afterwards ───────────────────────────────────────────

def test_a_whatsapp_only_receptionist_can_add_a_phone_number_and_must_test_it(client, env):
    _customer(voices={OID: {**VOICE, "status": "live", "number": NUMBER, "number_kind": "whatsapp", "test_seen": True}})
    assert asyncio.run(voice.set_number(OID, "twilio", "+34986777666")) is None
    [task] = client.post("/api/bl/ops/pending", **_signed({})).json()["tasks"]
    assert task["type"] == "set_voice_number"
    client.post("/api/bl/ops/result", **_signed({"id": task["id"], "ok": True, "phone_number_id": "9",
                                                 "sip_user": "ali3fk29dm4x", "sip_password": "P" * 32}))
    asyncio.run(voice.sweep())
    assert _voice()["status"] == "testing" and _voice()["test_seen"] is False


def test_a_receptionist_with_a_phone_number_cannot_change_it_from_the_page(env):
    _customer(voices={OID: {**VOICE, "status": "live", "number": NUMBER, "number_kind": "twilio"}})
    assert asyncio.run(voice.set_number(OID, "twilio", "+34986777666")) == "not_ready"


# ── the page ────────────────────────────────────────────────────────────────

def _facts(**overrides):
    return {"chat": True, "voice": True, "status": "", "error": "", "number": "", "calls": "", "callback_url": "",
            "verify_token": "", **overrides}


@pytest.mark.parametrize("lang", ["es", "en"])
def test_the_page_never_shows_a_form_while_it_reloads_itself(lang):
    assert whatsapp_page.page_html(None, lang, "tok", "chat") == ""
    html = whatsapp_page.page_html(_facts(status="connecting"), lang, "tok", "chat")
    assert "<form" not in html and whatsapp_page.waiting(_facts(status="connecting"))
    assert not whatsapp_page.waiting(_facts()) and not whatsapp_page.waiting(None)


@pytest.mark.parametrize("lang", ["es", "en"])
def test_each_product_explains_only_its_own(lang):
    t = whatsapp_page._PAGE[lang]
    chat_only = whatsapp_page.page_html(_facts(voice=False), lang, "tok", "chat")
    assert t["know_chat"] in chat_only and "2.000" not in chat_only and "2,000" not in chat_only
    assert t["both_chat"] not in chat_only
    assert whatsapp_page.page_html(_facts(voice=False), lang, "tok", "voice") == ""  # not bought: not offered
    voice_only = whatsapp_page.page_html(_facts(chat=False), lang, "tok", "voice")
    assert t["know_voice"] in voice_only and t["messages_by_hand"] in voice_only and t["both_voice"] not in voice_only
    assert whatsapp_page.page_html(_facts(chat=False), lang, "tok", "chat") == ""
    both = whatsapp_page.page_html(_facts(), lang, "tok", "voice")
    assert t["both_voice"] in both and t["messages_by_hand"] not in both
    assert set(whatsapp_page._PAGE["es"]) == set(whatsapp_page._PAGE["en"])


@pytest.mark.parametrize("lang", ["es", "en"])
def test_a_failure_shows_with_the_form_open(lang):
    html = whatsapp_page.page_html(_facts(status="failed", error="token"), lang, "to<k", "chat")
    assert whatsapp_page._PAGE[lang]["errors"]["token"] in html and "<details open>" in html
    assert 'type="password"' in html and "to&lt;k" in html and 'value="chat"' in html


@pytest.mark.parametrize("lang", ["es", "en"])
def test_a_connected_number_shows_what_is_left_on_the_screen_it_belongs_to(lang):
    t = whatsapp_page._PAGE[lang]
    info = _facts(status="connected", number=NUMBER, calls="limit", callback_url="https://chat.test/w", verify_token=VERIFY)
    on_chat = whatsapp_page.page_html(info, lang, "tok", "chat")
    assert "https://chat.test/w" in on_chat and VERIFY in on_chat and t["calls"]["limit"] not in on_chat
    on_voice = whatsapp_page.page_html(info, lang, "tok", "voice")
    assert t["calls"]["limit"] in on_voice and t["again_calls"] in on_voice and VERIFY not in on_voice
    assert t["finish_in_chat"] in on_voice
    voice_only = whatsapp_page.page_html({**info, "chat": False}, lang, "tok", "voice")
    assert VERIFY in voice_only and t["test_person"].format(number=NUMBER) in voice_only
    assert set(whatsapp_page._PAGE["es"]["calls"]) == set(whatsapp_page._PAGE["en"]["calls"])


@pytest.mark.parametrize("lang", ["es", "en"])
def test_a_whatsapp_receptionist_is_tested_by_whatsapp_and_offered_a_phone(lang):
    t = voice_page._PAGE[lang]
    html = voice_page.page_html({"status": "testing", "number": NUMBER, "number_kind": "whatsapp"}, lang, "tok")
    assert t["whatsapp_steps"].format(number=NUMBER) in html and "Twilio" not in html.split("<details>")[0]
    assert t["add_phone"] in html
    assert t["add_phone"] not in voice_page.page_html({"status": "live", "number": NUMBER, "number_kind": "twilio"}, lang, "tok")


def _open(client, agents):
    order = {"order_id": OID, "slug": PROFILE, "client_name": "Tienda", "email": "ana@t.example", "agents": agents,
             "runs_per_week": 2, "exp": int(time.time()) + 3600}
    assert client.get("/conectar", params={"o": order_link.mint(order)}).status_code == 303
    return client.get("/conectar").text


@pytest.mark.parametrize("lang", ["es", "en"])
def test_the_steps_and_the_error_ask_for_both_halves_of_metas_account(lang):
    """Meta keeps the number and the messaging account apart: a system user with only the number is refused."""
    t = whatsapp_page._PAGE[lang]
    for text in (t["steps"], t["errors"]["ids"]):
        assert "WhatsApp accounts" in text and "Messaging accounts" in text
    assert t["waba_id"] in t["steps"]


@pytest.mark.parametrize("lang", ["es", "en"])
@pytest.mark.parametrize("app_id", ["", "2065020744170000"])
def test_every_step_at_meta_links_its_own_screen(lang, app_id):
    html = whatsapp_page.page_html(_facts(), lang, "tok", "chat")
    assert "facebook.com/apps/creation/" in html and "facebook.com/settings/system-users" in html
    done = whatsapp_page.page_html(_facts(status="connected", number=NUMBER, app_id=app_id), lang, "tok", "chat")
    links = re.findall(r'href="(https://developers.facebook.com/apps[^"]*)"', done.split("<details>")[0])
    if not app_id:
        assert links == ["https://developers.facebook.com/apps"] * 3
    else:
        base = f"https://developers.facebook.com/apps/{app_id}"
        assert links[:2] == [f"{base}/settings/basic/", f"{base}/go_live/"] and "/wa-configurations-v2/?use_case_enum=" in links[2]


@pytest.mark.parametrize(("app_id", "kept"), [({"app_id": "2065020744170000"}, "2065020744170000"), ({}, ""), ({"app_id": "x"}, "")])
def test_a_report_without_the_app_id_still_connects(client, env, app_id, kept):
    _customer(chats={OID: CHAT})
    _connect()
    _run(client, **DONE, **app_id)
    asyncio.run(whatsapp.sweep())
    assert _rec()["status"] == "connected" and _rec()["app_id"] == kept


def test_the_customer_connects_it_from_the_page(client, env):
    _customer(chats={OID: CHAT}, voices={OID: VOICE})
    page = _open(client, ["chat-assistant", "ai-receptionist"])
    assert page.count('name="whatsapp_token"') == 2 and len(set(re.findall(r' id="([^"]+)"', page))) == page.count(' id="')
    csrf = page.split('name="csrf" value="')[1].split('"')[0]
    form = {"action": "whatsapp", "g": "chat", "csrf": csrf, "phone_number_id": PHONE_ID, "waba_id": WABA_ID}
    client.post("/conectar", data={**form, "whatsapp_token": "x"})
    assert "no parece completo" in client.get("/conectar", params={"g": "chat"}).text
    client.post("/conectar", data={**form, "whatsapp_token": TOKEN})
    page = client.get("/conectar", params={"g": "chat"}).text
    assert whatsapp_page._PAGE["es"]["connecting"] in page and 'http-equiv="refresh"' in page and TOKEN not in page
    _run(client, **DONE)
    page = client.get("/conectar", params={"g": "chat"}).text  # settled by the read itself
    assert VERIFY in page and len([a for a in env["ceo"] if "WhatsApp of" in a]) == 1
    assert "WhatsApp " + NUMBER in client.get("/conectar", params={"g": "voice"}).text


def test_a_receptionist_only_customer_connects_it_on_the_receptionists_screen(client, env):
    _customer(voices={OID: VOICE})
    page = _open(client, ["ai-receptionist"])
    assert page.count('name="whatsapp_token"') == 1 and whatsapp_page._PAGE["es"]["does_voice"] in page


def test_a_chat_only_customer_sees_messages_and_nothing_about_calls(client, env):
    _customer(chats={OID: CHAT})
    page = _open(client, ["chat-assistant"])
    assert page.count('name="whatsapp_token"') == 1 and whatsapp_page._PAGE["es"]["title_chat"] in page
    assert whatsapp_page._PAGE["es"]["title_voice"] not in page and "2.000" not in page
