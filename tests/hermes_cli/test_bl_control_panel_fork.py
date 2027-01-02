"""The button that opens a customer's panel: only ours, never the password, always written down."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_control_pages, bl_purge
from hermes_cli import bl_control_panel as panel
from hermes_cli.bl_connect import chat, domain, flow

SAME = {"sec-fetch-site": "same-origin"}
SITE = "https://s-uno.example.com"
SECRET = "la-clave-del-panel"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _customer(tmp_path, "bl-uno")
    return tmp_path


def _customer(home, name, site=SITE, extra=""):
    folder = home / "profiles" / name
    folder.mkdir(parents=True)
    (folder / ".env").write_text(f"BL_SITE_URL={site}\nBL_SITE_PANEL_PASSWORD={SECRET}\nCUSTOMER_NAME=Uno\n{extra}", encoding="utf-8")


@pytest.fixture
def site(monkeypatch, home):
    """The customer's site: what it was asked, and what it answers to the code request."""
    state = {"calls": [], "code": (200, {"code": "abc_DEF-123"}), "login": (200, {"token": "jwt"})}

    def call(method, url, body=None, headers=None, **_kw):
        state["calls"].append((url, body, headers))
        # Written down before the site hears anything.
        assert json.loads(panel.log_path(home, "bl-uno").read_text(encoding="utf-8"))["entries"]
        return state["login"] if url.endswith("/login") else state["code"]

    monkeypatch.setattr(domain, "_json_call", call)
    monkeypatch.setattr(flow, "registry_automation_key", lambda url: None)
    monkeypatch.setattr(domain, "_profile_env", lambda name: {"BL_SITE_URL": SITE, "BL_SITE_PANEL_PASSWORD": SECRET})
    assert chat.domain is domain
    return state


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(bl_control_pages.router)
    return TestClient(app, follow_redirects=False)


def _enter(client, profile="bl-uno", headers=SAME):
    return client.post(panel.PATH, data={"perfil": profile}, headers=headers)


def test_the_button_opens_the_panel_and_leaves_a_record(client, home, site):
    page = client.get("/control/perfil?nombre=bl-uno").text
    assert f'action="{panel.PATH}" target="_blank"' in page and "Todavía no has entrado" in page
    answer = _enter(client)
    assert answer.status_code == 200
    assert f'content="0;url={SITE}/panel#soporte=abc_DEF-123"' in answer.text
    assert SECRET not in answer.text and "jwt" not in answer.text and answer.headers["cache-control"] == "no-store"
    assert [u for u, *_ in site["calls"]] == [f"{SITE}/api/auth/login", f"{SITE}/api/auth/support-code"]
    _enter(client)
    log = panel.log_path(home, "bl-uno").read_text(encoding="utf-8")
    assert [e["result"] for e in json.loads(log)["entries"]] == ["Entrada abierta"] * 2
    assert SECRET not in log and "abc_DEF-123" not in log
    assert client.get("/control/perfil?nombre=bl-uno").text.count("Entrada abierta") == 2


@pytest.mark.parametrize("key, answer, words", [
    ("code", (404, None), "1.59.0"), ("code", (500, None), "respuesta 500"), ("login", (401, None), "no ha aceptado"),
    ("code", (200, {"code": '"><script>'}), "respuesta 200")])
def test_an_entry_that_fails_says_why_and_is_written_down_too(client, home, site, key, answer, words):
    site[key] = answer
    page = _enter(client)
    assert page.status_code == 502 and words in page.text and "http-equiv" not in page.text and SECRET not in page.text
    assert words in panel.entries(home, "bl-uno")[0]["result"]


@pytest.mark.parametrize("headers", [{}, {"sec-fetch-site": "cross-site"}])
def test_a_form_from_somewhere_else_is_refused(client, home, site, headers):
    assert _enter(client, headers=headers).status_code == 403
    assert not site["calls"] and not panel.log_path(home, "bl-uno").exists()


def test_without_a_record_there_is_no_entry(client, home, site):
    path = panel.log_path(home, "bl-uno")
    path.parent.mkdir()
    path.write_text("{", encoding="utf-8")
    assert "no he entrado" in _enter(client).text and not site["calls"]
    assert path.read_text(encoding="utf-8") == "{"
    assert "no se puede entrar" in client.get("/control/perfil?nombre=bl-uno").text


def test_only_our_own_sites_over_https_have_the_button(client, home, site):
    _customer(home, "bl-wp", "https://wp.example.com", "SITE_PLATFORM=wordpress\n")
    _customer(home, "bl-http", "http://plain.example.com")
    for name in ("bl-wp", "bl-http", "../bl-uno", "nadie", ""):
        assert _enter(client, name).status_code == 502
    assert panel.PATH not in client.get("/control/perfil?nombre=bl-wp").text
    assert not site["calls"]


def test_the_record_goes_with_the_customer(home):
    path = panel.log_path(home, "bl-uno")
    path.parent.mkdir()
    path.write_text('{"entries": []}', encoding="utf-8")
    other = panel.log_path(home, "bl-dos")
    other.write_text('{"entries": []}', encoding="utf-8")
    found = bl_purge._search_console_files({"profile": "bl-uno", "sites": []})
    assert path in found and other not in found
