"""What a write to a client site leaves behind in every language it serves.

bl-site-package >= 1.36.0 translates a post or a page text on the site itself,
one model call per language, in parallel. The tool's whole job is to ask right
after the write and to say plainly which language is missing when it could not
— never to turn a finished write into an error, and never to write the post a
second time because a translation failed.

A single-language site is the case that must not move: same requests as before
the feature, plus one public GET of the site's config, and the same result.
"""

import json

import pytest

from tools import bl_site_publish_tool as mod

SITE = "https://cliente.example"
# create_blog_post refuses anything under MIN_BLOG_POST_WORDS.
LONG_BODY = " ".join(["palabra"] * mod.MIN_BLOG_POST_WORDS)


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setattr(mod, "_get_site_credentials", lambda: (SITE, "panel-pw"))
    monkeypatch.setattr(mod, "_get_jwt", lambda _u, _p: "jwt-token")


def wire(monkeypatch, *, config=None, translate=None, posts=None, post=None, put=None, error=None):
    """Record every request the tool makes, and answer each URL on its own.

    `config` is what GET /api/site/config returns (or an exception to raise),
    `translate` what a /translate call returns (or an exception), `posts` the
    rows GET /api/blog/posts lists, `post` the row GET /api/blog/posts/<id>
    returns and `put` what an update_blog_post PUT answers with. Anything else
    gets a plausible success.
    """
    calls = []

    def _http_json(method, url, body=None, token=None, timeout=None, **kw):
        calls.append({"method": method, "url": url, "body": body, "timeout": timeout})
        if url.endswith("/api/site/config"):
            if isinstance(config, Exception):
                raise config
            return {} if config is None else config
        if url.endswith("/translate"):
            if isinstance(translate, Exception):
                raise translate
            return translate or {}
        if error:
            raise error
        if method == "GET" and "/api/blog/posts/" in url:
            return post or {}
        if method == "GET" and url.endswith("/api/blog/posts"):
            return {"posts": posts or []}
        if method == "POST" and url.endswith("/api/blog/posts"):
            return {"id": 7, "slug": "x"}
        if url.endswith("/api/site/texts"):
            return {"success": True}
        if method == "PUT":
            return put or {"success": True, "id": 7, "slug": "x", "status": "published"}
        return {}

    monkeypatch.setattr(mod, "_http_json", _http_json)
    return calls


def _create(monkeypatch, **kwargs):
    """Publish a post through create_blog_post and return (calls, result)."""
    calls = wire(monkeypatch, **kwargs)
    return calls, json.loads(
        mod.bl_site_publish(action="create_blog_post", title="Una entrada", content=LONG_BODY)
    )


# ── single-language sites are unchanged apart from the config read ────────────

def test_a_single_language_site_is_asked_nothing_new(monkeypatch):
    """The whole feature must be invisible to a client who does not translate:
    one public config GET, then exactly today's POST and today's result."""
    calls, result = _create(monkeypatch)

    assert [(c["method"], c["url"]) for c in calls] == [
        ("GET", f"{SITE}/api/site/config"),
        ("POST", f"{SITE}/api/blog/posts"),
    ]
    assert result == {
        "success": True,
        "id": 7,
        "slug": "x",
        "status": "published",
        "note": "Published immediately — live on the blog now.",
    }


# ── multi-language sites: the post is translated after it exists ──────────────

def test_a_multi_language_site_translates_the_new_post(monkeypatch):
    calls, result = _create(
        monkeypatch,
        config={"site_languages": "es,de,en"},
        translate={
            "success": True,
            "created": [{"lang": "de", "id": 8, "slug": "x-de"},
                        {"lang": "en", "id": 9, "slug": "x-en"}],
            "updated": [],
            "failed": [],
            "skipped": [],
        },
    )

    translate_calls = [c for c in calls if c["url"].endswith("/translate")]
    assert len(translate_calls) == 1
    call = translate_calls[0]
    assert call["method"] == "POST"
    assert call["url"] == f"{SITE}/api/blog/posts/7/translate"
    assert call["body"] == {"refresh": False}
    assert call["timeout"] == 180, "a translation outlives the 15s request default"
    assert result["translations"]["languages"] == ["es", "de", "en"]
    assert result["translations"]["done"] == ["de", "en"]
    assert result["translations"]["failed"] == []
    assert "translation_warning" not in result


def test_a_failed_language_is_a_warning_and_never_a_second_post(monkeypatch):
    """The post is already live. A missing translation is reported, not retried
    by publishing the article again."""
    calls, result = _create(
        monkeypatch,
        config={"site_languages": "es,de,en"},
        translate={
            "success": True,
            "created": [{"lang": "en", "id": 9, "slug": "x-en"}],
            "updated": [],
            "failed": [{"lang": "de", "error": "timeout"}],
            "skipped": [],
        },
    )

    assert result["success"] is True
    assert result["translations"]["failed"] == [{"lang": "de", "error": "timeout"}]
    warning = result["translation_warning"]
    assert "de (timeout)" in warning
    assert "do not create the post again" in warning
    assert [c["url"] for c in calls].count(f"{SITE}/api/blog/posts") == 1


def test_a_site_without_the_translation_endpoint_is_told_the_version(monkeypatch):
    """A site older than 1.36.0 has no /translate. The agent must say so
    instead of retrying a write that already happened."""
    _, result = _create(
        monkeypatch,
        config={"site_languages": "es,de"},
        translate=RuntimeError(f"HTTP 404 from {SITE}/api/blog/posts/7/translate: Not Found"),
    )

    assert result["success"] is True
    assert "1.36.0" in result["translation_warning"]


def test_a_site_without_an_openrouter_key_says_so(monkeypatch):
    _, result = _create(
        monkeypatch,
        config={"site_languages": "es,de"},
        translate=RuntimeError(f'HTTP 400 from {SITE}/api/blog/posts/7/translate: {{"error": "no_api_key"}}'),
    )

    assert result["success"] is True
    assert "OpenRouter key" in result["translation_warning"]


def test_a_config_that_cannot_be_read_still_publishes_the_post(monkeypatch):
    """The config read is a convenience, not a precondition: a site having a
    bad day must not cost the client their article."""
    calls, result = _create(
        monkeypatch, config=RuntimeError(f"HTTP 500 from {SITE}/api/site/config: boom")
    )

    assert result["success"] is True
    assert "languages" in result["translation_warning"].lower()
    assert not [c for c in calls if c["url"].endswith("/translate")]


# ── page text: the same ask, with the field's keys ───────────────────────────

def test_page_text_is_translated_after_it_is_saved(monkeypatch):
    calls = wire(
        monkeypatch,
        config={"site_languages": "es,de,en"},
        translate={
            "success": True,
            "translated": [{"lang": "de", "keys": ["page_index_title"]},
                           {"lang": "en", "keys": ["page_index_title"]}],
            "failed": [],
            "skipped": [],
        },
    )

    result = json.loads(
        mod.bl_site_publish(action="update_page_text", field="page_index_title", value="Hola")
    )

    saves = [c for c in calls if c["url"] == f"{SITE}/api/site/texts"]
    assert saves[0]["body"] == {"page_index_title": "Hola"}
    translate_call = next(c for c in calls if c["url"].endswith("/translate"))
    assert translate_call["url"] == f"{SITE}/api/site/texts/translate"
    assert translate_call["body"] == {"keys": ["page_index_title"]}
    assert result["translations"]["done"] == ["de", "en"]
    assert "translation_warning" not in result


def test_a_key_with_nothing_to_translate_is_not_a_failure(monkeypatch):
    """The site skips a URL or a number as `skipped`, which is a decision, not
    an error: nothing is missing and the agent must not report a gap."""
    wire(
        monkeypatch,
        config={"site_languages": "es,de"},
        translate={
            "success": True,
            "translated": [{"lang": "de", "keys": ["page_index_title"]}],
            "failed": [],
            "skipped": [{"key": "page_index_cta_url", "reason": "not_translatable"}],
        },
    )

    result = json.loads(
        mod.bl_site_publish(
            action="update_page_text", field="page_index_cta_url", value="https://x.example"
        )
    )

    assert "translation_warning" not in result


# ── edits: only the agent that rewrites live prose re-translates ─────────────

def test_the_content_updater_retranslates_after_its_edit(monkeypatch):
    calls = wire(
        monkeypatch,
        config={"site_languages": "es,de,en"},
        translate={
            "success": True,
            "created": [],
            "updated": [{"lang": "de", "id": 11}, {"lang": "en", "id": 12}],
            "failed": [],
            "skipped": [],
        },
    )

    result = json.loads(
        mod.bl_site_publish(
            action="update_blog_post", post_id="7", content="<p>x</p>", author="content-updater"
        )
    )

    call = next(c for c in calls if c["url"].endswith("/translate"))
    assert call["url"] == f"{SITE}/api/blog/posts/7/translate"
    assert call["body"] == {"refresh": True}
    assert result["translations"]["done"] == ["de", "en"]


@pytest.mark.parametrize("author", ["maintenance", "infographic", "onsite-seo", None])
def test_other_edits_never_touch_translations(monkeypatch, author):
    """A link fix or an inline SVG infographic is applied to the original only;
    re-translating an infographic would risk breaking its validated SVG."""
    calls = wire(monkeypatch, config={"site_languages": "es,de,en"})

    result = json.loads(
        mod.bl_site_publish(
            action="update_blog_post", post_id="7", content="<p>x</p>", author=author
        )
    )

    assert [c["url"] for c in calls] == [f"{SITE}/api/blog/posts/7"]
    assert "translations" not in result and "translation_warning" not in result


# ── list_posts: translations are the site's output, not source material ──────

def test_translation_rows_are_not_offered_as_originals(monkeypatch):
    """An agent that rewrote a translation would leave the original behind."""
    wire(
        monkeypatch,
        posts=[
            {"id": 1, "title": "Original", "slug": "a", "status": "published",
             "translation_of": None},
            {"id": 2, "title": "Original (DE)", "slug": "a-de", "status": "published",
             "translation_of": 1},
            {"id": 3, "title": "Sin clave", "slug": "b", "status": "draft"},
        ],
    )

    result = json.loads(mod.bl_site_publish(action="list_posts"))

    assert [p["id"] for p in result["posts"]] == [1, 3]


# ── list_translations: only the rows the site translated ─────────────────────

def test_list_translations_returns_only_translated_rows_with_their_keys(monkeypatch):
    """The complement of list_posts: the Translation Reviewer is the only agent
    that edits a translation, so it is the only one that sees them."""
    wire(
        monkeypatch,
        posts=[
            {"id": 1, "title": "Original", "slug": "a", "status": "published",
             "translation_of": None},
            {"id": 2, "title": "Original (DE)", "slug": "a-de", "status": "published",
             "translation_of": 1, "lang": "de", "content_hash": "h2",
             "created_at": "2026-12-02", "updated_at": "2026-12-03"},
            {"id": 3, "title": "Sin clave", "slug": "b", "status": "draft"},
            {"id": 4, "title": "Original (EN)", "slug": "a-en", "status": "published",
             "translation_of": 1, "lang": "en", "content_hash": "h4",
             "created_at": "2026-12-04", "updated_at": "2026-12-05"},
        ],
    )

    result = json.loads(mod.bl_site_publish(action="list_translations"))

    assert result["success"] is True
    # The site's order (created_at DESC) is preserved, not re-sorted here.
    assert [t["id"] for t in result["translations"]] == [2, 4]
    assert set(result["translations"][0]) == {
        "id", "title", "slug", "status", "lang", "translation_of",
        "content_hash", "created_at", "updated_at",
    }
    # No body: a listing stays small, exactly like list_posts.
    assert all("content" not in t for t in result["translations"])
    translation = result["translations"][1]
    assert (translation["lang"], translation["translation_of"]) == ("en", 1)


def test_list_translations_on_a_site_with_none_is_an_empty_success(monkeypatch):
    """A single-language (or pre-1.35.0) site has no translation rows, and that
    is an empty listing, not an error."""
    wire(monkeypatch, posts=[
        {"id": 1, "title": "Original", "slug": "a", "status": "published"}
    ])

    result = json.loads(mod.bl_site_publish(action="list_translations"))

    assert result == {"success": True, "translations": []}


# ── the reviewer reads lang/translation_of and records a body fingerprint ─────

def test_get_post_returns_lang_and_translation_of(monkeypatch):
    """The reviewer has to know which original a translation belongs to and in
    which language it is written."""
    wire(monkeypatch, post={
        "id": 2, "title": "Original (DE)", "slug": "a-de", "status": "published",
        "lang": "de", "translation_of": 1, "content": "…", "content_hash": "h2",
    })

    result = json.loads(mod.bl_site_publish(action="get_post", post_id="2"))

    assert result["lang"] == "de"
    assert result["translation_of"] == 1


def test_update_blog_post_returns_the_content_hash_the_put_answered(monkeypatch):
    """The PUT returns the full row, so its content_hash is the fingerprint of
    the body that landed — recorded to notice a later re-translation."""
    wire(monkeypatch, put={
        "success": True, "id": 2, "slug": "a-de", "status": "published",
        "content_hash": "h-landed",
    })

    result = json.loads(
        mod.bl_site_publish(
            action="update_blog_post", post_id="2", content="<p>x</p>",
            author="translation-reviewer",
        )
    )

    assert result["content_hash"] == "h-landed"


def test_a_translation_reviewer_edit_never_asks_the_site_to_translate(monkeypatch):
    """An edit to a translation row must never trigger a translate call — the
    site would refuse it (is_translation) and re-running it is pointless."""
    calls = wire(monkeypatch, config={"site_languages": "es,de,en"})

    json.loads(
        mod.bl_site_publish(
            action="update_blog_post", post_id="2", content="<p>x</p>",
            author="translation-reviewer",
        )
    )

    assert [c["url"] for c in calls] == [f"{SITE}/api/blog/posts/2"]
    assert not [c for c in calls if c["url"].endswith("/translate")]
    assert not [c for c in calls if c["url"].endswith("/api/site/config")]


# ── which languages count as live ────────────────────────────────────────────

def test_the_default_language_leads_the_live_list(monkeypatch):
    calls, result = _create(
        monkeypatch,
        config={"default_language": "de", "site_languages": "es"},
        translate={"success": True, "created": [{"lang": "es", "id": 8, "slug": "x-es"}],
                   "updated": [], "failed": [], "skipped": []},
    )

    assert result["translations"]["languages"] == ["de", "es"]
    assert next(c for c in calls if c["url"].endswith("/translate"))["url"] == (
        f"{SITE}/api/blog/posts/7/translate"
    )


def test_a_language_with_no_translation_target_is_ignored(monkeypatch):
    """`fr` is not a language this product produces; a site listing only it is
    single-language, and the tool must not call an endpoint for it."""
    calls, result = _create(monkeypatch, config={"site_languages": "fr"})

    assert [c["url"] for c in calls] == [
        f"{SITE}/api/site/config",
        f"{SITE}/api/blog/posts",
    ]
    assert "translations" not in result
