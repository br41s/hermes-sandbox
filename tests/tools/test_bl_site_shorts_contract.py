"""The Social Shorts prompt's two lanes (scripts/provision_bl_client.py).

The bl-site lane marks a post done by appending ``<!-- shorts:auto -->`` to its body. The
WordPress lane must never write the site (the owner wrote those posts), so it keeps the
record in the profile's ledger (``list_processed`` / ``mark_processed``). Everything that
makes a short good is the product, not the platform: those sections are held word for word.
A cron agent reads only its frozen prompt, so these pin the wording.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BL_SITE = ROOT / "shorts" / "bl-site-package-shorts.prompt"
WORDPRESS = ROOT / "shorts" / "wordpress-shorts.prompt"

SHARED_SECTIONS = (
    ("## IDIOMAS — dos, y no se mezclan", "## "),
    ("## TÚ NO PUBLICAS EN REDES", "## "),
    ("2. **Nada de inventar.**", "## Herramientas"),
    ("## Qué hace que un short funcione", "## Flujo de trabajo"),
    ("### FASE 2: Escribir 3–5 guiones (en inglés)", "### FASE 5"),
    ("## Informe final (en español)", "\0"),
)


def _section(text, start, end):
    begin = text.index(start)
    stop = text.find(end, begin + len(start))
    return text[begin:] if stop < 0 else text[begin:stop]


def test_the_wordpress_lane_shares_the_craft_word_for_word():
    bl_site = BL_SITE.read_text(encoding="utf-8")
    wordpress = WORDPRESS.read_text(encoding="utf-8")
    for start, end in SHARED_SECTIONS:
        assert _section(wordpress, start, end) == _section(bl_site, start, end), start


def test_the_wordpress_lane_never_writes_the_site():
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "shorts:auto" not in text, "the sentinel would rewrite the owner's post"
    assert "base_hash" not in text and "content_hash" not in text
    assert "Nunca llames a\n`update_blog_post`, `create_blog_post` ni `upload_image`." in text
    for step in ('`action: "list_processed"` y `author: "shorts"`',
                 '`action: "mark_processed"`, el `post_id` del artículo y\n**`author: "shorts"`**'):
        assert step in text, step


def test_the_wordpress_lane_reads_through_the_tool_and_delivers_the_folder():
    """No terminal and no messaging channel on a WordPress rental (WORDPRESS_AGENT_SOURCES)."""
    text = WORDPRESS.read_text(encoding="utf-8")
    assert "/api/" not in text
    assert "MEDIA:" not in text
    assert "La carpeta con los MP4 y `captions.md` es el entregable" in text
    assert "Si NINGÚN\nvídeo llegó a montarse por fallo técnico, NO lo apuntes" in text


def test_the_bl_site_lane_still_marks_with_the_sentinel():
    text = BL_SITE.read_text(encoding="utf-8")
    assert "<!-- shorts:auto -->" in text
    assert "list_processed" not in text and "mark_processed" not in text
