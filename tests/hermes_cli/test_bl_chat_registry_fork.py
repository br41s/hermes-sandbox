"""The lead bot's registry, served by Hermes: the HMAC is the only boundary, and it fails closed.

The entries carry each customer's OpenRouter key and bot tokens, so every way a request can be
unsigned or mis-signed must be a 401, an unreadable state file must never read as "no customers",
and the write API must refuse what the bot must never get (``telegram``, unknown keys).
"""
import asyncio
import hashlib
import hmac
import os
import stat
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_chat_registry as reg

SECRET = "s" * 40
PATH = "/api/bl/chat/registry"
ENTRY = {
    "siteUrl": "https://cliente.example",
    "openrouterApiKey": "sk-or-test-key",
    "alertEmail": "equipo@cliente.example",
    "companyName": "Cliente S.L.",
    "enabled": True,
    "webhookSecret": "w" * 40,
    "agentBotToken": "bot-token-test",
}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(reg.SECRET_ENV_VAR, SECRET)
    monkeypatch.setattr(reg.bl_house_rules, "served", dict)  # those texts have tests of their own
    return tmp_path


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(reg.router)
    return TestClient(app)


def _sig(stamp=None, secret=SECRET, message=None):
    stamp = int(time.time()) if stamp is None else stamp
    message = message or f"{stamp}.GET.{PATH}"
    digest = hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()
    return {reg.SIGNATURE_HEADER: f"t={stamp},v1={digest}"}


def _upsert(account_id, entry=ENTRY, profile="bl-cliente"):
    asyncio.run(reg.upsert(profile, account_id, entry))


def test_signed_request_gets_the_entries_and_no_store(client, home):
    _upsert(7)
    res = client.get(PATH, headers=_sig())
    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    body = res.json()
    served = {**ENTRY, "answersPricing": True}
    assert body["entries"] == {"7": served}  # only the entry: no profile, no updated_at
    assert body["version"] == reg.registry_version({"7": served})


def test_every_customers_bot_may_quote_the_prices_of_its_site_unless_told_not_to(client, home):
    _upsert(7)
    _upsert(8, {**ENTRY, "answersPricing": False})
    entries = client.get(PATH, headers=_sig()).json()["entries"]
    assert entries["7"]["answersPricing"] is True and entries["8"]["answersPricing"] is False


@pytest.mark.parametrize("headers", [
    {},  # missing
    {reg.SIGNATURE_HEADER: "garbage"},
    {reg.SIGNATURE_HEADER: "t=abc,v1=" + "0" * 64},
    {reg.SIGNATURE_HEADER: "v1=" + "0" * 64 + ",t=1"},
    {reg.SIGNATURE_HEADER: "t=1,v1=" + "0" * 63},
])
def test_missing_or_malformed_header_is_refused(client, home, headers):
    res = client.get(PATH, headers=headers)
    assert res.status_code == 401
    assert res.json() == {"status": "refused"}
    assert res.headers["cache-control"] == "no-store"


def test_a_stamp_outside_the_window_is_refused(client, home):
    assert client.get(PATH, headers=_sig(int(time.time()) - 301)).status_code == 401
    assert client.get(PATH, headers=_sig(int(time.time()) + 301)).status_code == 401
    assert client.get(PATH, headers=_sig(int(time.time()) - 290)).status_code == 200


def test_a_wrong_hmac_is_refused(client, home):
    assert client.get(PATH, headers=_sig(secret="x" * 40)).status_code == 401
    stamp = int(time.time())
    assert client.get(PATH, headers=_sig(stamp, message=f"{stamp}.POST.{PATH}")).status_code == 401
    assert client.get(PATH, headers=_sig(stamp, message=f"{stamp}.GET./api/bl/knowledge")).status_code == 401


def test_unset_or_short_secret_refuses_even_a_matching_signature(client, home, monkeypatch):
    monkeypatch.delenv(reg.SECRET_ENV_VAR)
    assert client.get(PATH, headers=_sig(secret="")).status_code == 401
    short = "k" * 31
    monkeypatch.setenv(reg.SECRET_ENV_VAR, short)
    assert client.get(PATH, headers=_sig(secret=short)).status_code == 401
    monkeypatch.setenv(reg.SECRET_ENV_VAR, "k" * 32)
    assert client.get(PATH, headers=_sig(secret="k" * 32)).status_code == 200



def test_the_secret_is_read_outside_any_profile_scope(client, home, monkeypatch):
    """Under multiplex, get_env_value refuses a read with no profile secret scope, and a request
    from the bot has none: the route reads the service env (production 500, 2026-12-15)."""
    def unscoped(*_a, **_k):
        raise RuntimeError("get_env_value called with no profile secret scope")

    monkeypatch.setattr("hermes_cli.config.get_env_value", unscoped)
    assert client.get(PATH, headers=_sig()).status_code == 200
    assert client.get(PATH).status_code == 401

def test_version_changes_when_an_entry_changes(client, home):
    _upsert(7)
    first = client.get(PATH, headers=_sig()).json()["version"]
    assert client.get(PATH, headers=_sig()).json()["version"] == first  # stable
    _upsert(7, {**ENTRY, "companyName": "Otro nombre"})
    second = client.get(PATH, headers=_sig()).json()["version"]
    assert second != first
    asyncio.run(reg.remove(7))
    body = client.get(PATH, headers=_sig()).json()
    assert body["entries"] == {}
    assert body["version"] not in (first, second)


def test_upsert_refuses_telegram_and_unknown_keys(home):
    with pytest.raises(ValueError, match="telegram"):
        _upsert(7, {**ENTRY, "telegram": {"chatId": "1", "threadId": 2}})
    with pytest.raises(ValueError, match="unknown keys: chatwootAccountId"):
        _upsert(7, {**ENTRY, "chatwootAccountId": 7})
    with pytest.raises(ValueError, match="siteUrl must be an https URL"):
        _upsert(7, {**ENTRY, "siteUrl": "http://cliente.example"})
    with pytest.raises(ValueError, match="knowledgeUrl must be an https URL"):
        _upsert(7, {**ENTRY, "knowledgeUrl": "ftp://hermes.example/k"})
    with pytest.raises(ValueError, match="openrouterApiKey is required"):
        _upsert(7, {**ENTRY, "openrouterApiKey": " "})
    with pytest.raises(ValueError, match="enabled must be true or false"):
        _upsert(7, {**ENTRY, "enabled": "yes"})
    with pytest.raises(ValueError, match="account_id"):
        _upsert("7; rm", ENTRY)
    with pytest.raises(ValueError, match="account_id"):
        _upsert(True, ENTRY)
    assert not (home / reg.REGISTRY_FILENAME).exists()  # nothing was written


def test_a_refusal_never_echoes_a_value(home):
    with pytest.raises(ValueError) as err:
        _upsert(7, {**ENTRY, "openrouterApiKey": 12345, "unexpected": "sk-or-leak"})
    assert "sk-or-leak" not in str(err.value)


def test_state_file_is_0600(home):
    _upsert(7)
    mode = stat.S_IMODE(os.stat(home / reg.REGISTRY_FILENAME).st_mode)
    assert mode == 0o600


def test_an_unreadable_file_is_never_served_empty_nor_overwritten(client, home):
    path = home / reg.REGISTRY_FILENAME
    path.write_text("{not json", encoding="utf-8")
    res = client.get(PATH, headers=_sig())
    assert res.status_code == 503  # the bot keeps its last good registry
    with pytest.raises(RuntimeError):
        _upsert(7)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_the_subprocess_env_never_carries_the_registry_secret():
    from terminal_backends.local import build_subprocess_env
    from unittest.mock import patch

    with patch.dict(os.environ, {"PATH": "/usr/bin:/bin", reg.SECRET_ENV_VAR: SECRET}, clear=True):
        assert reg.SECRET_ENV_VAR not in build_subprocess_env()


def test_set_site_url_moves_only_that_profiles_entries(home):
    asyncio.run(reg.upsert("bl-tienda", 4, ENTRY))
    asyncio.run(reg.upsert("bl-otra", 5, ENTRY))
    assert asyncio.run(reg.set_site_url("bl-tienda", "https://tienda.es")) == 1
    entries = reg._load_registry()["entries"]
    assert entries["4"]["entry"]["siteUrl"] == "https://tienda.es"
    assert entries["5"]["entry"]["siteUrl"] == ENTRY["siteUrl"]
    assert asyncio.run(reg.set_site_url("bl-tienda", "https://tienda.es")) == 0  # already there
    assert asyncio.run(reg.set_site_url("bl-nadie", "https://x.es")) == 0  # chat not set up yet
    with pytest.raises(ValueError):
        asyncio.run(reg.set_site_url("bl-tienda", "http://tienda.es"))


def test_set_site_url_leaves_a_malformed_entry_alone(home):
    asyncio.run(reg.upsert("bl-tienda", 4, ENTRY))
    state = reg._load_registry()
    state["entries"]["9"] = "oops"
    reg.rental._save_state(reg.REGISTRY_FILENAME, state)
    assert asyncio.run(reg.set_site_url("bl-tienda", "https://tienda.es")) == 1
    assert reg._load_registry()["entries"]["9"] == "oops"


# ── the phone receptionist's keys ───────────────────────────────────────────

VOICE_SECRET = "v" * 40


def test_a_voice_webhook_secret_shorter_than_32_characters_is_refused(home):
    with pytest.raises(ValueError, match="voiceWebhookSecret"):
        _upsert(7, {**ENTRY, "voiceWebhookSecret": "v" * 31})
    _upsert(7, {**ENTRY, "voiceWebhookSecret": "v" * 32, "voiceLive": False})
    assert reg._load_registry()["entries"]["7"]["entry"]["voiceLive"] is False


def test_set_voice_needs_an_entry_of_that_profile(home):
    fields = {"voiceWebhookSecret": VOICE_SECRET, "voiceLive": False}
    with pytest.raises(ValueError):
        asyncio.run(reg.set_voice("bl-cliente", 7, fields))  # no entry yet
    _upsert(7)
    with pytest.raises(ValueError):
        asyncio.run(reg.set_voice("bl-otro", 7, fields))  # another profile's
    with pytest.raises(ValueError):
        asyncio.run(reg.set_voice("bl-cliente", "not-an-id", fields))
    assert "voiceWebhookSecret" not in reg._load_registry()["entries"]["7"]["entry"]


@pytest.mark.parametrize("fields", [{"enabled": False}, {"openrouterApiKey": "sk-or-x"},
                                    {"voiceWebhookSecret": VOICE_SECRET, "agentBotToken": "x"}])
def test_set_voice_refuses_a_key_that_is_not_the_receptionists(home, fields):
    _upsert(7)
    before = reg._load_registry()["entries"]["7"]["entry"]
    with pytest.raises(ValueError, match="only"):
        asyncio.run(reg.set_voice("bl-cliente", 7, fields))
    assert reg._load_registry()["entries"]["7"]["entry"] == before


def test_set_voice_sets_the_keys_and_voice_live_true_removes_its_key(home):
    _upsert(7)
    asyncio.run(reg.set_voice("bl-cliente", 7, {"voiceWebhookSecret": VOICE_SECRET, "voiceLive": False}))
    entry = reg._load_registry()["entries"]["7"]["entry"]
    assert entry["voiceWebhookSecret"] == VOICE_SECRET and entry["voiceLive"] is False
    assert entry["openrouterApiKey"] == ENTRY["openrouterApiKey"]  # the rest is as it was
    asyncio.run(reg.set_voice("bl-cliente", "7", {"voiceLive": True}))
    entry = reg._load_registry()["entries"]["7"]["entry"]
    assert "voiceLive" not in entry and entry["voiceWebhookSecret"] == VOICE_SECRET
    with pytest.raises(ValueError, match="voiceWebhookSecret"):
        asyncio.run(reg.set_voice("bl-cliente", 7, {"voiceWebhookSecret": "short"}))
    assert reg._load_registry()["entries"]["7"]["entry"]["voiceWebhookSecret"] == VOICE_SECRET


def test_the_chats_upsert_keeps_the_voice_keys_unless_it_sets_them(home):
    _upsert(7)
    asyncio.run(reg.set_voice("bl-cliente", 7, {"voiceWebhookSecret": VOICE_SECRET, "voiceLive": False}))
    _upsert(7, {**ENTRY, "companyName": "Otro S.L."})
    entry = reg._load_registry()["entries"]["7"]["entry"]
    assert entry["companyName"] == "Otro S.L." and entry["voiceWebhookSecret"] == VOICE_SECRET and entry["voiceLive"] is False
    _upsert(7, {**ENTRY, "voiceLive": True})  # an entry that says it itself wins
    assert reg._load_registry()["entries"]["7"]["entry"]["voiceLive"] is True
    _upsert(8)  # a new account has none to keep
    assert "voiceWebhookSecret" not in reg._load_registry()["entries"]["8"]["entry"]


def test_the_bot_is_served_the_voice_keys(client, home):
    _upsert(7)
    asyncio.run(reg.set_voice("bl-cliente", 7, {"voiceWebhookSecret": VOICE_SECRET, "voiceLive": False}))
    served = reg.served_entries(reg._load_registry())["7"]
    assert served["voiceWebhookSecret"] == VOICE_SECRET and served["voiceLive"] is False
    body = client.get(PATH, headers=_sig()).json()
    assert body["entries"]["7"]["voiceWebhookSecret"] == VOICE_SECRET and body["entries"]["7"]["voiceLive"] is False


def test_call_memory_is_off_until_set_and_survives_a_chat_change(client, home):
    _upsert(7)
    assert "voiceMemory" not in client.get(PATH, headers=_sig()).json()["entries"]["7"]
    asyncio.run(reg.set_voice("bl-cliente", 7, {"voiceMemory": True}))
    _upsert(7, {**ENTRY, "companyName": "Otro S.L."})
    assert client.get(PATH, headers=_sig()).json()["entries"]["7"]["voiceMemory"] is True
