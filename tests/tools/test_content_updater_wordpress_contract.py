"""The Content Updater's WordPress lane (scripts/provision_bl_client.py WORDPRESS_AGENT_SOURCES).

The sourcing bar, the edit limits and the ledger are the product, not the platform: they are
held word for word to the bl-site prompt. What differs is the platform: the undo lives in
WordPress's Revisiones, and an owner's post gets a proposal in the report, never a write.
A cron agent reads only its frozen prompt, so these pin the wording that carries both."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BL_SITE = ROOT / "content-updater" / "bl-site-package-content-updater.prompt"
WORDPRESS = ROOT / "content-updater" / "wordpress-content-updater.prompt"

SHARED_SECTIONS = (
    ("## ERES EL PRIMER AGENTE QUE CAMBIA TEXTO QUE YA ESTÁ VIVO", "PUBLICAS DIRECTAMENTE."),
    ("LA REGLA POR ENCIMA DE TODAS LAS DEMÁS — las fuentes", "UN ÚNICO CAMINO DE ESCRITURA"),
    ("Lo que SÍ cambia según lo que estés tocando", "ANTES DE EMPEZAR"),
    ("PASO 3 — Lista de hallazgos:", "PASO 5 — Decidir si sigues:"),
    ("PASO 6 — Editar, mínimamente:", "   e. Envía el cambio"),
    ("PASO 7 — Ledger:", "PASO 8 —"),
    ("1. Nunca inventes un dato", "3. Nunca toques"),
    ("7. Nunca reescribas un artículo para mejorarlo", "11. Nunca edites"),
    ("GESTIÓN DE FALLOS", None),
)


def _section(text, start, end):
    begin = text.index(start)
    return text[begin:text.index(end, begin)] if end else text[begin:]


def test_the_wordpress_lane_shares_the_rules_word_for_word():
    bl_site = BL_SITE.read_text(encoding="utf-8")
    wordpress = WORDPRESS.read_text(encoding="utf-8")
    for start, end in SHARED_SECTIONS:
        assert _section(wordpress, start, end) == _section(bl_site, start, end), start


def test_the_wordpress_lane_reads_and_writes_through_the_tool_only():
    """No terminal in its toolset: a bl-site route or panel it was told to use would be a
    step it cannot take, and the undo it promised the client one that does not exist."""
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "/api/" not in text and "Historial" not in text and "bl-site" not in text
    for action in ("list_posts", "get_post", "update_blog_post"):
        assert f"`{action}`" in text, action
    assert '**`author: "content-updater"`**' in text
    assert "**`base_hash` con el hash del PASO 2**" in text


def test_it_checks_the_revision_and_writes_the_markdown_it_was_given():
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "comprueba la herramienta en el momento de escribir, no tú" in text
    assert "`content` es el `content_markdown` del" in text
    assert "NUNCA HTML" in text
    assert "<revision_url>" in text and "entra en Revisiones" in text


def test_an_owner_post_gets_a_proposal_never_a_write():
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "`written_by_agent: false`" in text
    assert "NO lo tocas, ni el cuerpo, ni el título, ni el resumen" in text
    assert "empieza diciendo que NO has cambiado nada en su web" in text
    assert "12. Nunca escribas en un artículo que escribió el cliente" in text
