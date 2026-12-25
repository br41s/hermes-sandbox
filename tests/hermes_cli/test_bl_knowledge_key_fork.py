"""The assistant's reading key on a bl-site website (``hermes_cli/bl_connect/knowledge.py``)."""

import asyncio

import pytest

from hermes_cli import bl_chat_registry
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, domain, flow, knowledge

SITE = "https://web.cliente.example"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A bl-site site: ``token`` is what it holds; ``knows`` False is one older than 1.53.2."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(flow, "registry_automation_key", lambda url: None)
    home = tmp_path / "profiles" / "bl-web"
    home.mkdir(parents=True)
    (home / ".env").write_text(f"BL_SITE_URL={SITE}\nBL_SITE_PANEL_PASSWORD=panel-secreto\n")
    state = {"token": None, "knows": True, "saves": 0}

    def call(method, url, body=None, headers=None, **kw):
        auth = (headers or {}).get("Authorization", "")
        if url == f"{SITE}/api/auth/login":
            return (200, {"token": "panel-token"}) if body == {"password": "panel-secreto"} else (401, {})
        if url == f"{SITE}/api/site/texts":
            assert auth == "Bearer panel-token"
            state["saves"] += 1
            if state["knows"]:
                state["token"] = body[knowledge.SITE_KEY]
            return 200, {"success": True}
        if url.startswith(f"{SITE}/api/knowledge/search?"):
            if state["token"] is None:
                return 404, {"error": "not_found"}
            return (200, {"products": []}) if auth == f"Bearer {state['token']}" else (401, {})
        raise AssertionError(url)
    monkeypatch.setattr(domain, "_json_call", call)
    return state


def _entry(**extra):
    asyncio.run(bl_chat_registry.upsert("bl-web", 4, {
        "siteUrl": SITE, "openrouterApiKey": "sk-or-v1-customer", "enabled": True, **extra}))


def _stored():
    return rental._load_state(bl_chat_registry.REGISTRY_FILENAME)["entries"]["4"]


def _sweep():
    return asyncio.run(knowledge.sweep())


def test_an_entry_without_a_key_gets_one_the_site_answers_to_once(site):
    _entry()  # what the chat, and every entry from before, wrote for a bl-site site
    assert _sweep() == []
    token = _stored()["entry"]["knowledgeToken"]
    assert len(token) == 64 and site["token"] == token == chat.knowledge_token("bl-web")
    assert "knowledgeUrl" not in _stored()["entry"]  # the bot asks the site itself
    assert _sweep() == [] and site["saves"] == 1


def test_a_key_saved_before_a_lost_round_is_not_saved_again(site):
    _entry()
    site["token"] = chat.knowledge_token("bl-web")
    assert _sweep() == [] and site["saves"] == 0
    assert _stored()["entry"]["knowledgeToken"] == site["token"]


@pytest.mark.parametrize("extra", [{"knowledgeToken": "by-hand"}, {"enabled": False}])
def test_an_entry_with_a_key_or_switched_off_is_left_alone(site, extra):
    _entry(**extra)
    before = _stored()
    assert _sweep() == [] and _stored() == before and site["saves"] == 0


def test_an_older_site_alerts_once_and_recovers_after_its_update(site):
    site["knows"] = False
    _entry()
    assert _sweep() == []
    [alert] = _sweep()
    assert "bl-web" in alert and "1.53.2" in alert and chat.knowledge_token("bl-web") not in alert
    assert _sweep() == [] and "knowledgeToken" not in _stored()["entry"]
    assert "knowledge_failures" not in str(bl_chat_registry.served_entries({"entries": {"4": _stored()}}))
    site["knows"] = True
    assert _sweep() == []
    assert _stored()["entry"]["knowledgeToken"] == site["token"] and "knowledge_failures" not in _stored()


def test_a_site_with_a_key_of_its_own_is_reported_not_overwritten_in_the_registry(site):
    _entry()
    site.update(token="set-in-the-environment", knows=False)
    _sweep()
    [alert] = _sweep()
    assert "KNOWLEDGE_API_TOKEN of its own" in alert and "knowledgeToken" not in _stored()["entry"]
