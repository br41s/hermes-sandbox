"""The connect page's onboarding questions: topics, the site's weekly total and Search Console."""

import base64
import json

import pytest

import scripts.provision_bl_client as provisioning
from hermes_cli.bl_connect import flow, pages, search_console


def _step(agents, lang="es", **session):
    return pages._choices_step({"order": {"order_id": "o", "runs_per_week": 2, "agents": agents, "lang": lang},
                                "csrf": "x", "publish_modes": ["live", "draft"], **session}, None)


def test_a_writer_makes_the_page_ask_what_the_customer_sells():
    page = _step(["gap-hunter"], topics="Bicis <b>")
    assert 'name="topics"' in page and "required>Bicis &lt;b&gt;</textarea>" in page
    assert "total de tu web" in page and "máximo 2 por semana" in page


def test_without_a_writer_there_is_nothing_to_ask():
    assert 'name="topics"' not in _step(["maintenance"])


def test_two_writers_cannot_be_offered_one_article_between_them():
    page = _step(["gap-hunter", "product-articles"])
    assert 'value="1"' not in page and 'value="2" selected' in page


@pytest.mark.parametrize("call", ["provision", "add_agents"])
def test_the_topics_reach_provisioning_as_a_clean_list(monkeypatch, call):
    seen = {}
    monkeypatch.setattr(provisioning, call, lambda *a, **kw: seen.update(kw) or {"profile": "p", "jobs": []})
    order = {"order_id": "o", "slug": "bl-x", "client_name": "X", "agents": ["gap-hunter"]}
    session = {"site": {"url": "https://x.example", "add_to": "bl-x"}, "openrouter_key": "k",
               "wp": {"user": "u", "password": "p"}, "topics": "- Bicis\n\nTaller\n"}
    if call == "provision":
        session["site"].pop("add_to")
        flow.provision_site(order, session, "live", 2)
    else:
        flow.add_site_agents(order, session, runs_per_week=2)
    assert seen["topics"] == ["Bicis", "Taller"]


def test_the_search_console_steps_show_the_address_and_never_the_key(monkeypatch):
    key = {"client_email": "lector@proyecto.iam.gserviceaccount.com", "private_key": "SECRETO"}
    monkeypatch.setenv("GSC_SERVICE_ACCOUNT_B64", base64.b64encode(json.dumps(key).encode()).decode())
    for lang in ("es", "en"):
        card = search_console.card(lang, {})
        assert key["client_email"] in card and "SECRETO" not in card


@pytest.mark.parametrize("raw", ["", "no-es-base64", base64.b64encode(b"[]").decode()])
def test_without_a_readable_key_there_is_no_card(monkeypatch, raw):
    monkeypatch.setenv("GSC_SERVICE_ACCOUNT_B64", raw)
    assert search_console.card("es", {}) == ""
