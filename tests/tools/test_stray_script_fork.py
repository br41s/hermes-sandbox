"""Letters of another alphabet never reach a customer's e-mail or site (tools/stray_script.py, fork).

The case is real: «si quien公共 responde…» left in the Off-Site GEO Scout's e-mail of 2026-12-22.
"""

import json

import pytest

from tests.tools import test_geo_scout_tool_fork as scout
from tools import bl_site_product_tool as product
from tools import bl_site_publish_tool as publish
from tools import stray_script

SLIP = "4. Pega el texto; si quien公共 responde no es Daniel Pires, cambia solo esa frase."
SITE = "https://cliente.example"

profile, smtp = scout.profile, scout.smtp  # its fixtures


@pytest.mark.parametrize("text", [
    "Año, niño, «œuvre», Straße, Łódź, naïve… 25 % — 3 m², 120 ㎡, 5 µm, 10 Ω, π, H₂O, ✅ 🇪🇸, 1.ª, №",
    "[Guía](https://x.example/公共) y https://x.example/страница",
    "Это ответ на форуме: Smart Servicios помогает владельцам жилья на Майорке.",
    "", None,
])
def test_clean_text_passes(text):
    assert stray_script.passages(text) == []


@pytest.mark.parametrize("slip", ["公共", "これ", "그리고", "который", "และ", "هذا", "，"])
def test_a_slip_is_quoted_with_the_words_around_it(slip):
    [passage] = stray_script.passages(f"El texto que te damos {slip} va sin firma y sin enlaces.")
    assert slip in passage and "te damos" in passage and "va sin firma" in passage


def test_the_scout_refuses_the_slip_sends_nothing_and_accepts_the_corrected_call(profile, smtp):
    refused = scout.brief(how_to_post=SLIP)
    assert "'how_to_post'" in refused["error"] and "quien公共 responde" in refused["error"]
    assert smtp.messages == []
    assert scout.brief(how_to_post=SLIP.replace("公共", ""))["sent"] is True


def test_the_scouts_asset_may_be_in_the_platforms_alphabet_but_its_instructions_may_not(profile, smtp):
    russian = "Здравствуйте! Мы устанавливаем маркизы в Виго уже двадцать лет."
    assert "'rules'" in scout.brief(rules=russian)["error"]
    assert scout.brief(asset=russian)["sent"] is True


@pytest.fixture
def site(monkeypatch):
    """A bl-site whose config and post already say «寿司»; records the writes."""
    writes = []

    def http(method, url, body=None, token=None, headers=None):
        if method == "GET":
            return {"company_name": "Bar 寿司"} if url.endswith("/config") else {"id": 7, "content": "Menú пример."}
        writes.append((method, url, body))
        return {"success": True, "id": 7}

    monkeypatch.setattr(publish, "_get_site_credentials", lambda: (SITE, "pw"))
    monkeypatch.setattr(publish, "_get_jwt", lambda url, pw: "jwt")
    monkeypatch.setattr(publish, "_http_json", http)
    return writes


@pytest.mark.parametrize("args", [
    {"action": "create_blog_post", "title": "Guía", "content": SLIP},
    {"action": "update_blog_post", "post_id": "7", "content": SLIP},
    {"action": "update_blog_post", "post_id": "7", "badges": ["Guía", "quien公共 responde"]},
    {"action": "propose_edit", "post_id": "7", "base_hash": "h", "content": SLIP},
    {"action": "update_page_text", "field": "page_home_title", "value": SLIP},
])
def test_no_site_text_is_saved_with_a_slip(site, args):
    assert "quien公共 responde" in json.loads(publish.bl_site_publish(**args))["error"]
    assert site == []


def test_what_the_site_already_says_is_not_a_slip(site):
    kept = publish.bl_site_publish("update_blog_post", post_id="7", content="El Bar 寿司 abre hoy. Menú пример.")
    assert json.loads(kept)["success"] is True and len(site) == 1


def test_wordpress_is_checked_too(monkeypatch):
    monkeypatch.setattr(publish, "_without_panel", lambda action: True)
    calls = []
    monkeypatch.setattr(publish, "_publish_wordpress", lambda action, args, err: calls.append(action) or "{}")
    assert "公共" in json.loads(publish.bl_site_publish("set_meta_description", post_id="7", value=SLIP))["error"]
    assert "set_meta_description" not in calls


def test_a_product_sheet_keeps_the_feeds_own_name_and_refuses_a_slip(monkeypatch):
    writes = []

    def request(method, url, token, body=None):
        if method == "PUT":
            writes.append(body)
        return {"feed": {"name": "Tinta 墨"}, "status": "enriched"}

    monkeypatch.setattr(product, "_get_site_credentials", lambda: (SITE, "pw"))
    monkeypatch.setattr(product, "_get_jwt", lambda url, pw: "jwt")
    monkeypatch.setattr(product, "_request", request)

    def write(text):
        args = {"action": "write_sheet", "sku": "1", "description_md": text}
        return json.loads(product._tool_call(lambda a: product.bl_site_product(**a), args))

    assert "公共" in write(SLIP)["error"] and writes == []
    assert write("Tinta 墨 para caligrafía, en frasco.")["success"] is True and len(writes) == 1
