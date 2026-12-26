"""The SEO/GEO On-Site agent's two lanes must not drift apart.

The bl-site lane (``onsite-seo/bl-site-package-seo-agent.prompt``) edits page texts and
reads the site's API over the shell. The WordPress lane
(``onsite-seo/wordpress-seo-agent.prompt``, ``WORDPRESS_AGENT_SOURCES["seo"]``) has no
shell and never writes a page. What the product promises on both, the SEO/GEO criteria,
the blog rotation, the 404 confirmation, the caps and the permanent rules, is pinned here
word for word.
"""

from pathlib import Path

import pytest

from scripts.provision_bl_client import WORDPRESS_AGENT_SOURCES

ROOT = Path(__file__).resolve().parents[2]
BL_SITE = ROOT / "onsite-seo" / "bl-site-package-seo-agent.prompt"
WORDPRESS = ROOT / "onsite-seo" / "wordpress-seo-agent.prompt"

SHARED_SECTIONS = (
    ("[IMPORTANT: You are running as a scheduled cron job.", "\n\nEres el agente"),
    ("## ANTES DE NADA — tu memoria", "**Pasa siempre"),
    ("**Lo que solo puede cambiar el cliente**", "\n\n"),
    ("   - **SEO**: ¿el título es específico", "\n\n### FASE 2"),
    ('1. `bl_site_publish(action: "list_posts")` para tener los artículos', "4. Para cada uno"),
    ('1. `bl_site_redirect(action: "scan")` — una sola vez', '2. `bl_site_redirect(action: "scan_legacy")`'),
)
SHARED_LINES = (
    '**Pasa siempre `author: "onsite-seo"` en cada escritura de `bl_site_publish`.**',
    "SIEMPRE responde en español (salvo que el cliente haya indicado otro idioma).",
    "Máximo **3 artículos modificados por ejecución**. Si un artículo tiene todos los",
    "enlaces bien, déjalo tal cual: no se toca nada para tener algo que reportar.",
    "- Nunca inventes datos sobre el negocio del cliente (dirección, teléfono, horario, servicios "
    "concretos) — solo mejora la redacción de lo que ya está, o generaliza sin inventar hechos.",
    '- Tono: profesional, directo, sin clichés de IA ("crucial", "revolucionario", "sin precedentes", '
    '"en el panorama actual").',
)


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


@pytest.mark.parametrize("start, end", SHARED_SECTIONS)
def test_the_wordpress_lane_shares_the_rules_word_for_word(start, end):
    bl_site, wordpress = BL_SITE.read_text(encoding="utf-8"), WORDPRESS.read_text(encoding="utf-8")
    assert _section(wordpress, start, end) == _section(bl_site, start, end)


@pytest.mark.parametrize("line", SHARED_LINES)
def test_the_shared_lines_are_in_both_lanes(line):
    for prompt in (BL_SITE, WORDPRESS):
        assert line in prompt.read_text(encoding="utf-8").splitlines(), prompt.name


def test_the_wordpress_lane_is_the_one_provisioned():
    source, display, _kind, toolsets = WORDPRESS_AGENT_SOURCES["seo"]
    assert source == "onsite-seo/wordpress-seo-agent.prompt"
    assert display == "SEO/GEO On-Site"
    assert "terminal" not in toolsets


def test_the_wordpress_lane_reads_and_writes_through_the_tools_only():
    """No shell: a bl-site API route it was told to curl would be a step it cannot take."""
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "/api/" not in text and "curl" not in text and "update_page_text" not in text
    for action in ("site_manifest", "seo_inventory", "get_page", "list_posts", "get_post", "site_context",
                   "search_products", "fix_link", "set_meta_description", "update_blog_post"):
        assert f'"{action}"' in text or f"`{action}`" in text, action
    for action in ("scan", "scan_legacy", "find_target", "propose"):
        assert f'bl_site_redirect(action: "{action}"' in text, action


def test_the_wordpress_lane_writes_only_what_an_agent_wrote():
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "`written_by_agent: true`" in text and "`written_by_agent: false`" in text
    assert "**Nunca le pases `content`**" in text
    assert "💡 Recomendaciones para el cliente" in text
    assert "Nunca llames a `publish`" in text
