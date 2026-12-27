"""Changing a limit on ``/control/ajustes``: only what may be changed, twice asked, and written down."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_control, bl_control_pages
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
    ("OPENROUTER_API_KEY", "x"), ("SHORTS_PUBLISH_MODE", "live"), ("", "1")])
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
        {"values": {"FLOW_MAX_PER_DAY": "500", "SHORTS_PUBLISH_MODE": "live", "SHORTS_CRITIC": ["off"]}, "history": []}), encoding="utf-8")
    assert flow_inbox.max_per_day() == 2 and env("SHORTS_PUBLISH_MODE") == "" and env("SHORTS_CRITIC", "on") == "on"


def test_a_customers_agent_does_not_read_them(home, monkeypatch):
    own.save("FLOW_MAX_PER_DAY", "4", "", "2", home)
    tenant = home / "profiles" / "bl-uno"
    tenant.mkdir(parents=True)
    monkeypatch.setenv("HERMES_HOME", str(tenant))
    assert flow_inbox.max_per_day() == 2


def test_every_limit_that_can_change_is_on_the_page_and_allows_its_default():
    defaults = {name: default for name, _what, default in bl_control.LIMITS}
    for name, choices in own.SETTINGS.items():
        assert defaults[name] in {c.value for c in choices}
