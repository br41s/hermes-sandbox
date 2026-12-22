"""The customer's e-mails about their articles (tools/content_mail.py), sent by bl_site_publish.

What these pin: a saved draft is announced once, after its translations, on both platforms; a
live publish is not; a Content Updater edit of a live article says what changed and how to undo
it, and no other author's edit writes to the customer; the recipient is the profile's report
address with the site's notify only when nothing could leave Hermes; and a mail that fails never
fails the write.
"""

import json

import pytest

from tests.tools import test_site_adapters_wordpress_content_updater_fork as wp_updater
from tests.tools import test_site_adapters_wordpress_fork as wp_fork
from tools import bl_site_publish_tool as publish
from tools import content_mail, maintenance_mail

SITE = "https://cliente.example"
LONG_BODY = " ".join(["palabra"] * publish.MIN_BLOG_POST_WORDS)


@pytest.fixture
def env(monkeypatch):
    values = {"MAINT_REPORT_EMAIL": "dani@cliente.example", "CUSTOMER_NAME": "Smart"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    monkeypatch.setattr(publish, "_get_site_credentials", lambda: (SITE, "panel-pw"))
    monkeypatch.setattr(publish, "_get_jwt", lambda _u, _p: "jwt-token")
    return values


@pytest.fixture
def mails(monkeypatch):
    """Every message handed to the SMTP sender; ``mails.error`` makes it fail."""
    class Box(list):
        error = None

    box = Box()

    def send(to, subject, body, **_kw):
        box.append((to, subject, body))
        return {"sent": box.error is None, "channel": "smtp", "to": "d***@x", "error": box.error, "detail": None}

    monkeypatch.setattr(maintenance_mail, "send", send)
    return box


def wire(monkeypatch, routes):
    calls = []

    def _http_json(method, url, body=None, token=None, timeout=None, **_kw):
        path = url.removeprefix(SITE)
        calls.append((method, path, body))
        answer = routes.get((method, path), {})
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(publish, "_http_json", _http_json)
    return calls


NEW_POST = {("POST", "/api/blog/posts"): {"id": 7, "slug": "una-entrada"}}


def create(title="Una entrada"):
    return json.loads(publish.bl_site_publish(action="create_blog_post", title=title, content=LONG_BODY))


# ── a draft is ready ────────────────────────────────────────────────────────

def test_a_draft_is_announced_to_the_report_address(env, mails, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    wire(monkeypatch, NEW_POST)
    result = create()
    ((to, subject, body),) = mails
    assert to == "dani@cliente.example"
    assert subject == "Borrador listo para revisar: «Una entrada»"
    assert f"{SITE}/panel" in body and "Smart" in body and "También está en" not in body
    assert result["customer_email"] == {"sent": True, "channel": "smtp", "error": None}


def test_it_names_the_translations_saved_beside_it(env, mails, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    wire(monkeypatch, {
        **NEW_POST,
        ("GET", "/api/site/config"): {"default_language": "de", "site_languages": "de,es,en"},
        ("POST", "/api/blog/posts/7/translate"): {"created": [{"lang": "es", "id": 8}, {"lang": "en", "id": 9}]},
    })
    create()
    assert "También está en español y inglés" not in mails[0][2]
    assert "También está en español e inglés" in mails[0][2]


def test_it_is_written_in_the_customers_language(env, mails, monkeypatch):
    env.update(SITE_PUBLISH_MODE="draft", CUSTOMER_LANG="en")
    wire(monkeypatch, NEW_POST)
    create()
    assert mails[0][1] == "Draft ready to review: “Una entrada”"


def test_a_post_published_live_is_not_announced(env, mails, monkeypatch):
    wire(monkeypatch, NEW_POST)
    assert "customer_email" not in create()
    assert mails == []


def test_a_failed_write_announces_nothing(env, mails, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    wire(monkeypatch, {("POST", "/api/blog/posts"): RuntimeError("HTTP 500")})
    assert "error" in create()
    assert mails == []


@pytest.mark.parametrize("error, notified", [("no_recipient", True), ("smtp_not_configured", True),
                                             ("smtp_error", False)])
def test_the_sites_own_mail_is_used_only_when_nothing_left_hermes(env, mails, monkeypatch, error, notified):
    env["SITE_PUBLISH_MODE"] = "draft"
    mails.error = error
    calls = wire(monkeypatch, {**NEW_POST, ("POST", "/api/site/notify"): {"success": True}})
    result = create()
    assert (("POST", "/api/site/notify") in [c[:2] for c in calls]) is notified
    assert result["success"] is True and result["customer_email"]["sent"] is notified


def test_a_mail_nobody_can_send_never_fails_the_post(env, mails, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    mails.error = "no_recipient"
    wire(monkeypatch, {**NEW_POST, ("POST", "/api/site/notify"): RuntimeError("HTTP 503 smtp_not_configured")})
    result = create()
    assert result["success"] is True and result["status"] == "draft"
    assert result["customer_email"]["sent"] is False and "503" in result["customer_email"]["error"]


# ── a live article was changed ──────────────────────────────────────────────

BEFORE = "## Cuota\n\nLa cuota es de 60 €. [La norma](https://boe.es/a) no cambia.\n\n- Punto viejo"
AFTER = "## Cuota\n\nLa cuota es de 80 €. [La norma](https://boe.es/b) no cambia."


def edit(monkeypatch, author="content-updater", status="published", before=None):
    live = before or {"title": "Guía", "content": BEFORE, "status": status, "url": "/de/blog/guia"}
    calls = wire(monkeypatch, {
        ("GET", "/api/blog/posts/7"): live,
        ("PUT", "/api/blog/posts/7"): {"success": True, "id": 7, "slug": "guia", "title": "Guía",
                                       "status": status, "content": AFTER},
    })
    result = json.loads(publish.bl_site_publish(action="update_blog_post", post_id="7", content=AFTER, author=author))
    return result, calls


def test_a_content_updater_edit_says_what_changed_and_how_to_undo_it(env, mails, monkeypatch):
    result, _calls = edit(monkeypatch)
    ((_to, subject, body),) = mails
    assert subject == "Hemos actualizado un artículo de tu web: «Guía»"
    assert "Antes: La cuota es de 60 €.\nAhora: La cuota es de 80 €." in body
    assert "Quitado: Punto viejo" in body
    assert "La norma" not in body  # same sentence for a reader: only the link's target moved
    assert f"{SITE}/de/blog/guia" in body and "Historial" in body
    assert result["customer_email"]["sent"] is True


def test_the_mail_still_goes_when_the_old_text_cannot_be_read(env, mails, monkeypatch):
    edit(monkeypatch, before=RuntimeError("HTTP 500"))
    assert len(mails) == 1 and "QUÉ HA CAMBIADO" not in mails[0][2] and "Historial" in mails[0][2]


@pytest.mark.parametrize("author", ["onsite-seo", "infographic-engineer", "translation-reviewer", None])
def test_other_authors_write_to_nobody_and_send_no_extra_request(env, mails, monkeypatch, author):
    result, calls = edit(monkeypatch, author=author)
    assert mails == [] and "customer_email" not in result
    assert [c[:2] for c in calls] == [("PUT", "/api/blog/posts/7")]


def test_an_edit_of_a_draft_is_not_announced(env, mails, monkeypatch):
    edit(monkeypatch, status="draft")
    assert mails == []


def test_a_long_list_of_changes_is_cut(env):
    before = "\n\n".join(f"Dato {i} viejo." for i in range(20))
    changes = [(f"v{i}", f"n{i}") for i in range(content_mail.MAX_CHANGES + 3)]
    section = content_mail._changes_section(content_mail.TEXTS["es"], changes)
    assert section.count("Antes:") == content_mail.MAX_CHANGES and section.endswith("Y 3 cambios más.")
    assert content_mail.text_changes(before, before) == []


# ── WordPress ───────────────────────────────────────────────────────────────

@pytest.fixture
def wp_env(env):
    env.update(SITE_PLATFORM="wordpress", BL_SITE_URL=wp_fork.SITE, WP_USERNAME="agentes",
               WP_APP_PASSWORD="abcd efgh ijkl mnop")
    return env


def test_a_wordpress_draft_links_its_editor(wp_env, mails, monkeypatch):
    wp_env["SITE_PUBLISH_MODE"] = "draft"
    wp_fork.wire(monkeypatch, wp_fork.FakeWP({("POST", "/wp/v2/posts"): wp_fork._created}))
    result = wp_fork.call(action="create_blog_post", title="T", content=LONG_BODY)
    assert f"/wp-admin/post.php?post={result['id']}&action=edit" in mails[0][2]
    assert "Publicar" in mails[0][2] and "/panel" not in mails[0][2]


def test_a_post_wordpress_keeps_for_review_is_announced_too(wp_env, mails, monkeypatch):
    def posts(request):
        if json.loads(request["body"])["status"] == "publish":
            return 403, {"code": "rest_cannot_publish", "message": "No puedes publicar"}
        return wp_fork._created(request)

    wp_fork.wire(monkeypatch, wp_fork.FakeWP({("POST", "/wp/v2/posts"): posts}))
    assert wp_fork.call(action="create_blog_post", title="T", content=LONG_BODY)["status"] == "pending"
    assert len(mails) == 1


def test_a_wordpress_content_updater_edit_links_its_revision(wp_env, mails, monkeypatch):
    blog = wp_updater.Blog(wp_updater._agent_raw())
    wp_fork.wire(monkeypatch, wp_fork.FakeWP(blog.routes()))
    result = wp_fork.call(action="update_blog_post", post_id="7", author="content-updater",
                          content=wp_updater.ARTICLE.replace("20 de abril**", "22 de abril**"))
    ((_to, _subject, body),) = mails
    assert "Antes: El plazo para presentar el modelo 303 termina el 20 de abril." in body
    assert "Ahora: El plazo para presentar el modelo 303 termina el 22 de abril." in body
    assert result["revision_url"] in body and "Habla con nosotros" not in body


def test_every_language_a_site_can_have_is_named_in_the_mail():
    """A language missing here would reach the customer as its bare code."""
    for names in content_mail.LANGUAGES.values():
        assert set(names) >= set(publish._SUPPORTED_LANGS)
