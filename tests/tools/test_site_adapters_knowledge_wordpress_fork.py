"""The Chat Assistant's knowledge built from a WordPress site.

What these pin, in order of blast radius:

1. Only GETs, only published content: the builder never writes to the customer's site and
   never reads a draft or a password-protected page.
2. Nothing is made up: operational facts come from the site's own structured data, prices
   only for a single-price product in EUR/USD, and no catalogue (nor search) is advertised
   for a site with no shop.
3. The payload has bl-site's shape (pages, faq, articles, products, categories, catalogue),
   and the committed fixture the bot's tests read is exactly what the builder makes.
4. FAQ blocks (Details, Yoast, Rank Math) become question/answer pairs.
5. Search covers products, matching categories, and pages and posts.

Regenerate the bot fixture after a deliberate change with
``PYTHONPATH=. python3 tests/tools/test_site_adapters_knowledge_wordpress_fork.py --write`` with the test
environment's Python (the one ``scripts/run_tests.sh`` runs, which has pytest).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from tools.site_adapters import wordpress as wp
from tools.site_adapters.knowledge import source_for, with_etag
from tools.site_adapters.knowledge.contract import KnowledgeUnavailable
from tools.site_adapters.knowledge.html_text import faq_pairs, stated_facts

SITE = "https://tienda.example"
FIXTURE = (Path(__file__).resolve().parents[2] / "scripts" / "whatsapp-lead-bot" / "src" / "fixtures"
           / "wordpress-knowledge.json")
SEARCH_PATH = "/api/bl/knowledge/search?client=bl-tienda"
ENV = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE, "WP_USERNAME": "agentes",
       "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}

INDEX_BLOG = {"name": "Clínica Dental Sol", "description": "Odontología en Vigo", "home": SITE,
              "namespaces": ["oembed/1.0", "wp/v2"]}
INDEX_SHOP = {"name": "Tienda &amp; Papelería", "description": "Papelería en Lugo", "home": SITE,
              "namespaces": ["oembed/1.0", "wp/v2", "wc/store/v1"]}

DETAILS_FAQ = ("<h2>Preguntas</h2><details><summary>¿Abrís los sábados?</summary>"
               "<p>Sí, de 10:00 a 14:00.</p></details>")
YOAST_FAQ = ('<div class="schema-faq wp-block-yoast-faq-block"><div class="schema-faq-section">'
             '<strong class="schema-faq-question">¿Hacéis envíos?</strong>'
             '<p class="schema-faq-answer">A toda España en 48 h.</p></div></div>')
RANK_MATH_FAQ = ('<div class="rank-math-list-item"><h3 class="rank-math-question">¿Aceptáis Bizum?</h3>'
                 '<div class="rank-math-answer"><p>Sí, en tienda.</p></div></div>')

PAGES = [
    {"link": f"{SITE}/servicios/", "title": {"rendered": "Servicios"},
     "content": {"rendered": "<p>Implantes y <strong>ortodoncia</strong>.</p><script>x()</script>" + DETAILS_FAQ,
                 "protected": False}},
    {"link": f"{SITE}/privado/", "title": {"rendered": "Privado"},
     "content": {"rendered": "<p>Solo con contraseña</p>", "protected": True}},
]
POSTS = [
    {"link": f"{SITE}/blog/envios/", "title": {"rendered": "Cómo enviamos"},
     "excerpt": {"rendered": "<p>Todo sobre envíos.</p>"},
     "content": {"rendered": "<p>Texto.</p>" + YOAST_FAQ + RANK_MATH_FAQ, "protected": False}},
]
HOME_HTML = """<html><head><script type="application/ld+json">
{"@context":"https://schema.org","@graph":[
 {"@type":"WebSite","name":"x"},
 {"@type":"Dentist","telephone":"+34 986 000 000","email":"mailto:hola@tienda.example",
  "address":{"@type":"PostalAddress","streetAddress":"Rúa do Sol 1","postalCode":"36201","addressLocality":"Vigo"},
  "openingHoursSpecification":[{"dayOfWeek":["https://schema.org/Monday","https://schema.org/Friday"],
   "opens":"09:00","closes":"18:00"}]}]}
</script></head><body>Hola</body></html>"""

PEN = {"id": 11, "name": "Pluma &amp; tinta", "slug": "pluma", "permalink": f"{SITE}/producto/pluma/",
       "sku": "P-1", "is_in_stock": True, "short_description": "<p>Plumín <b>acero</b>.</p>",
       "prices": {"price": "2495", "currency_minor_unit": 2, "currency_code": "EUR", "price_range": None}}
VARIABLE = {**PEN, "id": 12, "name": "Cuaderno", "permalink": f"{SITE}/producto/cuaderno/", "sku": "",
            "is_in_stock": False,
            "prices": {"price": "500", "currency_minor_unit": 2, "currency_code": "EUR",
                       "price_range": {"min_amount": "500", "max_amount": "900"}}}
CATEGORIES = [
    {"id": 3, "name": "Plumas estilográficas", "count": 12, "permalink": f"{SITE}/categoria/plumas/"},
    {"id": 4, "name": "Vacía", "count": 0, "permalink": f"{SITE}/categoria/vacia/"},
    {"id": 5, "name": "Cuadernos", "count": 4, "permalink": f"{SITE}/categoria/cuadernos/"},
]


class FakeSite:
    """A WordPress answering ``routes`` {route: value}, recording every request."""

    def __init__(self, index, routes, home_html="", total=None, settings=None):
        self.routes = {"/": index, **routes}
        if settings is not None:
            self.routes["/wp/v2/settings"] = settings
        self.home_html = home_html
        self.total = total
        self.calls = []

    def __call__(self, method, url, headers, body):
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.calls.append({"method": method, "path": parsed.path, "query": query, "headers": headers,
                           "body": body})
        if not parsed.path.startswith("/wp-json"):
            return 200, {}, self.home_html.encode()
        route = parsed.path.removeprefix("/wp-json") or "/"
        if route not in self.routes:
            return 404, {}, json.dumps({"code": "rest_no_route", "message": "No route"}).encode()
        value = self.routes[route]
        value = value(query) if callable(value) else value
        headers = {"X-WP-TotalPages": "1"}
        if route == "/wc/store/v1/products" and self.total is not None:
            headers["X-WP-Total"] = str(self.total)
        return 200, headers, json.dumps(value).encode()

    def queries(self, route):
        return [c["query"] for c in self.calls if c["path"] == "/wp-json" + route]


def blog_site():
    return FakeSite(INDEX_BLOG, {"/wp/v2/pages": PAGES, "/wp/v2/posts": POSTS, "/wp/v2/search": []},
                    home_html=HOME_HTML,
                    settings={"language": "es_ES"})


def shop_site():
    def products(query):
        if query.get("search"):
            return [PEN] if "pluma" in query["search"].lower() else []
        return [PEN, VARIABLE]

    return FakeSite(INDEX_SHOP, {
        "/wp/v2/pages": PAGES[:1], "/wp/v2/posts": [],
        "/wc/store/v1/products": products,
        "/wc/store/v1/products/categories": CATEGORIES,
        "/wp/v2/search": lambda q: [{"title": "Cómo enviamos", "url": f"{SITE}/blog/envios/", "type": "post"}],
    }, total=1234)


def build(fake):
    return source_for(ENV, transport=fake).knowledge(SEARCH_PATH)


# ── 1. Read-only, published only ────────────────────────────────────────────

@pytest.mark.parametrize("factory", [blog_site, shop_site])
def test_every_request_is_a_get(factory):
    fake = factory()
    source = source_for(ENV, transport=fake)
    source.knowledge(SEARCH_PATH)
    source.search("pluma azul", 8)
    assert fake.calls and {c["method"] for c in fake.calls} == {"GET"}
    assert all(c["body"] is None for c in fake.calls)


def test_only_published_content_is_asked_for_and_protected_pages_are_skipped():
    fake = blog_site()
    payload = build(fake)
    assert fake.queries("/wp/v2/pages")[0]["status"] == "publish"
    assert fake.queries("/wp/v2/posts")[0]["status"] == "publish"
    assert f"{SITE}/privado/" not in payload["pages"]


def test_the_home_page_is_read_as_a_visitor_without_credentials():
    fake = blog_site()
    build(fake)
    home = [c for c in fake.calls if not c["path"].startswith("/wp-json")]
    assert len(home) == 1 and "Authorization" not in home[0]["headers"]
    rest = [c for c in fake.calls if c["path"].startswith("/wp-json")]
    assert all(c["headers"]["Authorization"].startswith("Basic ") for c in rest)


# ── 2. Nothing made up ──────────────────────────────────────────────────────

def test_a_site_without_shop_has_no_products_and_no_search():
    payload = build(blog_site())
    assert payload["products"] == [] and payload["categories"] == []
    assert payload["catalogue"] == {}, "no search_path: the bot must not run a catalogue search"


def test_operational_facts_are_only_what_the_site_states():
    payload = build(blog_site())
    assert payload["operational_facts"] == [
        "Teléfono: +34 986 000 000",
        "Email: hola@tienda.example",
        "Dirección: Rúa do Sol 1, 36201 Vigo",
        "Horario (según la web): Monday, Friday 09:00-18:00",
    ]


def test_a_home_on_www_still_reads_the_connected_site():
    fake = blog_site()
    fake.routes["/"] = {**INDEX_BLOG, "home": "https://www.tienda.example"}
    payload = build(fake)
    assert payload["business"]["site_url"] == "https://www.tienda.example"
    assert payload["operational_facts"], "the home page is read on the connected host"


def test_a_site_stating_nothing_gets_no_operational_facts():
    fake = blog_site()
    fake.home_html = "<html><body>Abrimos de 9 a 14</body></html>"
    assert build(fake)["operational_facts"] == []


def test_prices_only_for_single_price_products_in_eur_or_usd():
    products = build(shop_site())["products"]
    assert products[0]["price_eur"] == 24.95
    assert "price_eur" not in products[1] and "price_usd" not in products[1], "a 'from' price is not a price"
    gbp = {**PEN, "prices": {**PEN["prices"], "currency_code": "GBP"}}
    fake = shop_site()
    fake.routes["/wc/store/v1/products"] = [gbp]
    assert not {"price_eur", "price_usd"} & set(build(fake)["products"][0])


def test_a_shop_with_no_product_has_no_catalogue():
    fake = shop_site()
    fake.routes["/wc/store/v1/products"] = []
    assert build(fake)["catalogue"] == {}


# ── 3. bl-site's shape, and the bot's fixture ───────────────────────────────

def test_the_payload_has_the_bl_site_shape():
    payload = build(blog_site())
    assert set(payload) == {"business", "pages", "faq", "articles", "operational_facts",
                            "products", "categories", "catalogue"}
    assert payload["business"] == {"name": "Clínica Dental Sol", "description": "Odontología en Vigo",
                                   "site_url": SITE}
    page = payload["pages"][f"{SITE}/servicios/"]
    assert page["title"] == "Servicios" and page["lang"] == "es"
    assert "Implantes y ortodoncia." in page["text"] and "x()" not in page["text"]
    assert payload["articles"] == [{"title": "Cómo enviamos", "url": f"{SITE}/blog/envios/",
                                    "excerpt": "Todo sobre envíos."}]


def test_a_shop_carries_its_catalogue_and_search_path():
    payload = build(shop_site())
    assert payload["business"]["name"] == "Tienda & Papelería"
    assert payload["catalogue"] == {"product_count": 1234, "search_path": SEARCH_PATH}
    assert payload["products"][0] == {"name": "Pluma & tinta", "sku": "P-1", "description": "Plumín acero.",
                                      "price_eur": 24.95, "url": f"{SITE}/producto/pluma/", "in_stock": True}
    assert [c["name"] for c in payload["categories"]] == ["Plumas estilográficas", "Cuadernos"]
    assert payload["categories"][0] == {"name": "Plumas estilográficas", "url": f"{SITE}/categoria/plumas/",
                                        "products": 12}


def test_the_etag_follows_the_content_only():
    first, second = with_etag(build(shop_site())), with_etag(build(shop_site()))
    assert first["etag"] == second["etag"]
    fake = shop_site()
    fake.routes["/wc/store/v1/products/categories"] = CATEGORIES[:1]
    assert with_etag(build(fake))["etag"] != first["etag"]


def _fixture_payload():
    return with_etag(build(shop_site()) | {"faq": build(blog_site())["faq"],
                                            "operational_facts": build(blog_site())["operational_facts"]})


def test_the_bot_fixture_is_what_the_builder_makes():
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == _fixture_payload(), (
        "regenerate it: see this module's docstring")


# ── 4. FAQ blocks ───────────────────────────────────────────────────────────

def test_faq_blocks_become_pairs_with_their_page():
    faq = build(blog_site())["faq"]
    assert faq == {"es": [
        {"q": "¿Abrís los sábados?", "a": "Sí, de 10:00 a 14:00.", "url": f"{SITE}/servicios/"},
        {"q": "¿Hacéis envíos?", "a": "A toda España en 48 h.", "url": f"{SITE}/blog/envios/"},
        {"q": "¿Aceptáis Bizum?", "a": "Sí, en tienda.", "url": f"{SITE}/blog/envios/"},
    ]}


def test_prose_questions_are_not_faq():
    assert faq_pairs("<h2>¿Por qué nosotros?</h2><p>Porque sí.</p>") == []


def test_a_site_language_the_user_cannot_read_keys_the_faq_by_site():
    fake = blog_site()
    del fake.routes["/wp/v2/settings"]
    payload = build(fake)
    assert list(payload["faq"]) == ["site"]
    assert "lang" not in payload["pages"][f"{SITE}/servicios/"]


def test_an_author_phone_is_not_the_business_phone():
    html = '<script type="application/ld+json">{"@type":"Person","telephone":"600 000 000"}</script>'
    assert stated_facts(html) == []


def test_broken_json_ld_is_ignored():
    assert stated_facts('<script type="application/ld+json">{not json</script>') == []


# ── 5. Search ───────────────────────────────────────────────────────────────

def test_search_covers_products_categories_and_pages():
    fake = shop_site()
    found = source_for(ENV, transport=fake).search("pluma buena", 50)
    assert [p["name"] for p in found["products"]] == ["Pluma & tinta"]
    assert [c["name"] for c in found["categories"]] == ["Plumas estilográficas"]
    assert found["articles"] == [{"title": "Cómo enviamos", "url": f"{SITE}/blog/envios/", "excerpt": ""}]
    assert fake.queries("/wc/store/v1/products")[-1]["per_page"] == "12", "the limit is capped"


def test_search_on_a_site_without_shop_reads_pages_and_posts_only():
    fake = blog_site()
    fake.routes["/wp/v2/search"] = [{"title": "Servicios", "url": f"{SITE}/servicios/"}]
    found = source_for(ENV, transport=fake).search("implantes", 8)
    assert found == {"products": [], "categories": [],
                     "articles": [{"title": "Servicios", "url": f"{SITE}/servicios/", "excerpt": ""}]}
    assert not fake.queries("/wc/store/v1/products")


def test_an_empty_query_reads_nothing():
    fake = shop_site()
    assert source_for(ENV, transport=fake).search("   ", 8) == {"products": [], "categories": [], "articles": []}
    assert fake.calls == []


# ── sources ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("env,code", [
    ({"SITE_PLATFORM": "shopify"}, "unsupported_platform"),
    ({}, "unsupported_platform"),
    ({"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE}, "missing_credentials"),
    ({**ENV, "BL_SITE_URL": "http://tienda.example"}, "missing_credentials"),
])
def test_a_client_that_cannot_have_a_source_is_refused(env, code):
    with pytest.raises(KnowledgeUnavailable) as raised:
        source_for(env, transport=lambda *a: pytest.fail("no request expected"))
    assert raised.value.code == code


def test_the_real_transport_is_the_ssrf_safe_one():
    assert source_for(ENV).site._transport is wp.urllib_transport


if __name__ == "__main__" and "--write" in sys.argv:
    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE.write_text(json.dumps(_fixture_payload(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {FIXTURE}")
