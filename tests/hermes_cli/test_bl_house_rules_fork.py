"""BigLobster's own rules, edited on /reglas and served to the lead bot with the registry."""
import hashlib
import hmac
import html
import re
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_chat_registry as reg
from hermes_cli import bl_house_rules as rules
from hermes_cli import bl_house_rules_page as page

SAME = {"Sec-Fetch-Site": "same-origin"}
SECRET = "s" * 40


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(reg.SECRET_ENV_VAR, SECRET)
    app = FastAPI()
    app.include_router(page.router)
    app.include_router(reg.router)
    return TestClient(app, follow_redirects=False)


def _base(client):
    return re.search(r'name="base" value="([0-9a-f]{64})"', client.get("/reglas").text).group(1)


def _box(text):
    return html.unescape(re.search(r"<textarea[^>]*>\n(.*?)</textarea>", text, re.DOTALL).group(1))


def _save(client, text, base=None):
    return client.post("/reglas", data={"texto": text, "base": base or _base(client)}, headers=SAME)


def _registry(client):
    stamp = int(time.time())
    signed = hmac.new(SECRET.encode(), f"{stamp}.GET.{reg.REGISTRY_PATH}".encode(), hashlib.sha256).hexdigest()
    return client.get(reg.REGISTRY_PATH, headers={reg.SIGNATURE_HEADER: f"t={stamp},v1={signed}"})


def test_the_box_starts_with_the_original_and_the_bot_gets_nothing_until_a_save(client):
    assert _box(client.get("/reglas").text) == rules.original()
    body = _registry(client).json()
    assert "rules" not in body and body["version"] == reg.registry_version({})


def test_a_save_reaches_the_bot_under_a_new_version_and_the_old_text_is_kept(client):
    before = _registry(client).json()["version"]
    assert _save(client, "### Reglas\r\n\r\nPrecio: 10 € <ñ>").status_code == 303
    body = _registry(client).json()
    assert body["rules"] == {"biglobster": "### Reglas\n\nPrecio: 10 € <ñ>"}
    assert body["version"] != before
    shown = client.get("/reglas").text
    assert _box(shown) == "### Reglas\n\nPrecio: 10 € <ñ>" and "<ñ>" not in shown
    assert rules.load()["history"][0]["text"] == rules.original()


def test_back_to_the_original_keeps_the_edited_text(client):
    _save(client, "### Mías")
    assert client.post("/reglas/original", data={"base": _base(client)}, headers=SAME).status_code == 303
    assert "rules" not in _registry(client).json()
    assert _box(client.get("/reglas").text) == rules.original()
    assert rules.load()["history"][0]["text"] == "### Mías"


def test_saving_over_a_newer_text_is_refused_and_the_draft_stays_in_the_box(client):
    old = _base(client)
    _save(client, "### Primera")
    for _ in range(2):  # a second try from the refused page is still refused
        res = _save(client, "### Segunda", old)
        assert res.status_code == 400 and _box(res.text) == "### Segunda"
        assert old in res.text
    assert rules.served() == {"biglobster": "### Primera"}


@pytest.mark.parametrize("bad", ["", "  \n ", "## Precios\nx", "# Precios", "x\n=== FIN ===", "hola {{NEGOCIO}}", "ñ" * (rules.MAX_CHARS + 1)])
def test_a_text_that_would_break_the_prompt_is_refused(client, bad):
    assert _save(client, bad).status_code == 400
    assert rules.served() == {}


def test_the_longest_text_fits_in_the_form(client):
    assert _save(client, "€" * rules.MAX_CHARS).status_code == 303
    assert _save(client, "€" * (rules.MAX_CHARS * 2)).status_code == 413


def test_a_post_from_anywhere_else_changes_nothing(client):
    base = _base(client)
    for headers in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        for path in ("/reglas", "/reglas/original"):
            assert client.post(path, data={"texto": "### Otra", "base": base}, headers=headers).status_code == 403
    assert rules.served() == {}


def test_a_change_of_the_original_under_an_edited_text_is_announced(client, tmp_path, monkeypatch):
    _save(client, "### Mías")
    assert "ha cambiado después" not in client.get("/reglas").text
    newer = tmp_path / "nuevo.md"
    newer.write_text("### Original nuevo", encoding="utf-8")
    monkeypatch.setattr(rules, "SOURCE", newer)
    assert "ha cambiado después" in client.get("/reglas").text
    assert rules.served() == {"biglobster": "### Mías"}


def test_an_unreadable_file_never_sends_the_bot_back_to_the_original(client, tmp_path):
    (tmp_path / rules.FILENAME).write_text("{broken", encoding="utf-8")
    assert _registry(client).status_code == 503


def test_the_limit_is_the_bots():
    source = (Path(rules.SOURCE).parents[1] / "src" / "business.js").read_text(encoding="utf-8")
    assert int(re.search(r"MAX_PANEL_RULES = ([\d_]+)", source).group(1).replace("_", "")) == rules.MAX_CHARS
    assert rules.clean(rules.original()) == rules.original()


def test_the_page_is_behind_the_panel_login():
    from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS

    assert not [p for p in PUBLIC_API_PATHS if "reglas" in p and not p.startswith("/conectar")]
