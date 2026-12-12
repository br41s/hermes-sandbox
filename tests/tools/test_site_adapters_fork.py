"""Phase 0 of the platform-agnostic agents (bl-site-package docs/platform-agnostic-agents.md).

What these pin, in order of blast radius:

1. A profile with no ``SITE_PLATFORM`` and no ``SITE_PUBLISH_MODE`` — every rental that
   exists today — behaves exactly as before: bl-site, posts go live.
2. A profile naming a platform with no adapter is refused before any request, so a typo or
   a WordPress profile provisioned too early never sends bl-site calls to the wrong site.
3. ``SITE_PUBLISH_MODE=draft`` saves new posts as drafts and tells the agent so.
4. ``site_manifest`` returns the site's own manifest, or one derived from older APIs.
5. Platform detection for the connect page.
"""

import json

import pytest

from tools import bl_site_publish_tool as publish
from tools import site_adapters
from tools.site_adapters import bl_site as adapter
from tools.site_adapters import detect

SITE = "https://cliente.example"
LONG_BODY = " ".join(["palabra"] * publish.MIN_BLOG_POST_WORDS)


@pytest.fixture
def env(monkeypatch):
    """The profile's .env, as get_env_value reads it."""
    values: dict[str, str] = {}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    return values


@pytest.fixture
def site(monkeypatch):
    monkeypatch.setattr(publish, "_get_site_credentials", lambda: (SITE, "panel-pw"))
    monkeypatch.setattr(publish, "_get_jwt", lambda _u, _p: "jwt-token")


def wire(monkeypatch, routes):
    """Answer the tool's requests from ``routes`` ({(method, path): response}); record them."""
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


# ── 1. Today's profiles ──────────────────────────────────────────────────────

def test_an_unset_platform_is_bl_site(env):
    assert site_adapters.configured_platform() == "bl-site"
    assert site_adapters.platform_refusal("bl_site_publish") is None


def test_an_unset_publish_mode_is_live(env):
    assert site_adapters.publish_mode() == "live"


def test_a_profile_with_nothing_new_still_publishes_live(env, site, monkeypatch):
    calls = wire(monkeypatch, {("POST", "/api/blog/posts"): {"id": 7, "slug": "una-entrada"}})
    result = json.loads(publish.bl_site_publish(action="create_blog_post", title="Una entrada", content=LONG_BODY))
    posted = [body for method, path, body in calls if (method, path) == ("POST", "/api/blog/posts")]
    assert posted[0]["status"] == "published"
    assert result["status"] == "published"
    assert "live" in result["note"]


@pytest.mark.parametrize("value", ["BL-SITE", " bl-site "])
def test_the_platform_name_is_case_and_space_insensitive(env, value):
    env["SITE_PLATFORM"] = value
    assert site_adapters.platform_refusal("bl_site_publish") is None


@pytest.mark.parametrize("value", ["Live", "publish", "borrador", ""])
def test_anything_but_draft_publishes_live(env, value):
    env["SITE_PUBLISH_MODE"] = value
    assert site_adapters.publish_mode() == "live"


# ── 2. Platforms without an adapter ─────────────────────────────────────────

def _refused_without_a_request(monkeypatch, call):
    calls = wire(monkeypatch, {})
    result = json.loads(call())
    assert "error" in result
    assert calls == [], "a refused platform must not reach the network"
    return result["error"]


def test_a_known_platform_without_an_adapter_is_refused(env, site, monkeypatch):
    env["SITE_PLATFORM"] = "wordpress"
    error = _refused_without_a_request(
        monkeypatch, lambda: publish.bl_site_publish(action="list_posts"))
    assert "wordpress" in error and "no wordpress adapter" in error


def test_an_unknown_platform_names_the_value(env, site, monkeypatch):
    env["SITE_PLATFORM"] = "wordpres"
    error = _refused_without_a_request(
        monkeypatch, lambda: publish.bl_site_publish(action="list_posts"))
    assert "'wordpres'" in error and "not a known platform" in error


def test_every_site_tool_checks_the_platform(env, monkeypatch):
    from tools import bl_site_health_tool, bl_site_product_tool, bl_site_redirect_tool, product_enrich_tool

    env["SITE_PLATFORM"] = "shopify"
    for module in (bl_site_health_tool, bl_site_product_tool, bl_site_redirect_tool):
        monkeypatch.setattr(module, "_get_site_credentials", lambda: pytest.fail("credentials read"))
    monkeypatch.setattr(product_enrich_tool, "_get_site_credentials", lambda: pytest.fail("credentials read"))
    for module in (bl_site_product_tool, bl_site_redirect_tool):
        monkeypatch.setattr(module, "_refuse_if_scripted", lambda: None)
    monkeypatch.setattr(bl_site_product_tool, "_refuse_if_scripted", lambda: None)

    results = [
        bl_site_health_tool.bl_site_health(action="check"),
        bl_site_product_tool.bl_site_product(action="list_pending"),
        bl_site_redirect_tool.bl_site_redirect(action="scan"),
        product_enrich_tool.product_enrich(action="verify", sku="1", url="https://x.example/p"),
    ]
    for raw in results:
        assert "no shopify adapter" in json.loads(raw)["error"]


# ── 3. Draft mode ───────────────────────────────────────────────────────────

def test_draft_mode_saves_a_draft_and_says_so(env, site, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    calls = wire(monkeypatch, {("POST", "/api/blog/posts"): {"id": 7, "slug": "una-entrada"}})
    result = json.loads(publish.bl_site_publish(action="create_blog_post", title="Una entrada", content=LONG_BODY))
    posted = [body for method, path, body in calls if (method, path) == ("POST", "/api/blog/posts")]
    assert posted[0]["status"] == "draft"
    assert result["status"] == "draft"
    assert "DRAFT" in result["note"] and "Do not create it again" in result["note"]


def test_draft_mode_still_translates_and_the_translations_stay_drafts(env, site, monkeypatch):
    """The site copies the original's status onto each translation, so the owner finds the
    original and its translations side by side in the panel, all unpublished."""
    env["SITE_PUBLISH_MODE"] = "draft"
    calls = wire(monkeypatch, {
        ("GET", "/api/site/config"): {"default_language": "es", "site_languages": "es,en"},
        ("POST", "/api/blog/posts"): {"id": 7, "slug": "una-entrada"},
        ("POST", "/api/blog/posts/7/translate"): {"translated": [{"lang": "en", "id": 8}], "failed": []},
    })
    publish.bl_site_publish(action="create_blog_post", title="Una entrada", content=LONG_BODY)
    assert ("POST", "/api/blog/posts/7/translate", {"refresh": False}) in calls


def test_draft_mode_does_not_touch_updates(env, site, monkeypatch):
    """update_blog_post never changes publication status, in either mode."""
    env["SITE_PUBLISH_MODE"] = "draft"
    calls = wire(monkeypatch, {("PUT", "/api/blog/posts/7"): {"content_hash": "h2"}})
    publish.bl_site_publish(action="update_blog_post", post_id="7", content="Nuevo", base_hash="h1")
    put = [body for method, path, body in calls if method == "PUT"]
    assert put and "status" not in put[0]


# ── 4. The manifest ─────────────────────────────────────────────────────────

SITE_MANIFEST = {
    "contract": "1", "platform": "bl-site", "version": "1.37.0",
    "languages": {"default": "es", "live": ["es"]},
    "capabilities": {"revisions": "native", "translations": "none"},
}


def test_site_manifest_returns_the_sites_own_answer(env, site, monkeypatch):
    env["SITE_PUBLISH_MODE"] = "draft"
    wire(monkeypatch, {("GET", "/api/agent/v1/manifest"): SITE_MANIFEST})
    result = json.loads(publish.bl_site_publish(action="site_manifest"))
    assert result["source"] == "site"
    assert result["capabilities"]["revisions"] == "native"
    assert result["publish_mode"] == "draft"


def test_site_manifest_is_derived_on_a_site_older_than_the_endpoint(env, site, monkeypatch):
    wire(monkeypatch, {
        ("GET", "/api/agent/v1/manifest"): RuntimeError("HTTP 404 from x: Not Found"),
        ("GET", "/api/site/config"): {
            "site_url": "https://cliente.example/", "default_language": "es", "site_languages": "es,de",
            "page_servicios_title": "Servicios", "page_quienes_title": "",
        },
        ("GET", "/api/site/status"): {"version": "1.36.5", "test_mode": True},
        ("GET", "/api/products/count"): {"count": 14487},
    })
    result = json.loads(publish.bl_site_publish(action="site_manifest"))
    caps = result["capabilities"]
    assert result["source"] == "derived"
    assert result["site_url"] == "https://cliente.example"
    assert result["languages"] == {"default": "es", "live": ["es", "de"]}
    assert caps["revisions"] == "native" and caps["conditional_write"] is True
    assert caps["translations"] == "site"
    assert caps["products"] == "r" and caps["buy_buttons"] == "build"
    assert caps["test_mode"] is True
    pages = {p["key"]: p["configured"] for p in result["pages"]}
    assert pages == {"index": True, "quienes": False, "servicios": True, "contacto": False}
    assert result["publish_mode"] == "live"


def test_a_very_old_site_reports_what_it_cannot_do():
    def http(method, url, token=None, **_kw):
        if url.endswith("/api/site/config"):
            return {"default_language": "es"}
        raise RuntimeError("HTTP 404 from x: Not Found")

    result = adapter.manifest(SITE, "jwt", http)
    caps = result["capabilities"]
    assert result["version"] is None
    assert caps["revisions"] == "none" and caps["conditional_write"] is False
    assert caps["translations"] == "none" and caps["products"] == "none"
    assert caps["test_mode"] is False


def test_a_manifest_error_other_than_404_is_not_hidden():
    def http(method, url, token=None, **_kw):
        raise RuntimeError("HTTP 500 from x: boom")

    with pytest.raises(RuntimeError, match="HTTP 500"):
        adapter.manifest(SITE, "jwt", http)


@pytest.mark.parametrize("version, expected", [
    ("1.7.9", "none"), ("1.8.0", "native"), ("v1.36.5", "native"), ("garbage", "none"),
])
def test_revisions_follow_the_release_that_shipped_them(version, expected):
    def http(method, url, token=None, **_kw):
        if url.endswith("/api/site/status"):
            return {"version": version}
        if url.endswith("/api/agent/v1/manifest"):
            raise RuntimeError("HTTP 404 from x: Not Found")
        return {}

    assert adapter.manifest(SITE, "jwt", http)["capabilities"]["revisions"] == expected


# ── 5. Detection ────────────────────────────────────────────────────────────

def fake_fetch(pages):
    def fetch(url):
        return pages.get(url)
    return fetch


@pytest.mark.parametrize("raw, normal", [
    ("example.com", "https://example.com"),
    ("https://Example.com/", "https://example.com"),
    ("http://example.com/tienda/", "http://example.com/tienda"),
    ("https://example.com:8443", "https://example.com:8443"),
    ("ftp://example.com", None),
    ("https://user:pw@example.com", None),
    ("", None),
])
def test_urls_are_normalised_before_anything_is_fetched(raw, normal):
    assert detect.normalize_url(raw) == normal


def test_a_bl_site_answers_its_public_config():
    result = detect.detect_platform("cliente.example", fake_fetch({
        "https://cliente.example/api/site/config": (200, json.dumps({"company_name": "X", "page_index_title": "Hola"})),
    }))
    assert result == {"url": "https://cliente.example", "platform": "bl-site", "supported": True,
                      "woocommerce": False, "signal": "api_site_config"}


def test_wordpress_is_found_through_its_rest_index_and_reports_woocommerce():
    result = detect.detect_platform("https://shop.example", fake_fetch({
        "https://shop.example/api/site/config": (404, "<html>"),
        "https://shop.example/wp-json/": (200, json.dumps({"namespaces": ["oembed/1.0", "wp/v2", "wc/v3"]})),
    }))
    assert result["platform"] == "wordpress"
    assert result["woocommerce"] is True
    assert result["supported"] is False, "no WordPress adapter yet"


def test_a_json_answer_without_bl_site_keys_is_not_bl_site():
    result = detect.detect_platform("https://x.example", fake_fetch({
        "https://x.example/api/site/config": (200, json.dumps({"ok": True})),
        "https://x.example/": (200, "<html></html>"),
    }))
    assert result["platform"] is None and result["signal"] == "no_match"


@pytest.mark.parametrize("html, platform", [
    ('<script src="https://cdn.shopify.com/s/files/x.js"></script>', "shopify"),
    ('<meta name="generator" content="Wix.com Website Builder">', "wix"),
    ('<link href="https://static1.squarespace.com/static/x.css">', "squarespace"),
    ('<html data-wf-site="abc123">', "webflow"),
    ('<meta name="generator" content="Ghost 5.80">', "ghost"),
    ('<link rel="stylesheet" href="/wp-content/themes/x/style.css">', "wordpress"),
])
def test_the_home_page_fingerprints(html, platform):
    result = detect.detect_platform("https://x.example", fake_fetch({"https://x.example/": (200, html)}))
    assert result["platform"] == platform
    assert result["signal"] == "html"


def test_an_unreachable_site_says_so():
    result = detect.detect_platform("https://down.example", fake_fetch({}))
    assert result["platform"] is None and result["signal"] == "unreachable"


def test_an_invalid_url_fetches_nothing():
    def fetch(_url):
        pytest.fail("fetched an invalid URL")

    assert detect.detect_platform("javascript:alert(1)", fetch)["signal"] == "invalid_url"
