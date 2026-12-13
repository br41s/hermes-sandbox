"""Contracts the rented (bl-site-package) Gap Hunter prompt makes after the
2026-11-01 SEO decisions. How often it publishes is the job's schedule, chosen
per client (scripts/provision_bl_client.py --runs-per-week); what it may publish
about is the topic gate. A cron agent reads only its frozen prompt, so these pin
the wording that carries both rules."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROMPT = ROOT / "gap-hunter" / "bl-site-package-gap-hunter.prompt"


def test_one_post_per_run_and_the_schedule_sets_the_frequency():
    """Every agent CAN run daily (what we sell); the client picks the cadence.
    The prompt must not hard-code a daily or weekly cap of its own."""
    text = PROMPT.read_text(encoding="utf-8")

    assert "crear 1 artículo máximo POR EJECUCIÓN" in text
    assert "lo decide el cliente con el calendario de este job" in text
    assert "1 artículo máximo al día" not in text
    assert "A LA SEMANA" not in text


def test_the_topic_gate_names_a_category_or_service_of_the_client():
    """A rejection must name what the client sells, not just the sector: a
    sector filter is what let biglobster.top drift into HR, tax and AI news."""
    text = PROMPT.read_text(encoding="utf-8")

    assert "PUERTA DE TEMA — ¿ES DE LO QUE VENDE ESTE CLIENTE?" in text
    assert "/api/products/facets" in text
    assert "(`rechazado:tema`)" in text
    assert "Si pasa la PUERTA DE TEMA, hay un gap válido" in text
    assert "- Tema: [categoría o servicio del cliente que pasó la PUERTA DE TEMA]" in text


# ── The WordPress lane (scripts/provision_bl_client.py WORDPRESS_AGENT_SOURCES) ──

WORDPRESS_PROMPT = ROOT / "gap-hunter" / "wordpress-gap-hunter.prompt"

# The writing rules are the product, not the platform: the two lanes must not drift.
SHARED_SECTIONS = (
    ("### Contenido (HUMANIZAR OBLIGATORIO)", "### Un dato propio del cliente"),
    ("POR QUÉ HAY PUERTA DE TEMA", "## PUBLICACIÓN"),
    ("- noticias del sector, de la economía", "### FASE 3"),
    ("**`create_blog_post` rechaza un cuerpo de menos de 1200 palabras**", "Estructura obligatoria:"),
)


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


def test_the_wordpress_lane_shares_the_writing_rules_word_for_word():
    bl_site = PROMPT.read_text(encoding="utf-8")
    wordpress = WORDPRESS_PROMPT.read_text(encoding="utf-8")
    for start, end in SHARED_SECTIONS:
        assert _section(wordpress, start, end) == _section(bl_site, start, end), start


def test_the_wordpress_lane_reads_the_site_through_the_tool_only():
    """It has no terminal (WORDPRESS_AGENT_SOURCES): a bl-site API route it was told to
    curl would be a step it cannot take, and a URL it built by hand a 404."""
    text = WORDPRESS_PROMPT.read_text(encoding="utf-8")
    assert "/api/" not in text
    for action in ("site_context", "search_products", "list_posts", "get_post", "create_blog_post", "upload_image"):
        assert f'"{action}"' in text or f"`{action}`" in text, action
    assert "crear 1 artículo máximo POR EJECUCIÓN" in text
    assert "(`rechazado:tema`)" in text
    for status in ("`published`", "`draft`", "`pending`"):
        assert status in text
