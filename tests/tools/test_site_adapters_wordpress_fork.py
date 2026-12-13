"""Phase 1 of the platform-agnostic agents: bl_site_publish on a WordPress profile.

What these pin, in order of blast radius:

1. The credentials go to the site's own host only: https required, never across a redirect.
2. Agent Markdown reaches WordPress with raw HTML escaped and only web links, since an
   administrator's Application Password can publish unfiltered HTML.
3. A post the owner wrote in WordPress is never rewritten; pages are never written.
4. create_blog_post: the same new-post checks as bl-site, live or draft by publish mode,
   pending review when the user may not publish, cover and tags attached.
5. The manifest and site_context describe the site from what the user may do.
"""

import base64
import json
from urllib.parse import parse_qs, urlparse

import pytest

from tools import bl_site_publish_tool as publish
from tools.site_adapters import platform_refusal, public_net
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_publish as wpp

SITE = "https://tienda.example"
LONG_BODY = " ".join(["palabra"] * publish.MIN_BLOG_POST_WORDS)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
INDEX = {"name": "Tienda Ejemplo", "description": "Papelería", "home": SITE,
         "namespaces": ["oembed/1.0", "wp/v2", "wc/store/v1"]}
ADMIN = {"id": 1, "capabilities": {"edit_posts": True, "publish_posts": True, "upload_files": True}}


class FakeWP:
    """A WordPress answering from ``routes`` {(METHOD, route): answer}; records each request.

    An answer is a JSON-able value, ``(status, value)``, or a callable taking the request.
    """

    def __init__(self, routes=None, pretty=True):
        self.routes = {("GET", "/"): INDEX, ("GET", "/wp/v2/users/me"): ADMIN, **(routes or {})}
        self.pretty = pretty
        self.calls = []

    def __call__(self, method, url, headers, body):
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if parsed.path.startswith("/wp-json"):
            if not self.pretty:
                return 404, {}, b"<html>not found</html>"
            route = parsed.path.removeprefix("/wp-json") or "/"
        else:
            route = query.pop("rest_route", None)
        request = {"method": method, "route": route, "query": query, "headers": headers,
                   "body": body, "host": parsed.hostname}
        self.calls.append(request)
        answer = self.routes.get((method, route), (404, {"code": "rest_no_route", "message": "No route"}))
        if callable(answer):
            answer = answer(request)
        status, value = answer if isinstance(answer, tuple) else (200, answer)
        return status, {"X-WP-TotalPages": "1"}, json.dumps(value).encode()

    def sent(self, method, route):
        return [c for c in self.calls if c["method"] == method and c["route"] == route]

    def json_sent(self, method, route):
        return json.loads(self.sent(method, route)[-1]["body"])


@pytest.fixture
def env(monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    return values


def wire(monkeypatch, fake):
    """Route the tool's WordPress requests to ``fake``; never the network."""
    real = wp.site_from_profile
    monkeypatch.setattr(wpp, "site_from_profile", lambda: real(transport=fake))
    monkeypatch.setattr(publish, "_download_bytes", lambda url: PNG)
    monkeypatch.setattr(publish, "_get_jwt", lambda *_: pytest.fail("bl-site login on a WordPress profile"))
    return fake


def call(**kwargs):
    return json.loads(publish.bl_site_publish(**kwargs))


# ── 1. Credentials ──────────────────────────────────────────────────────────

def test_the_app_password_is_sent_as_basic_auth_without_spaces(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts"): []}))
    call(action="list_posts")
    expected = "Basic " + base64.b64encode(b"agentes:abcdefghijklmnop").decode()
    assert {c["headers"]["Authorization"] for c in fake.calls} == {expected}
    assert {c["host"] for c in fake.calls} == {"tienda.example"}


def test_a_plain_http_site_is_refused_before_any_request(env, monkeypatch):
    env["BL_SITE_URL"] = "http://tienda.example"
    fake = wire(monkeypatch, FakeWP())
    result = call(action="list_posts")
    assert "https://" in result["error"] and fake.calls == []


def test_missing_wordpress_keys_are_named(env, monkeypatch):
    del env["WP_APP_PASSWORD"]
    fake = wire(monkeypatch, FakeWP())
    result = call(action="list_posts")
    assert "WP_APP_PASSWORD" in result["error"] and fake.calls == []


def test_the_authorization_header_never_follows_a_redirect(monkeypatch):
    """The transport follows a GET redirect itself, and the password stays on the first hop."""
    sent = []

    def hop(method, url, headers, body, timeout, max_bytes):
        sent.append((url, dict(headers)))
        if len(sent) == 1:
            return 301, {"Location": SITE + "/wp-json/moved"}, b"", SITE + "/wp-json/moved"
        return 200, {}, b"{}", None

    monkeypatch.setattr(public_net, "_hop", hop)
    monkeypatch.setattr(public_net, "block_reason", lambda url, allow_local=False: None)
    status, _headers, _body = wp.urllib_transport(
        "GET", SITE + "/wp-json/", {"Authorization": "Basic x", "Accept": "a"}, None)
    assert status == 200 and [u for u, _h in sent] == [SITE + "/wp-json/", SITE + "/wp-json/moved"]
    assert sent[0][1]["Authorization"] == "Basic x" and "Authorization" not in sent[1][1]


def test_plain_permalinks_use_rest_route(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts"): []}, pretty=False))
    assert call(action="list_posts")["success"] is True
    assert fake.calls[-1]["route"] == "/wp/v2/posts"


def test_a_site_without_the_rest_api_is_reported(env, monkeypatch):
    wire(monkeypatch, FakeWP({("GET", "/"): {"name": "x", "namespaces": ["oembed/1.0"]}}))
    assert "no WordPress REST API" in call(action="list_posts")["error"]


# ── 2. Markdown ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("markdown, forbidden", [
    ("<script>alert(1)</script>", "<script"),
    ("Texto <img src=x onerror=alert(1)>", "<img"),
    ("[clic](javascript:alert(1))", "javascript:"),
    ("[clic](JaVaScRiPt:alert(1))", "avascript:"),
    ("![x](data:image/svg+xml;base64,AAAA)", "data:"),
    ('<div markdown="1"><iframe src="https://evil.example"></iframe></div>', "<iframe"),
])
def test_raw_html_and_unsafe_links_never_reach_the_post(markdown, forbidden):
    assert forbidden not in wp.render_markdown(markdown).lower().replace("&lt;", "")


def test_markdown_structure_survives():
    html = wp.render_markdown("## ¿Qué?\n\nUn [enlace](/contacto) y otro [fuera](https://ine.es).\n\n"
                              "| a | b |\n|---|---|\n| 1 | 2 |\n\n### Pregunta\n\nRespuesta.")
    assert "<h2>¿Qué?</h2>" in html and "<table>" in html and "<h3>Pregunta</h3>" in html
    assert 'href="/contacto"' in html and 'href="https://ine.es"' in html


# ── 3. What is never written ────────────────────────────────────────────────

@pytest.mark.parametrize("action", ["update_page_text", "propose_edit"])
def test_pages_and_proposals_are_refused_without_a_request(env, monkeypatch, action):
    fake = wire(monkeypatch, FakeWP())
    result = call(action=action, post_id="1", field="page_x", value="v", base_hash="h", content="c")
    assert "error" in result and fake.calls == []


def _post(raw, post_id=7):
    return {"id": post_id, "slug": "guia", "status": "publish", "link": f"{SITE}/guia/",
            "title": {"raw": "Guía"}, "content": {"raw": raw}}


def test_an_owner_written_post_body_is_never_rewritten(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts/7"): _post("<!-- wp:paragraph --><p>x</p>")}))
    result = call(action="update_blog_post", post_id="7", content="Nuevo cuerpo")
    assert "written by the site's owner" in result["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_an_agent_post_is_rewritten_in_place_and_keeps_its_status(env, monkeypatch):
    raw = wp.AGENT_MARKER + "\n<p>viejo</p>"
    fake = wire(monkeypatch, FakeWP({
        ("GET", "/wp/v2/posts/7"): _post(raw),
        ("POST", "/wp/v2/posts/7"): lambda r: _post(json.loads(r["body"])["content"]),
    }))
    result = call(action="update_blog_post", post_id="7", content="Nuevo **cuerpo**",
                  base_hash=wp.content_hash(raw))
    sent = fake.json_sent("POST", "/wp/v2/posts/7")
    assert "status" not in sent
    assert sent["content"].startswith(wp.AGENT_MARKER) and "<strong>cuerpo</strong>" in sent["content"]
    assert result["fields_changed"] == ["content"]
    assert result["content_hash"] == wp.content_hash(sent["content"])


def test_a_stale_base_hash_writes_nothing(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wp/v2/posts/7"): _post(wp.AGENT_MARKER + "<p>otro</p>")}))
    result = call(action="update_blog_post", post_id="7", title="Nuevo", base_hash="viejo")
    assert "changed after you read it" in result["error"]
    assert fake.sent("POST", "/wp/v2/posts/7") == []


def test_get_post_by_slug_returns_the_body_and_its_hash(env, monkeypatch):
    raw = wp.AGENT_MARKER + "<p>x</p>"
    wire(monkeypatch, FakeWP({
        ("GET", "/wp/v2/posts"): [{"id": 7}],
        ("GET", "/wp/v2/posts/7"): _post(raw),
    }))
    result = call(action="get_post", post_id="guia")
    assert result["content"] == raw and result["content_hash"] == wp.content_hash(raw)
    assert result["status"] == "published" and result["written_by_agent"] is True


# ── 4. New posts ────────────────────────────────────────────────────────────

def _created(request):
    body = json.loads(request["body"])
    return {"id": 42, "slug": "nuevo", "status": body["status"], "link": f"{SITE}/nuevo/"}


def test_the_new_post_checks_apply_on_wordpress(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP())
    result = call(action="create_blog_post", title="T", content="corto")
    assert "1200" in result["error"] or "1.200" in result["error"]
    assert fake.calls == []


def test_a_new_post_goes_live_with_marker_cta_cover_and_tags(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({
        ("GET", "/wp/v2/tags"): lambda r: [{"id": 5, "name": "papelería"}] if r["query"]["search"] == "papelería" else [],
        ("POST", "/wp/v2/tags"): {"id": 6},
        ("POST", "/wp/v2/media"): {"id": 9, "source_url": f"{SITE}/wp-content/uploads/bl-x.png"},
        ("POST", "/wp/v2/media/9"): {"id": 9},
        ("POST", "/wp/v2/posts"): _created,
    }))
    result = call(action="create_blog_post", title="Cómo elegir", content=LONG_BODY, excerpt="E",
                  badges="papelería, oficina", cta_url=f"{SITE}/contacto/", cta_label="Habla con nosotros",
                  image_url="https://fal.media/cover.png", image_alt="Una mesa")
    sent = fake.json_sent("POST", "/wp/v2/posts")
    assert sent["status"] == "publish" and sent["tags"] == [5, 6] and sent["featured_media"] == 9
    assert sent["content"].startswith(wp.AGENT_MARKER)
    assert f'href="{SITE}/contacto/"' in sent["content"] and "Habla con nosotros" in sent["content"]
    assert fake.json_sent("POST", "/wp/v2/media/9") == {"alt_text": "Una mesa"}
    assert result["status"] == "published" and result["url"] == f"{SITE}/nuevo/"
    assert result["cover"] == "attached"


def test_draft_mode_saves_a_draft(env, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    fake = wire(monkeypatch, FakeWP({("POST", "/wp/v2/posts"): _created}))
    result = call(action="create_blog_post", title="T", content=LONG_BODY)
    assert fake.json_sent("POST", "/wp/v2/posts")["status"] == "draft"
    assert result["status"] == "draft" and "DRAFT" in result["note"]


def test_a_user_who_may_not_publish_gets_pending_review(env, monkeypatch):
    def posts(request):
        if json.loads(request["body"])["status"] == "publish":
            return 403, {"code": "rest_cannot_publish", "message": "No puedes publicar"}
        return _created(request)

    wire(monkeypatch, FakeWP({("POST", "/wp/v2/posts"): posts}))
    result = call(action="create_blog_post", title="T", content=LONG_BODY)
    assert result["status"] == "pending" and "PENDING REVIEW" in result["note"]


def test_a_tag_the_user_may_not_create_is_skipped_not_fatal(env, monkeypatch):
    wire(monkeypatch, FakeWP({
        ("GET", "/wp/v2/tags"): [],
        ("POST", "/wp/v2/tags"): (403, {"code": "rest_cannot_create", "message": "no"}),
        ("POST", "/wp/v2/posts"): _created,
    }))
    result = call(action="create_blog_post", title="T", content=LONG_BODY, badges="nueva")
    assert result["success"] is True and result["tags_skipped"] == ["nueva"]


def test_upload_image_returns_the_library_url(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("POST", "/wp/v2/media"): {"id": 3, "source_url": f"{SITE}/u/bl.png"}}))
    result = call(action="upload_image", image_url="https://fal.media/x.png")
    upload = fake.sent("POST", "/wp/v2/media")[0]
    assert upload["headers"]["Content-Type"] == "image/png" and upload["body"] == PNG
    assert result == {"success": True, "url": f"{SITE}/u/bl.png", "media_id": 3}


def test_a_file_that_is_not_an_image_is_not_uploaded(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP())
    monkeypatch.setattr(publish, "_download_bytes", lambda url: b"<html>")
    assert "not a PNG" in call(action="upload_image", image_url="https://x.example/a")["error"]
    assert fake.sent("POST", "/wp/v2/media") == []


# ── 5. Manifest and context ─────────────────────────────────────────────────

def test_the_manifest_follows_the_users_capabilities(env, monkeypatch):
    author = {"capabilities": {"edit_posts": True, "upload_files": True}}
    wire(monkeypatch, FakeWP({
        ("GET", "/wp/v2/users/me"): author,
        ("GET", "/wp/v2/settings"): (403, {"code": "rest_forbidden", "message": "no"}),
        ("GET", "/wp/v2/pages"): [{"slug": "contacto", "link": f"{SITE}/contacto/", "title": {"rendered": "Contacto"}}],
        ("GET", "/wc/store/v1/products"): [{"id": 1}],
    }))
    result = call(action="site_manifest")
    assert result["platform"] == "wordpress" and result["publish_mode"] == "live"
    caps = result["capabilities"]
    assert caps["publish_modes"] == ["draft"] and caps["pages"] == "r" and caps["propose_edit"] is False
    assert caps["products"] == "r" and caps["buy_buttons"] == "link"
    assert result["pages"] == [{"key": "contacto", "route": "/contacto/", "configured": True, "title": "Contacto"}]
    assert result["languages"] == {"default": None, "live": []}


def test_the_manifest_reads_the_language_when_allowed(env, monkeypatch):
    wire(monkeypatch, FakeWP({("GET", "/wp/v2/settings"): {"language": "es_ES"}, ("GET", "/wp/v2/pages"): []}))
    assert call(action="site_manifest")["languages"] == {"default": "es", "live": ["es"]}


def test_site_context_lists_real_urls(env, monkeypatch):
    wire(monkeypatch, FakeWP({
        ("GET", "/wp/v2/pages"): [{"title": {"rendered": "Servicios"}, "link": f"{SITE}/servicios/"}],
        ("GET", "/wp/v2/categories"): [{"name": "Consejos", "count": 4, "link": f"{SITE}/category/consejos/"}],
        ("GET", "/wc/store/v1/products/categories"): [
            {"name": "Bolígrafos", "count": 12, "permalink": f"{SITE}/categoria/boligrafos/"},
            {"name": "Vacía", "count": 0, "permalink": f"{SITE}/categoria/vacia/"}],
    }))
    result = call(action="site_context")
    assert result["name"] == "Tienda Ejemplo"
    assert result["pages"] == [{"title": "Servicios", "url": f"{SITE}/servicios/"}]
    assert result["shop"]["categories"] == [{"name": "Bolígrafos", "count": 12, "url": f"{SITE}/categoria/boligrafos/"}]


def test_search_products_uses_the_store_api(env, monkeypatch):
    fake = wire(monkeypatch, FakeWP({("GET", "/wc/store/v1/products"): [{
        "name": "Bolígrafo azul", "permalink": f"{SITE}/producto/boli/", "is_in_stock": True,
        "prices": {"price": "195", "currency_minor_unit": 2, "currency_code": "EUR"},
        "categories": [{"name": "Bolígrafos"}]}]}))
    result = call(action="search_products", value="bolígrafo azul")
    assert fake.sent("GET", "/wc/store/v1/products")[0]["query"]["search"] == "bolígrafo azul"
    assert result["products"] == [{"name": "Bolígrafo azul", "url": f"{SITE}/producto/boli/", "price": 1.95,
                                   "currency": "EUR", "in_stock": True, "categories": ["Bolígrafos"]}]


def test_list_translations_is_empty_on_wordpress(env, monkeypatch):
    wire(monkeypatch, FakeWP())
    assert call(action="list_translations")["translations"] == []


# ── Platform gate ───────────────────────────────────────────────────────────

def test_only_the_publish_redirect_and_health_tools_run_on_wordpress(env):
    assert platform_refusal("bl_site_publish") is None
    assert platform_refusal("bl_site_redirect") is None  # through the Redirection plugin
    assert platform_refusal("bl_site_health") is None  # the checks-only set, wordpress_health.py
    for tool in ("bl_site_product", "product_enrich"):
        assert "works on bl-site sites only" in platform_refusal(tool)
