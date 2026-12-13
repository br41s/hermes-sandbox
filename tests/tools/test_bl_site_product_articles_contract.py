"""The Product Guide's WordPress lane (scripts/provision_bl_client.py WORDPRESS_AGENT_SOURCES).

The writing rules are the product, not the platform: the bl-site prompt and the WordPress
one must not drift apart. A cron agent reads only its frozen prompt, so these pin the
wording both lanes share, and what the WordPress lane may not say: it has no terminal, its
site has no bl-site API, and every body goes through render_markdown, which shows raw HTML
as text.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BL_SITE_PROMPT = ROOT / "product-articles" / "bl-site-package-product-articles.prompt"
WORDPRESS_PROMPT = ROOT / "product-articles" / "wordpress-product-articles.prompt"

SHARED_SECTIONS = (
    ("[IMPORTANT:", "Eres el Product Guide"),
    ("Una guía responde a la búsqueda", "## PUBLICACIÓN"),
    ("2. **La búsqueda web**", "**Precios y stock"),
    ("Reescribe siempre con tus propias palabras", "## FORMATO DEL CUERPO"),
    ("Estructura, en este orden.", "2. **«Si tienes prisa»**"),
    ("3. **Criterios**", "8. **Accesorios y consumibles**"),
    ("9. **Errores frecuentes**", "11. **FAQ**"),
    ("12. **Cierre**", "## ENLAZADO INTERNO"),
    ("Un enlace interno existe para llevar", "o quita el enlace."),
    ("## CONTENIDO (HUMANIZAR OBLIGATORIO)", "## FLUJO DE TRABAJO"),
)


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def test_the_wordpress_lane_shares_the_writing_rules_word_for_word():
    bl_site = BL_SITE_PROMPT.read_text(encoding="utf-8")
    wordpress = WORDPRESS_PROMPT.read_text(encoding="utf-8")
    for start, end in SHARED_SECTIONS:
        assert _section(wordpress, start, end) == _section(bl_site, start, end), start


def test_the_wordpress_lane_reads_the_shop_through_the_tool_only():
    """No terminal: a bl-site route it was told to curl would be a step it cannot take, and a
    /productos/ path built by hand is a 404 on WordPress."""
    text = WORDPRESS_PROMPT.read_text(encoding="utf-8")
    assert "/api/" not in text and "/productos" not in text
    assert "price_cents" not in text and "GET " not in text
    for action in ("site_context", "product_facets", "list_products", "get_product", "search_products",
                   "list_guides", "list_posts", "create_blog_post", "upload_image"):
        assert f'"{action}"' in text or f"`{action}`" in text, action


def test_the_wordpress_lane_writes_markdown_never_html():
    """render_markdown escapes raw HTML, so the bl-site photo and button markup would appear as
    text; the WordPress block is Markdown, and the button never carries a price."""
    text = WORDPRESS_PROMPT.read_text(encoding="utf-8")
    assert "guide-buy" not in text
    assert not re.search(r"<(a|img|p|div)\b", text)
    assert "[![Nombre del producto](IMAGE_URL)](URL)" in text
    assert "[Ver precio y comprar](URL)" in text
    assert "**Precios y stock: no los escribas.**" in text
    assert "No escribas HTML" in text


def test_the_wordpress_lane_knows_its_post_may_be_a_draft():
    text = WORDPRESS_PROMPT.read_text(encoding="utf-8")
    for status in ("`published`", "`draft`", "`pending`"):
        assert status in text
    assert "**Como mucho UNA guía por ejecución.**" in text
    assert "`cta_url` en `list_guides`" in text, "a product is the protagonist of one guide only"
