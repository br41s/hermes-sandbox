"""The Product Guide on a WordPress profile: catalogue reads, photos and buy buttons.

What these pin, in order of blast radius:

1. An agent body on WordPress shows images from the site itself only, and its raw HTML
   stays escaped: a guide's product photos survive, a foreign image never reaches the page.
2. Every product URL and photo is the one WooCommerce returned, never one built here.
3. The catalogue reads answer from the public Store API, in-stock only where the guide picks
   products, and say so plainly on a site with no shop.
4. list_guides tells which product already has its guide.
5. The manifest says a shop with no product has no catalogue.
"""

import pytest

from tests.tools.test_site_adapters_wordpress_fork import INDEX, LONG_BODY, SITE, FakeWP, call, wire
from tools.site_adapters import wordpress as wp

PHOTO = f"{SITE}/wp-content/uploads/2026/11/boli.jpg"
BOLI = {
    "id": 11, "name": "Bolígrafo &amp; recambio", "slug": "boli-azul", "permalink": f"{SITE}/producto/boli-azul/",
    "sku": "B-1", "is_in_stock": True, "stock_availability": {"text": "Hay existencias", "class": "in-stock"},
    "prices": {"price": "1995", "currency_minor_unit": 2, "currency_code": "EUR"},
    "categories": [{"id": 3, "name": "Bolígrafos", "slug": "boligrafos"}], "brands": [{"name": "Pilot"}],
    "images": [{"src": PHOTO, "alt": "Bolígrafo azul"}, {"src": f"{SITE}/wp-content/uploads/b2.jpg", "alt": ""}],
    "short_description": "<p>Tinta <strong>gel</strong>.</p>",
    "description": "<p>Punta 0,7 mm.</p><ul><li>Recargable</li></ul><script>alert(1)</script>",
    "attributes": [{"name": "Color", "terms": [{"name": "Azul"}, {"name": "Negro"}]}],
}
AGOTADO = {**BOLI, "id": 12, "slug": "agotado", "is_in_stock": False}
CATEGORIES = [
    {"id": 3, "name": "Bolígrafos", "slug": "boligrafos", "count": 12, "permalink": f"{SITE}/categoria/boligrafos/"},
    {"id": 4, "name": "Vacía", "slug": "vacia", "count": 0, "permalink": f"{SITE}/categoria/vacia/"},
]


@pytest.fixture
def env(monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    return values


# ── 1. Images in an agent body ──────────────────────────────────────────────

def test_a_guide_keeps_its_product_photo_and_buy_link():
    html = wp.render_markdown(f"[![Boli]({PHOTO})]({BOLI['permalink']})\n\n"
                              f"[Ver precio y comprar]({BOLI['permalink']})", wp.site_hosts(SITE))
    assert f'<a href="{BOLI["permalink"]}"><img alt="Boli" src="{PHOTO}"></a>' in html
    assert f'<a href="{BOLI["permalink"]}">Ver precio y comprar</a>' in html


@pytest.mark.parametrize("markdown", [
    "Texto ![pixel](https://evil.example/p.gif) sigue",
    "[![otra tienda](https://otra-tienda.example/boli.jpg)](https://tienda.example/producto/boli/)",
    "![sin src]()",
])
def test_an_image_from_another_host_is_removed_and_the_text_kept(markdown):
    html = wp.render_markdown(markdown, wp.site_hosts(SITE))
    assert "<img" not in html
    if "sigue" in markdown:
        assert "Texto" in html and "sigue" in html
    assert "<a " not in html, "a link left with nothing in it is dropped as well"


ADVERSARIAL_SRCS = [
    "https:\\\\evil.com/x.png",
    "https:/\\evil.com/x.png",
    "\\\\evil.com/x.png",
    "//evil.com/x.png",
    "/\\evil.com/x.png",
    "HTTPS://EVIL.com/x.png",
    "https://tienda.example.evil.com/x.png",
    "https://user@evil.com/x.png",
    "https://user@tienda.example/x.png",
    "data:image/png;base64,iVBORw0KGgo=",
    "javascript:alert(1)",
    "wp-content/uploads/x.png",
    "/",
    "ftp://tienda.example/x.png",
]


@pytest.mark.parametrize("src", ADVERSARIAL_SRCS)
def test_an_image_that_could_load_from_elsewhere_is_never_kept(src):
    """Checked twice: as the src the renderer sees, and through Markdown (which unescapes
    backslashes), since browsers read a backslash as a slash where urlparse sees no host."""
    own = wp._OwnImages(None, wp.site_hosts(SITE))
    image = wp.etree.Element("img", {"src": src})
    assert own._foreign(image), src
    html = wp.render_markdown(f"Antes ![x](<{src}>) después", wp.site_hosts(SITE))
    assert "<img" not in html, (src, html)
    assert "Antes" in html and "después" in html


def test_the_www_host_and_relative_paths_are_the_sites_own():
    html = wp.render_markdown("![a](https://www.tienda.example/a.jpg) ![b](/wp-content/uploads/b.jpg) "
                              "![c](HTTPS://TIENDA.example/c.jpg)", wp.site_hosts(SITE))
    assert html.count("<img") == 3


def test_without_image_hosts_the_renderer_is_unchanged():
    assert "<img" in wp.render_markdown("![x](https://evil.example/p.gif)")


def test_raw_html_buy_buttons_stay_escaped():
    """The bl-site markup is not ours to emit on WordPress: an administrator's Application
    Password publishes unfiltered HTML, so it reaches the page as text."""
    html = wp.render_markdown('<a href="/productos/x" class="guide-buy">Ver precio y comprar</a>',
                              wp.site_hosts(SITE))
    assert "<a " not in html and "&lt;a" in html


def test_create_blog_post_drops_a_foreign_image_and_keeps_the_photo(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("POST", "/wp/v2/posts"): {"id": 9, "status": "publish"}}))
    body = f"{LONG_BODY}\n\n[![Boli]({PHOTO})]({BOLI['permalink']})\n\n![x](https://evil.example/p.gif)"
    assert call(action="create_blog_post", title="Cómo elegir", content=body)["success"] is True
    sent = fake.json_sent("POST", "/wp/v2/posts")["content"]
    assert PHOTO in sent and "evil.example" not in sent


# ── 2-3. Catalogue reads ────────────────────────────────────────────────────

def test_product_facets_lists_categories_with_products(env, monkeypatch):
    wire(monkeypatch, FakeWP({("GET", "/wc/store/v1/products/categories"): CATEGORIES}))
    result = call(action="product_facets")
    assert result["categories"] == [{"id": 3, "name": "Bolígrafos", "slug": "boligrafos", "count": 12,
                                     "url": f"{SITE}/categoria/boligrafos/", "parent": None}]


def test_list_products_resolves_the_slug_and_returns_only_stock(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({
        ("GET", "/wc/store/v1/products/categories"): CATEGORIES,
        ("GET", "/wc/store/v1/products"): [BOLI, AGOTADO],
    }))
    result = call(action="list_products", value="boligrafos")
    query = fake.sent("GET", "/wc/store/v1/products")[0]["query"]
    assert query["category"] == "3" and query["stock_status"] == "instock"
    assert result["products"] == [{
        "id": 11, "name": "Bolígrafo & recambio", "slug": "boli-azul", "url": f"{SITE}/producto/boli-azul/",
        "sku": "B-1", "price": 19.95, "currency": "EUR", "in_stock": True, "stock_text": "Hay existencias",
        "categories": ["Bolígrafos"], "brands": ["Pilot"], "image_url": PHOTO, "image_alt": "Bolígrafo azul"}]


def test_list_products_refuses_an_unknown_category(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wc/store/v1/products/categories"): CATEGORIES}))
    assert "product_facets" in call(action="list_products", value="inventada")["error"]
    assert fake.sent("GET", "/wc/store/v1/products") == []


def test_get_product_returns_the_sheet_as_text(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wc/store/v1/products/11"): BOLI}))
    result = call(action="get_product", post_id="11")
    assert fake.sent("GET", "/wc/store/v1/products/11")
    assert result["description"] == "Punta 0,7 mm.\nRecargable"
    assert result["short_description"] == "Tinta gel."
    assert result["attributes"] == [{"name": "Color", "values": ["Azul", "Negro"]}]
    assert [i["url"] for i in result["images"]] == [PHOTO, f"{SITE}/wp-content/uploads/b2.jpg"]
    assert result["url"] == BOLI["permalink"]


def test_get_product_by_slug_never_answers_with_another_product(env, monkeypatch):
    """A Store API that ignored ?slug= would list the shop's first products instead."""
    wire(monkeypatch, FakeWP({("GET", "/wc/store/v1/products"): [AGOTADO]}))
    assert "list_products" in call(action="get_product", post_id="boli-azul")["error"]
    wire(monkeypatch, FakeWP({("GET", "/wc/store/v1/products"): [AGOTADO, BOLI]}))
    assert call(action="get_product", post_id="boli-azul")["id"] == 11


@pytest.mark.parametrize("action, kwargs", [
    ("product_facets", {}), ("list_products", {"value": "boligrafos"})])
def test_a_site_without_a_shop_has_no_products(env, monkeypatch, action, kwargs):
    no_shop = {**INDEX, "namespaces": ["wp/v2"]}
    fake = wire(monkeypatch, FakeWP({("GET", "/"): no_shop}))
    result = call(action=action, **kwargs)
    assert result["success"] is True and "no WooCommerce shop" in result["note"]
    assert not [c for c in fake.calls if c["route"].startswith("/wc/")]


def test_get_product_without_a_shop_is_refused(env, monkeypatch):
    wire(monkeypatch, FakeWP({("GET", "/"): {**INDEX, "namespaces": ["wp/v2"]}}))
    assert "no WooCommerce shop" in call(action="get_product", post_id="11")["error"]


@pytest.mark.parametrize("action", ["list_products", "get_product"])
def test_a_read_without_its_argument_is_refused(env, monkeypatch, action):
    wire(monkeypatch, FakeWP())
    assert "requires" in call(action=action)["error"]


# ── 4. Guides already written ───────────────────────────────────────────────

def test_list_guides_reports_the_cta_product_of_agent_posts_only(env, monkeypatch):
    agent_body = (f'{wp.AGENT_MARKER}\n<p><a href="{BOLI["permalink"]}">Boli</a> y '
                  '<a href="https://ine.es/x">INE</a></p>\n<div class="wp-block-buttons"><div class="wp-block-button">'
                  f'<a class="wp-block-button__link wp-element-button" href="{BOLI["permalink"]}?a=1&amp;b=2">'
                  'Ver</a></div></div>')
    wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts"): [
        {"id": 1, "status": "publish", "link": f"{SITE}/guia/", "title": {"raw": "Cómo elegir"},
         "content": {"raw": agent_body}},
        {"id": 2, "status": "draft", "link": f"{SITE}/?p=2", "title": {"raw": "Del dueño"},
         "content": {"raw": f'<a class="wp-block-button__link wp-element-button" href="{SITE}/x/">x</a>'}},
    ]}))
    result = call(action="list_guides")
    assert result["guides"] == [{
        "id": 1, "title": "Cómo elegir", "url": f"{SITE}/guia/", "status": "published",
        "cta_url": f"{BOLI['permalink']}?a=1&b=2",
        "site_links": [BOLI["permalink"], f"{BOLI['permalink']}?a=1&b=2"]}]


# ── 5. Manifest ─────────────────────────────────────────────────────────────

def _manifest(monkeypatch, products):
    wire(monkeypatch, FakeWP({("GET", "/wp/v2/settings"): {}, ("GET", "/wp/v2/pages"): [],
                              ("GET", "/wc/store/v1/products"): products}))
    return call(action="site_manifest")


def test_a_shop_with_products_has_a_catalogue(env, monkeypatch):
    result = _manifest(monkeypatch, [BOLI])
    caps = result["capabilities"]
    assert caps["catalogue"] is True and caps["products"] == "r" and caps["buy_buttons"] == "link"


def test_an_empty_shop_has_no_catalogue(env, monkeypatch):
    result = _manifest(monkeypatch, [])
    caps = result["capabilities"]
    assert caps["catalogue"] is False and caps["products"] == "none" and caps["buy_buttons"] == "none"
    assert result["plugins"]["woocommerce"] is True


def test_has_catalogue_reads_a_store_error_as_none():
    site = wp.WordPressSite(SITE, "agentes", "pw", FakeWP({
        ("GET", "/wc/store/v1/products"): (500, {"code": "boom", "message": "no"})}))
    assert wp.has_catalogue(site) is False
    no_shop = wp.WordPressSite(SITE, "agentes", "pw", FakeWP({("GET", "/"): {**INDEX, "namespaces": ["wp/v2"]}}))
    assert wp.has_catalogue(no_shop) is False
