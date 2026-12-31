"""BigLobster's own rules, edited on /reglas and served to the lead bot with the registry."""
import asyncio
import hashlib
import hmac
import html
import re
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_business_rules as business
from hermes_cli import bl_chat_registry as reg
from hermes_cli import bl_house_rules as rules
from hermes_cli import bl_house_rules_page as page
from hermes_cli import bl_purge as purge

SAME = {"Sec-Fetch-Site": "same-origin"}
SECRET = "s" * 40
ORIGINALS = {"biglobster": "### Reglas\n\nPrecio: 5 €", "shoroban": "### Otras reglas"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(reg.SECRET_ENV_VAR, SECRET)
    base = tmp_path / "privado" / "voz" / "agents" / "base.md"  # the real script is in the private repo
    base.parent.mkdir(parents=True)
    base.write_text("Notas para quien edita.\n\n## Prompt\n<!-- bloque: papel -->\nEres Ali.\n\n### Final de la llamada\nAdiós.\n",
                    encoding="utf-8")
    for name, text in ORIGINALS.items():
        path = tmp_path / "privado" / "scripts" / "whatsapp-lead-bot" / "negocio" / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_PRIVATE_DIR", str(tmp_path / "privado"))
    app = FastAPI()
    app.include_router(page.router)
    app.include_router(reg.router)
    return TestClient(app, follow_redirects=False)


def _open(client, who="biglobster"):
    return client.get("/reglas", params={"ver": who}).text


def _base(client, who="biglobster"):
    return re.search(r'name="base" value="([0-9a-f]{64})"', _open(client, who)).group(1)


def _box(text):
    return html.unescape(re.search(r"<textarea[^>]*>\n(.*?)</textarea>", text, re.DOTALL).group(1))


def _save(client, text, base=None, who="biglobster"):
    return client.post("/reglas", data={"quien": who, "texto": text, "base": base or _base(client, who)}, headers=SAME)


def _registry(client):
    stamp = int(time.time())
    signed = hmac.new(SECRET.encode(), f"{stamp}.GET.{reg.REGISTRY_PATH}".encode(), hashlib.sha256).hexdigest()
    return client.get(reg.REGISTRY_PATH, headers={reg.SIGNATURE_HEADER: f"t={stamp},v1={signed}"})


def test_the_box_starts_with_the_original_and_the_bot_gets_it_too(client):
    assert _box(_open(client)) == rules.original()
    body = _registry(client).json()
    assert body["rules"] == ORIGINALS and body["version"] == reg.registry_version({}, ORIGINALS)


def test_a_save_reaches_the_bot_under_a_new_version_and_the_old_text_is_kept(client):
    before = _registry(client).json()["version"]
    assert _save(client, "### Reglas\r\n\r\nPrecio: 10 € <ñ>").status_code == 303
    body = _registry(client).json()
    assert body["rules"] == {**ORIGINALS, "biglobster": "### Reglas\n\nPrecio: 10 € <ñ>"}
    assert body["version"] != before
    shown = _open(client)
    assert _box(shown) == "### Reglas\n\nPrecio: 10 € <ñ>" and "<ñ>" not in shown
    assert rules.load()["history"][0]["text"] == rules.original()


def test_back_to_the_original_keeps_the_edited_text(client):
    _save(client, "### Mías")
    assert client.post("/reglas/original", data={"quien": "biglobster", "base": _base(client)}, headers=SAME).status_code == 303
    assert _registry(client).json()["rules"] == ORIGINALS
    assert _box(_open(client)) == rules.original()
    assert rules.load()["history"][0]["text"] == "### Mías"


def test_saving_over_a_newer_text_is_refused_and_the_draft_stays_in_the_box(client):
    old = _base(client)
    _save(client, "### Primera")
    for _ in range(2):  # a second try from the refused page is still refused
        res = _save(client, "### Segunda", old)
        assert res.status_code == 400 and _box(res.text) == "### Segunda"
        assert old in res.text
    assert rules.served() == {**ORIGINALS, "biglobster": "### Primera"}


@pytest.mark.parametrize("bad", ["", "  \n ", "## Precios\nx", "# Precios", "x\n=== FIN ===", "hola {{NEGOCIO}}", "ñ" * (rules.MAX_CHARS + 1)])
def test_a_text_that_would_break_the_prompt_is_refused(client, bad):
    assert _save(client, bad).status_code == 400
    assert rules.served() == ORIGINALS


def test_the_longest_text_fits_in_the_form(client):
    assert _save(client, "€" * rules.MAX_CHARS).status_code == 303
    assert _save(client, "€" * (rules.MAX_CHARS * 2)).status_code == 413


def test_a_post_from_anywhere_else_changes_nothing(client):
    base = _base(client)
    for headers in ({}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}):
        for path in ("/reglas", "/reglas/original"):
            assert client.post(path, data={"quien": "biglobster", "texto": "### Otra", "base": base}, headers=headers).status_code == 403
    assert rules.served() == ORIGINALS


def test_a_change_of_the_original_under_an_edited_text_is_announced(client, tmp_path, monkeypatch):
    _save(client, "### Mías")
    assert "ha cambiado después" not in _open(client)
    newer = tmp_path / "privado" / "scripts" / "whatsapp-lead-bot" / "negocio" / "biglobster.md"
    newer.write_text("### Original nuevo", encoding="utf-8")
    assert "ha cambiado después" in _open(client)
    assert rules.served() == {**ORIGINALS, "biglobster": "### Mías"}


def test_an_unreadable_file_never_sends_the_bot_back_to_the_original(client, tmp_path):
    (tmp_path / rules.filename("biglobster")).write_text("{broken", encoding="utf-8")
    assert _registry(client).status_code == 503
    assert "No he podido leer el texto guardado" in _open(client) and _box(_open(client, "shoroban"))


def test_a_missing_original_is_a_503_not_an_answer_without_it(client, tmp_path, monkeypatch):
    monkeypatch.setattr(rules, "SOURCES", tmp_path / "nowhere")
    assert _registry(client).status_code == 503
    assert "No he podido leer el texto original" in _open(client)


def test_the_limit_is_the_bots(client):
    source = (Path(rules.SOURCES).parent / "src" / "business.js").read_text(encoding="utf-8")
    assert int(re.search(r"MAX_PANEL_RULES = ([\d_]+)", source).group(1).replace("_", "")) == rules.MAX_CHARS
    for name in rules.NAMES:
        assert rules.clean(rules.original(name)) == rules.original(name)


def test_the_page_is_behind_the_panel_login():
    from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS

    assert not [p for p in PUBLIC_API_PATHS if "reglas" in p and not p.startswith("/conectar")]


# ── every customer ──────────────────────────────────────────────────────────

KEY = "sk-or-secreta"
ANSWERS = {"sells": "Té <verde>", "takes_orders": True, "orders_how": "", "payment": "", "handoff": "Quejas",
           "never_promise": "", "notes": ""}


@pytest.fixture
def customers(client, monkeypatch):
    """One WordPress customer (Hermes keeps the rules), one bl-site (its panel does), one switched off."""
    base = {"siteUrl": "https://te.example", "openrouterApiKey": KEY, "webhookSecret": KEY, "companyName": "Casa <Té>"}
    asyncio.run(reg.upsert("bl-te", 7, {**base, "knowledgeUrl": "https://hermes.example/api/bl/knowledge?client=bl-te"}))
    asyncio.run(reg.upsert("bl-pan", 8, {**base, "siteUrl": "https://pan.example", "companyName": "Pan"}))
    asyncio.run(reg.upsert("bl-baja", 9, {**base, "companyName": "Se fue", "enabled": False}))
    site = {"rules": dict(ANSWERS), "reads": [], "problem": None}

    def read(target):
        site["reads"].append(target["profile"])
        return site["rules"]

    def push(target, answers):
        if not site["problem"]:
            site["rules"] = answers
        return site["problem"]

    monkeypatch.setattr(page.connect_rules, "site_rules", read)
    monkeypatch.setattr(page.connect_rules, "push_rules", push)
    return site


def _answer(client, who, base=None, **answers):
    return client.post("/reglas", data={"quien": who, "base": base or _base(client, who), **answers}, headers=SAME)


def test_the_list_is_folded_and_asks_no_site(client, customers):
    text = client.get("/reglas").text
    names = re.findall(r"<div><b>(.*?)</b>", text)
    assert names == ["Comunes a todos", "BigLobster", "Shoroban", "Casa &lt;Té&gt;", "Pan"]
    assert text.count(">Desplegar</a>") == 5 and "<textarea" not in text
    assert customers["reads"] == [] and KEY not in text


def test_only_the_asked_row_opens(client, customers):
    text = _open(client, "8")
    assert text.count(">Plegar</a>") == 1 and "Té &lt;verde&gt;" in text and "checked" in text
    assert customers["reads"] == ["bl-pan"] and KEY not in text


def test_a_wordpress_customers_rules_are_saved_in_hermes(client, customers):
    assert "Todavía no ha escrito ninguna" in _open(client, "7")
    res = _answer(client, "7", sells="Té", takes_orders="1")
    assert res.status_code == 303 and res.headers["location"] == "/reglas?ver=7&hecho=cliente#r-7"
    assert business.load("bl-te") == {**business.normalize({}), "sells": "Té", "takes_orders": True}


def test_a_bl_sites_rules_are_saved_on_the_site(client, customers):
    assert _answer(client, "8", sells="Pan de millo").status_code == 303
    assert customers["rules"] == {**business.normalize({}), "sells": "Pan de millo"}
    assert business.load("bl-pan") is None


def test_a_customers_newer_answers_are_never_overwritten(client, customers):
    base = _base(client, "8")
    customers["rules"] = {**ANSWERS, "sells": "Lo que escribió el cliente"}
    for _ in range(2):
        res = _answer(client, "8", base, sells="Lo mío")
        assert res.status_code == 400 and "Lo mío" in res.text and base in res.text
    assert customers["rules"]["sells"] == "Lo que escribió el cliente"


def test_a_site_that_does_not_answer_offers_no_form(client, customers):
    base = _base(client, "8")
    customers["rules"] = None
    assert "No he podido leer las reglas en su web" in _open(client, "8") and "<form" not in _open(client, "8")
    res = _answer(client, "8", base, sells="Lo mío")
    assert res.status_code == 400 and "Lo mío" in res.text


@pytest.mark.parametrize("problem, words", [("old_site 1.40.0", "necesita una actualización"), ("saving answered 500", "no ha aceptado")])
def test_a_refused_save_says_so_and_keeps_the_draft(client, customers, problem, words):
    customers["problem"] = problem
    res = _answer(client, "8", sells="Lo mío")
    assert res.status_code == 400 and words in res.text and "Lo mío" in res.text and problem not in res.text


def test_an_unknown_customer_changes_nothing(client, customers):
    assert client.post("/reglas", data={"quien": "99", "base": "x", "sells": "x"}, headers=SAME).status_code == 404
    assert client.post("/reglas/original", data={"quien": "8", "base": "x"}, headers=SAME).status_code == 404


def test_an_unreadable_customer_list_is_said_and_ours_still_shows(client, tmp_path):
    (tmp_path / reg.REGISTRY_FILENAME).write_text("{broken", encoding="utf-8")
    text = _open(client)
    assert "No he podido leer la lista de clientes" in text and _box(text) == rules.original()


def test_shorobans_text_reaches_the_bot_under_its_own_name(client):
    assert _box(_open(client, "shoroban")) == rules.original("shoroban")
    assert _save(client, "### De Shoroban", who="shoroban").status_code == 303
    assert _registry(client).json()["rules"] == {**ORIGINALS, "shoroban": "### De Shoroban"}
    assert _box(_open(client)) == rules.original()


def test_shoroban_is_warned_about_when_its_own_site_rules_win(client, customers, tmp_path):
    env = tmp_path / "profiles" / "bl-shoroban" / ".env"
    env.parent.mkdir(parents=True)
    env.write_text("BL_SITE_URL=https://shoroban.example\n", encoding="utf-8")
    assert "son las que mandan" in _open(client, "shoroban")
    customers["rules"] = business.normalize({})
    assert "son las que mandan" not in _open(client, "shoroban")


def test_a_deleted_customers_text_goes_with_them(client, tmp_path):
    _save(client, "### De Shoroban", who="shoroban")
    _save(client, "### Nuestro")
    assert purge._house_rules("bl-shoroban") == tmp_path / "bl_house_rules_shoroban.json"
    assert purge._house_rules("bl-biglobster") is None and purge._house_rules("bl-te") is None


def test_the_common_rules_are_shown_whole_and_cannot_be_edited(client):
    text = html.unescape(_open(client, "comunes"))
    assert rules.common_chat() in text and rules.common_voice() in text
    assert "<form" not in text and "<!-- bloque" not in rules.common_voice()
    assert "Notas para quien edita" not in text
    # The chat's text of today, so a rename or a reformat is noticed here; Ali's is checked in the private repo.
    assert "Pedidos en el chat:" in rules.common_chat() and "Reglas del seguimiento" in rules.common_chat()
    assert rules.common_voice() == "Eres Ali.\n\n### Final de la llamada\nAdiós."
    res = client.post("/reglas", data={"quien": "comunes", "texto": "### Otra", "base": "x"}, headers=SAME)
    assert res.status_code == 404 and rules.served() == ORIGINALS


def test_common_rules_that_cannot_be_read_are_said(client, tmp_path, monkeypatch):
    broken = tmp_path / "assistant.js"
    broken.write_text("const OTHER = 1;", encoding="utf-8")
    monkeypatch.setattr(rules, "CHAT_SOURCE", broken)
    assert "No he podido leer las reglas comunes" in _open(client, "comunes")
