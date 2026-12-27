"""Changing a switch or a limit on ``/control/ajustes``: only what may be changed, twice asked, and written down."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_control, bl_control_pages, bl_control_settings
from hermes_cli import bl_owner_settings as own
from plugins.shorts import flow_inbox
from plugins.shorts._env import env

SAME = {"sec-fetch-site": "same-origin"}
PATH = "/control/ajustes"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for name, *_rest in bl_control.SWITCHES + bl_control.LIMITS:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(bl_control_pages.router)
    return TestClient(app, follow_redirects=False)


def _post(client, step, name, value, base="", headers=SAME):
    return client.post(f"{PATH}/{step}", data={"nombre": name, "valor": value, "base": base}, headers=headers)


def test_a_limit_is_chosen_confirmed_used_and_written_down(client, home, monkeypatch):
    monkeypatch.setenv("FLOW_MAX_PER_DAY", "1")
    assert f'action="{PATH}/confirmar"' in client.get(f"{PATH}?cambiar=FLOW_MAX_PER_DAY").text
    asked = _post(client, "confirmar", "FLOW_MAX_PER_DAY", "3")
    assert "Pasa de <b>1</b> a <b>3</b>" in asked.text
    assert flow_inbox.max_per_day() == 1 and not (home / own.FILENAME).exists()  # asking changes nothing
    saved = _post(client, "guardar", "FLOW_MAX_PER_DAY", "3")
    assert saved.status_code == 303 and flow_inbox.max_per_day() == 3
    page = client.get(saved.headers["location"]).text
    assert "Guardado" in page and "cambiado aquí" in page and "<td>1</td><td>3</td>" in page
    assert _post(client, "guardar", "FLOW_MAX_PER_DAY", "coolify", base="3").status_code == 303
    assert flow_inbox.max_per_day() == 1  # the environment rules again
    assert [e["after"] for e in own.load(home)["history"]] == [None, "3"]


@pytest.mark.parametrize("name, value", [
    ("FLOW_MAX_PER_DAY", "99"), ("FLOW_MAX_PER_DAY", ""), ("HERMES_CRON_MAX_RUNTIME", "0"),
    ("OPENROUTER_API_KEY", "x"), ("SHORTS_PUBLISH_MODE", "LIVE"), ("BL_WHATSAPP_CONNECT", "ord_1"), ("", "1")])
def test_nothing_else_can_be_written(client, home, name, value):
    assert _post(client, "confirmar", name, value).status_code == 400
    assert _post(client, "guardar", name, value).status_code == 409
    assert not (home / own.FILENAME).exists()


@pytest.mark.parametrize("step", ["confirmar", "guardar"])
@pytest.mark.parametrize("headers", [{}, {"sec-fetch-site": "cross-site"}])
def test_a_form_from_somewhere_else_is_refused(client, home, step, headers):
    assert _post(client, step, "FLOW_MAX_PER_DAY", "3", headers=headers).status_code == 403
    assert not (home / own.FILENAME).exists()


def test_a_page_left_open_does_not_undo_a_later_change(client, home):
    _post(client, "guardar", "SHORTS_CRITIC", "off")
    assert _post(client, "guardar", "SHORTS_CRITIC", "on").status_code == 409
    assert env("SHORTS_CRITIC", "on") == "off"


def test_a_broken_file_is_kept_and_the_environment_rules(client, home):
    (home / own.FILENAME).write_text("{", encoding="utf-8")
    assert flow_inbox.max_per_day() == 2
    assert "No he podido leer" in client.get(PATH).text
    assert _post(client, "guardar", "FLOW_MAX_PER_DAY", "3").status_code == 409
    assert (home / own.FILENAME).read_text(encoding="utf-8") == "{"


def test_a_value_written_by_hand_outside_the_limits_is_not_used(home):
    (home / own.FILENAME).write_text(json.dumps(
        {"values": {"FLOW_MAX_PER_DAY": "500", "SHORTS_CRITIC": ["off"]}, "history": []}), encoding="utf-8")
    assert flow_inbox.max_per_day() == 2 and env("SHORTS_CRITIC", "on") == "on"


def test_a_customers_agent_does_not_read_them(home, monkeypatch):
    own.save("FLOW_MAX_PER_DAY", "4", "", "2", home)
    tenant = home / "profiles" / "bl-uno"
    tenant.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(tenant))
    assert flow_inbox.max_per_day() == 2


def test_every_limit_that_can_change_is_on_the_page_and_allows_its_default():
    defaults = {name: default for name, _what, default in bl_control.LIMITS}
    switches = {name for name, *_rest in bl_control.SWITCHES}
    assert set(own.QUIET) == switches and set(bl_control_settings.EFFECTS) == switches
    for name, choices in own.SETTINGS.items():
        assert own.QUIET.get(name, defaults.get(name)) in {c.value for c in choices}
        if name in switches:  # every choice says what it will do
            assert set(bl_control_settings.EFFECTS[name]) == {c.value for c in choices}


def _acting():
    """What each switch does right now, asked of the code that acts on it."""
    from hermes_cli.bl_connect import google_access, whatsapp
    from plugins.shorts import studio_tool
    from plugins.shorts.social import meta
    from plugins.social import inbox

    return {"SHORTS_PUBLISH_MODE": studio_tool.publish_mode(), "META_PUBLISH_MODE": meta.publish_mode(),
            "SOCIAL_REPLY_MODE": inbox.reply_mode(), "SOCIAL_DM_MODE": inbox.dm_mode(),
            "SEO_CUSTOMER_MAIL": own.service_value("SEO_CUSTOMER_MAIL"),
            "BL_WHATSAPP_CONNECT": whatsapp._offered("ord_1"), "GSC_CUSTOMER_SIGNIN": google_access.customers_enabled()}


LOUD = {"SHORTS_PUBLISH_MODE": "live", "META_PUBLISH_MODE": "live", "SOCIAL_REPLY_MODE": "live", "SOCIAL_DM_MODE": "live",
        "SEO_CUSTOMER_MAIL": "on", "BL_WHATSAPP_CONNECT": "on", "GSC_CUSTOMER_SIGNIN": "on"}
RESULT = {**LOUD, "BL_WHATSAPP_CONNECT": "all", "GSC_CUSTOMER_SIGNIN": True}
SILENT = {**own.QUIET, "BL_WHATSAPP_CONNECT": "", "GSC_CUSTOMER_SIGNIN": False}


@pytest.fixture
def google(monkeypatch):
    from hermes_cli.bl_connect import google_access

    monkeypatch.setattr(google_access.access, "configured", lambda: True)


@pytest.mark.parametrize("name", sorted(LOUD))
def test_a_switch_moves_the_code_that_acts_on_it_both_ways(client, home, google, monkeypatch, name):
    asked = _post(client, "confirmar", name, LOUD[name])
    assert 'class="box warn"' in asked.text and not (home / own.FILENAME).exists()
    assert _post(client, "guardar", name, LOUD[name]).status_code == 303
    assert _acting()[name] == RESULT[name]
    monkeypatch.setenv(name, LOUD[name])  # on in Coolify too, and still turned off from here
    assert _post(client, "guardar", name, own.QUIET[name], base=LOUD[name]).status_code == 303
    assert _acting()[name] == SILENT[name]
    assert "Encendido" not in client.get(PATH).text.split(f'id="{name}"')[1].split("</tr>")[0]


@pytest.mark.parametrize("content", ["{", json.dumps({"values": dict.fromkeys(LOUD, "yes"), "history": []})])
def test_what_cannot_be_read_never_publishes(client, home, google, monkeypatch, content):
    for name, value in LOUD.items():
        monkeypatch.setenv(name, value)
    assert _acting() == RESULT
    (home / own.FILENAME).write_text(content, encoding="utf-8")
    assert _acting() == {**SILENT, "SEO_CUSTOMER_MAIL": "off"}


def test_a_service_switch_reaches_a_run_in_a_customers_profile(home, monkeypatch):
    """The SEO mail is sent from the customer's run, whose home is not the main one."""
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    own.save("SEO_CUSTOMER_MAIL", "on", "", "", home)
    tenant = home / "profiles" / "bl-uno"
    tenant.mkdir(parents=True)
    (tenant / own.FILENAME).write_text(json.dumps({"values": {"SEO_CUSTOMER_MAIL": "off"}, "history": []}), encoding="utf-8")
    token = set_hermes_home_override(tenant)
    try:
        assert own.service_value("SEO_CUSTOMER_MAIL") == "on"  # the owner's, not what the customer's profile says
    finally:
        reset_hermes_home_override(token)


def test_a_list_of_orders_in_coolify_is_shown_and_can_be_given_back(client, home, monkeypatch):
    from hermes_cli.bl_connect import whatsapp

    monkeypatch.setenv("BL_WHATSAPP_CONNECT", "messages,ord_1")
    assert "llamadas para 1 pedido(s)" in client.get(PATH).text
    _post(client, "guardar", "BL_WHATSAPP_CONNECT", "messages")
    assert whatsapp._offered("ord_1") == "messages"
    assert "El de antes: Mensajes para todos; mensajes y llamadas para 1 pedido(s)" in client.get(f"{PATH}?cambiar=BL_WHATSAPP_CONNECT").text
    _post(client, "guardar", "BL_WHATSAPP_CONNECT", "coolify", base="messages")
    assert whatsapp._offered("ord_1") == "all"
