"""The Content Updater on a WordPress profile (scripts/provision_bl_client.py WORDPRESS_AGENT_SOURCES).

What these pin, in order of blast radius:

1. It never writes an owner's post (not even the title), an unpublished one, or one whose
   current text WordPress has not saved as a revision: the owner must be able to undo.
2. It sends Markdown, which the renderer (the XSS boundary) turns into HTML; HTML in
   ``content`` is refused rather than published as visible tags, and an edit that rewrites
   more than the ceiling is refused as a rewrite.
3. get_post gives it the exact Markdown of an agent post, or None when there is none.
4. A write reports the revision it left, with the screen where the owner restores it.
5. Other authors keep update_blog_post as it was, except that the closing button now
   survives a body rewrite for everyone.
"""

import json

import pytest

from tests.tools.test_site_adapters_wordpress_fork import SITE, FakeWP, call, wire
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_markdown as wmd
from tools.site_adapters import wordpress_publish as wpp

ARTICLE = (
    "## Qué cambia en 2026\n\n"
    "El plazo para presentar el modelo 303 termina el **20 de abril**. Según la "
    "[Agencia Tributaria](https://sede.agenciatributaria.gob.es/), el tipo general es del 21 %.\n\n"
    "- Primer punto con *énfasis*\n- Segundo punto, con `código` y snake_case\n    - Anidado\n\n"
    "1. Paso uno\n2. Paso dos\n\n"
    "> Una cita del sector.\n\n"
    "| Concepto | Importe |\n|:--|--:|\n| Cuota | 60 € |\n\n"
    "### Preguntas frecuentes\n\n### ¿Hasta cuándo?\n\nHasta el 20 de abril, salvo domiciliación.\n"
)
CTA = wpp._cta_html(f"{SITE}/contacto/", "Habla con nosotros")


@pytest.fixture
def env(monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    return values


def _agent_raw(markdown=ARTICLE, cta=CTA):
    return wp.AGENT_MARKER + "\n" + wp.render_markdown(markdown) + cta


def _post(raw, status="publish", revisions=1):
    return {"id": 7, "slug": "guia", "status": status, "link": f"{SITE}/guia/",
            "title": {"raw": "Guía 2026"}, "content": {"raw": raw},
            "_links": {"version-history": [{"href": "x", "count": revisions}]}}


class Blog:
    """One post with its revision history, as WordPress keeps it: a revision per update."""

    def __init__(self, raw, status="publish", saved=True):
        self.raw = raw
        self.status = status
        self.revisions = [{"id": 100, "content": {"raw": raw}}] if saved else []

    def routes(self):
        return {
            ("GET", "/wp/v2/posts/7"): lambda r: _post(self.raw, self.status, len(self.revisions)),
            ("POST", "/wp/v2/posts/7"): self._update,
            ("GET", "/wp/v2/posts/7/revisions"): lambda r: list(reversed(self.revisions)),
        }

    def _update(self, request):
        sent = json.loads(request["body"])
        self.raw = sent.get("content", self.raw)
        self.revisions.append({"id": 100 + len(self.revisions), "content": {"raw": self.raw}})
        return _post(self.raw, self.status, len(self.revisions))


def _edit(markdown):
    """ARTICLE with one sourced correction, the size of a real Content Updater run."""
    return markdown.replace("termina el **20 de abril**", "termina el **30 de abril**")


def _update(raw=None, **kwargs):
    raw = raw or _agent_raw()
    args = dict(action="update_blog_post", post_id="7", content=_edit(ARTICLE),
                base_hash=wp.content_hash(raw), author="content-updater")
    args.update(kwargs)
    return call(**args)


# ── 1. What it never writes ─────────────────────────────────────────────────

def test_an_owner_post_is_not_written_even_its_title(env, monkeypatch):
    blog = Blog("<!-- wp:paragraph --><p>Texto del dueño</p><!-- /wp:paragraph -->")
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    result = call(action="update_blog_post", post_id="7", title="Guía 2027", author="content-updater")
    assert "written by the site's owner" in result["error"] and "report" in result["error"].lower()
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_an_unpublished_agent_post_is_not_written(env, monkeypatch):
    blog = Blog(_agent_raw(), status="draft")
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    assert "not published" in _update(blog.raw)["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_draft_mode_means_the_owner_reviews_so_nothing_is_written(env, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    assert "review agent writing" in _update(blog.raw)["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def _writes(fake):
    """The POSTs that carried a change, as opposed to the empty one that seeds a revision."""
    return [c for c in fake.sent("POST", "/wp/v2/posts/7") if json.loads(c["body"])]


@pytest.mark.parametrize("revisions_route", [
    lambda r: [],                                                    # revisions off: the seed saves none
    lambda r: [{"id": 90, "content": {"raw": "<p>una versión vieja</p>"}}],  # still not the current text
    lambda r: (404, {"code": "rest_no_route", "message": "No route"}),
])
def test_no_revision_of_the_current_text_means_no_write(env, monkeypatch, revisions_route):
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP({**blog.routes(), ("GET", "/wp/v2/posts/7/revisions"): revisions_route}))
    assert "could not undo" in _update(blog.raw)["error"]
    assert _writes(fake) == [] and blog.raw == _agent_raw()


def test_a_never_edited_post_gets_its_first_revision_before_the_edit(env, monkeypatch):
    """WordPress saves no revision when a post is created: the first edit seeds one."""
    blog = Blog(_agent_raw(), saved=False)
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    result = _update(blog.raw)
    seed, edit = (json.loads(c["body"]) for c in fake.sent("POST", "/wp/v2/posts/7"))
    assert seed == {} and "content" in edit
    assert blog.revisions[0]["content"]["raw"] == _agent_raw(), "the text the owner can go back to"
    assert result["revision_saved"] is True and result["previous_revision_id"] == 100


def test_a_post_edited_while_its_revision_is_seeded_is_not_overwritten(env, monkeypatch):
    blog = Blog(_agent_raw(), saved=False)
    routes = blog.routes()
    reads = []

    def read(request):
        reads.append(request)
        raw = blog.raw if len(reads) == 1 else _agent_raw("El cliente lo ha cambiado.")
        return _post(raw, "publish", len(blog.revisions))

    routes[("GET", "/wp/v2/posts/7")] = read
    fake = wire(monkeypatch, FakeWP(routes))
    assert "changed while its revision was being saved" in _update(blog.raw)["error"]
    assert _writes(fake) == []


def test_a_stale_base_hash_is_refused_before_anything_else(env, monkeypatch):
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    assert "changed after you read it" in _update(blog.raw, base_hash="viejo")["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


# ── 2. Markdown in, and only an update's worth of it ───────────────────────

@pytest.mark.parametrize("content", [
    "<p>El plazo termina el 30 de abril.</p>",
    "Texto\n\n<!-- wp:paragraph -->\nmás",
])
def test_html_in_content_is_refused_not_published_as_text(env, monkeypatch, content):
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    assert "must be Markdown" in _update(blog.raw, content=content)["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_a_rewrite_past_the_ceiling_is_refused(env, monkeypatch):
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    result = _update(blog.raw, content="## Otro artículo\n\nTodo distinto, de principio a fin, sin nada en común.")
    assert "rewrite, not an update" in result["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_a_body_edited_in_the_block_editor_is_not_rewritten(env, monkeypatch):
    raw = wp.AGENT_MARKER + "\n<!-- wp:paragraph --><p>El plazo termina el 20 de abril.</p><!-- /wp:paragraph -->"
    blog = Blog(raw)
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    result = _update(raw, content="El plazo termina el 30 de abril.")
    assert "not plain agent Markdown" in result["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_the_touched_ratio_counts_words_changed():
    old = wp.render_markdown("uno dos tres cuatro cinco seis siete ocho nueve diez")
    assert wmd.touched_ratio(old, old) == 0
    assert wmd.touched_ratio(old, wp.render_markdown("uno dos tres cuatro cinco seis siete ocho nueve DIEZ")) == 0.1
    assert wmd.touched_ratio(old, wp.render_markdown("uno dos tres")) == 0.7


# ── 3. The exact Markdown of an agent post ─────────────────────────────────

def test_get_post_gives_the_markdown_and_the_revision_state(env, monkeypatch):
    blog = Blog(_agent_raw())
    wire(monkeypatch, FakeWP(blog.routes()))
    result = call(action="get_post", post_id="7")
    assert wp.render_markdown(result["content_markdown"]) == wp.render_markdown(ARTICLE)
    assert "wp-block-buttons" not in result["content_markdown"], "the button is kept by the tool, not edited"
    assert result["revisions"] == {"current_saved": True, "count": 1, "latest_id": 100}
    assert result["content_hash"] == wp.content_hash(blog.raw)


def test_get_post_on_an_owner_post_gives_no_markdown(env, monkeypatch):
    blog = Blog("<!-- wp:paragraph --><p>Del dueño</p><!-- /wp:paragraph -->")
    wire(monkeypatch, FakeWP(blog.routes()))
    result = call(action="get_post", post_id="7")
    assert result["content_markdown"] is None and result["written_by_agent"] is False


@pytest.mark.parametrize("markdown", [
    ARTICLE,
    "Párrafo con \\*asteriscos\\*, \\[corchetes\\] y snake\\_case.\n\nLínea  \nrota & <b>.",
    "```\ncódigo <x> y ``` dentro\n```",
    "Texto\n\\# que no es un título\n\\- ni una lista",
])
def test_the_markdown_renders_back_to_the_same_html(markdown):
    html = wp.render_markdown(markdown)
    source = wmd.markdown_source(html)
    assert source is not None
    assert wp.render_markdown(source) == html


@pytest.mark.parametrize("html", [
    "<!-- wp:paragraph --><p>x</p><!-- /wp:paragraph -->",
    wp.render_markdown("Texto[^1].\n\n[^1]: nota"),
    '<figure class="article-infographic"><svg viewBox="0 0 800 400"></svg></figure>',
    '<p style="color:red">x</p>',
    "<p>abierto",
])
def test_html_the_renderer_never_makes_has_no_markdown(html):
    assert wmd.markdown_source(html) is None


# ── 4. The revision a write leaves ──────────────────────────────────────────

def test_a_sourced_correction_is_published_with_its_revision(env, monkeypatch):
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    result = _update(blog.raw, title="Guía 2027")
    sent = fake.json_sent("POST", "/wp/v2/posts/7")
    assert "status" not in sent and "slug" not in sent
    assert sent["content"] == _agent_raw(_edit(ARTICLE)), "marker, the edited body, the same button"
    assert result["revision_saved"] is True and result["previous_revision_id"] == 100
    assert result["revision_url"] == f"{SITE}/wp-admin/revision.php?revision=101"
    assert "Revisiones" in result["note"]


def test_a_write_wordpress_kept_no_revision_of_says_so(env, monkeypatch):
    blog = Blog(_agent_raw())
    routes = blog.routes()
    routes[("GET", "/wp/v2/posts/7/revisions")] = lambda r: [{"id": 100, "content": {"raw": _agent_raw()}}]
    wire(monkeypatch, FakeWP(routes))
    result = _update(blog.raw)
    assert result["revision_saved"] is False and result["revision_url"] is None
    assert "no new revision" in result["note"]


# ── 5. Other authors ────────────────────────────────────────────────────────

def test_other_authors_skip_the_content_updater_checks(env, monkeypatch):
    """Unchanged for them: an agent post with no saved revision is edited, with no revision lookup.

    An owner's post is refused to every author, title included (update_blog_post's own check).
    """
    blog = Blog(_agent_raw(), saved=False)
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    result = call(action="update_blog_post", post_id="7", title="Nuevo título")
    assert result["fields_changed"] == ["title"] and "revision_url" not in result
    assert fake.sent("GET", "/wp/v2/posts/7/revisions") == []

    owner = Blog("<p>Del dueño</p>", saved=False)
    fake = wire(monkeypatch, FakeWP(owner.routes()))
    refused = call(action="update_blog_post", post_id="7", title="Nuevo título")
    assert "written by the site's owner" in refused["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_the_closing_button_survives_any_agent_body_rewrite(env, monkeypatch):
    blog = Blog(_agent_raw())
    fake = wire(monkeypatch, FakeWP(blog.routes()))
    call(action="update_blog_post", post_id="7", content="Cuerpo nuevo.")
    assert fake.json_sent("POST", "/wp/v2/posts/7")["content"] == wp.AGENT_MARKER + "\n<p>Cuerpo nuevo.</p>" + CTA


def test_split_cta_without_a_button_keeps_the_whole_body():
    assert wpp.split_cta("<p>x</p>") == ("<p>x</p>", "")
