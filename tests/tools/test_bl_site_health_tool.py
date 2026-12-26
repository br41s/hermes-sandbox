"""Tests for the Website Maintenance health check.

The value of this tool is that it measures the same things every run, so the
tests pin the parts that decide what a client is told: what counts as down,
what counts as a broken link, publish drift, the empty-sitemap detection, and
the once-per-month report gate (which must survive a retried run).

Every HTTP call is faked — the point is the classification logic, not urllib.
"""

import hashlib
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tools import bl_site_health_tool as health

SITE = "https://cliente.example"

GOOD_LD = json.dumps({
    "@context": "https://schema.org",
    "@type": "Plumber",
    "name": "Fontanería García",
    "telephone": "+34600000000",
    "address": {"@type": "PostalAddress", "addressLocality": "Vigo"},
})

PAGE_HTML = f"""
<html><head><title>Inicio</title>
<meta name="description" content="Fontanería y reformas de baño en Vigo, urgencias 24 horas">
<script type="application/ld+json">{GOOD_LD}</script>
</head><body>
<a href="/servicios">Servicios</a>
<a href="/pagina-inventada">Rota</a>
<a href="https://externo.example/roto">Fuera</a>
<a href="mailto:hola@cliente.example">Mail</a>
<a href="https://wa.me/34600000000">WhatsApp</a>
<a href="tel:600000000">Llámanos</a>
<img src="/uploads/a.webp" alt="Un baño reformado">
<img src="/uploads/b.webp" alt="">
<img src="https://otrodominio.example/c.jpg" alt="Foto ajena">
</body></html>
"""


def page(title="Inicio", desc="Fontanería y reformas de baño en Vigo, urgencias 24 horas",
         ld=None, body=""):
    """One HTML page, for the checks that read the document rather than its status."""
    script = f'<script type="application/ld+json">{ld}</script>' if ld is not None else ""
    return (
        f"<html><head><title>{title}</title>"
        f'<meta name="description" content="{desc}">{script}</head>'
        f"<body>{body}</body></html>"
    )

SITEMAP_WITH_URLS = "<urlset><url><loc>https://cliente.example/</loc></url></urlset>"
SITEMAP_EMPTY = "<urlset></urlset>"

CONFIG = {
    "company_name": "Fontanería García",
    "sector": "Instalaciones",
    "site_url": SITE,
    "page_index_title": "Fontanería en Vigo",
    "page_index_subtitle": "Urgencias 24h",
    "page_index_desc": "Reparaciones y reformas",
    "page_quienes_title": "Quiénes somos",
    "page_quienes_desc": "Equipo propio",
    "page_servicios_title": "Servicios",
    "page_servicios_desc": "Lo que hacemos",
    "page_contacto_title": "Contacto",
    "page_contacto_desc": "Escríbenos",
    "page_blog_title": "Blog",
    "legal_name": "García e Hijos SL",
    "legal_id": "B12345678",
    "legal_address": "Calle Real 1",
    "legal_email": "legal@cliente.example",
    "biz_city": "Vigo",
    "biz_phone": "600000000",
    "biz_street": "Calle Real 1",
    "biz_postal_code": "36201",
    "whatsapp_number": "34600000000",
}

POSTS = {"posts": [
    {"id": 1, "slug": "post-vivo", "title": "Post vivo", "status": "published"},
    {"id": 2, "slug": "post-borrador", "title": "Borrador", "status": "draft"},
]}

# What a current instance's GET /api/site/status answers (bl-site-package
# PR #32). The default fetcher serves the same version from main's
# package.json, so the healthy fixture is "up to date".
STATUS = {
    "version": "1.3.0",
    "built_at": "2026-08-01T00:00:00Z",
    "last_build_ok": True,
    "smtp_configured": True,
    "notify_email_configured": True,
    "test_mode": True,
    "posts": {"published": 1, "draft": 1},
}

ALL_GOOD_HEADERS = {h: "x" for h in health.EXPECTED_HEADERS}


@pytest.fixture(autouse=True)
def isolated_history(tmp_path, monkeypatch):
    """Point the run history at a temp dir — it normally lives in the profile home."""
    monkeypatch.setattr(health, "_history_path", lambda: tmp_path / "history.json")


class FakeApi:
    """Stands in for the client's panel API.

    The daily tests drive the same public endpoints a visitor does, and the
    site's own instance answers them with ``persisted`` and an ``owner_email``
    result — modelled here so "the owner e-mail went out" can actually be false.
    """

    def __init__(self):
        self.posts: list[tuple[str, dict]] = []
        self.notifies: list[dict] = []
        self.fail_post = False
        self.fail_notify = False
        self.persisted = True
        # None = the site's own e-mail to the owner was sent.
        self.owner_error: str | None = None
        self.products: list[dict] = [{"sku": "A1"}]
        # None = the instance predates /api/site/status and 404s it, which
        # the release check must survive (and report as drift).
        self.status: dict | None = dict(STATUS)

    def _owner(self) -> dict:
        if self.owner_error is None:
            return {"sent": True, "error": None}
        return {"sent": False, "error": self.owner_error}

    def __call__(self, method, url, body=None, token=None):
        if url.endswith("/api/site/config"):
            return dict(CONFIG)
        if url.endswith("/api/site/status"):
            if self.status is None:
                raise RuntimeError("HTTP 404 from /api/site/status: Cannot GET")
            return dict(self.status)
        if url.endswith("/api/blog/posts"):
            return POSTS
        if "/api/products" in url and method == "GET":
            return {"products": [dict(p) for p in self.products]}
        if url.endswith("/api/contact") and method == "POST":
            if self.fail_post:
                raise RuntimeError("HTTP 500 from /api/contact: boom")
            self.posts.append(("/api/contact", body))
            return {
                "success": True,
                "test": True,
                "persisted": self.persisted,
                "owner_email": self._owner(),
            }
        if url.endswith("/api/reservations") and method == "POST":
            if self.fail_post:
                raise RuntimeError("HTTP 500 from /api/reservations: boom")
            self.posts.append(("/api/reservations", body))
            return {
                "success": True,
                "test": True,
                "persisted": self.persisted,
                "total_cents": 1000,
                "shipping_cents": 0,
                "owner_email": self._owner(),
            }
        if url.endswith("/api/site/notify") and method == "POST":
            if self.fail_notify:
                raise RuntimeError("HTTP 503 from /api/site/notify: smtp_not_configured")
            self.notifies.append(body)
            return {"success": True, "operator_copied": bool(body.get("operator_copy"))}
        raise AssertionError(f"unexpected API call {method} {url}")


@pytest.fixture(autouse=True)
def fake_api(monkeypatch):
    api = FakeApi()
    monkeypatch.setattr(health, "_http_json", api)
    monkeypatch.setattr(health, "_tls_days_remaining", lambda url: {
        "host": "cliente.example", "expires": "2027-01-01", "days_remaining": 200,
    })
    # Most clients have no previous site; the sweep opts in via OLD_SITE_URL.
    monkeypatch.setattr(health, "_get_old_site_url", lambda: None)
    return api


def daily_config(**overrides):
    """The daily-test config the autouse fixture installs, with overrides."""
    base = {
        "tz": ZoneInfo("Europe/Madrid"),
        "tz_name": "Europe/Madrid",
        "checks": {"uptime", "links", "form", "order"},
        "extra_urls": [],
        "notices": [],
    }
    base.update(overrides)
    return base


@pytest.fixture(autouse=True)
def backup_calls(monkeypatch):
    """No test reaches the network for the daily backup (tests/tools/test_bl_site_backup_fork.py)."""
    calls = []

    def fake(site_url, token, home):
        calls.append(site_url)
        return {"status": "ok", "file": "bl-site-backup-2026-06-01.tar.gz"}

    monkeypatch.setattr(health.bl_site_backup, "daily_backup", fake)
    return calls


def test_run_check_takes_the_daily_backup(monkeypatch, backup_calls):
    assert run(monkeypatch)["backup"]["status"] == "ok"
    assert backup_calls == [SITE]


@pytest.fixture(autouse=True)
def daily_test_config(monkeypatch):
    """Pin the daily-test config and the local clock for every test."""
    monkeypatch.setattr(health, "_local_now",
                        lambda tz: datetime(2026, 6, 1, 9, 5, tzinfo=tz))
    monkeypatch.setattr(health, "_daily_test_config", lambda: daily_config())


def make_fetcher(overrides=None, sitemap=SITEMAP_WITH_URLS):
    """Fake _fetch: everything 200 with PAGE_HTML unless overridden per URL."""
    overrides = overrides or {}

    def _fetch(url, method="GET"):
        if url in overrides:
            return {"url": url, "bytes": 100, "ms": 50, "headers": {}, "body": "", **overrides[url]}
        body = PAGE_HTML
        if url == health.RELEASED_PACKAGE_JSON_URL:
            body = json.dumps({"name": "bl-site-package", "version": STATUS["version"]})
        elif url.endswith("/sitemap.xml"):
            body = sitemap
        elif url.endswith("/robots.txt"):
            body = "User-agent: *"
        return {
            "url": url,
            "status": 200,
            "ms": 100,
            "bytes": len(body),
            "headers": dict(ALL_GOOD_HEADERS) if url == SITE + "/" else {},
            "body": body,
        }

    return _fetch


def run(monkeypatch, config=None, **kwargs):
    if config is not None:
        api = health._http_json

        def _with_config(method, url, body=None, token=None):
            if url.endswith("/api/site/config"):
                return dict(config)
            return api(method, url, body=body, token=token)

        monkeypatch.setattr(health, "_http_json", _with_config)
    monkeypatch.setattr(health, "_fetch", make_fetcher(**kwargs))
    return health._run_check(SITE, "tok")


def test_healthy_site_reports_all_up(monkeypatch):
    result = run(monkeypatch)
    assert result["availability"]["all_up"] is True
    assert result["availability"]["down"] == []
    assert result["missing_security_headers"] == []
    assert result["publish_drift"] == []


def test_a_down_route_is_an_outage(monkeypatch):
    result = run(monkeypatch, overrides={SITE + "/contacto": {"status": 502}})
    assert result["availability"]["all_up"] is False
    assert [d["path"] for d in result["availability"]["down"]] == ["/contacto"]


def test_transport_failure_counts_as_down(monkeypatch):
    # status 0 is what _fetch returns for DNS/refused/TLS/timeouts. "Did not
    # answer" and "answered 500" are both outages and must both survive.
    result = run(monkeypatch, overrides={SITE + "/servicios": {"status": 0, "error": "timed out"}})
    down = result["availability"]["down"]
    assert [d["path"] for d in down] == ["/servicios"]
    assert down[0]["error"] == "timed out"


def test_broken_internal_and_external_links_are_found(monkeypatch):
    result = run(monkeypatch, overrides={
        SITE + "/pagina-inventada": {"status": 404},
        "https://externo.example/roto": {"status": 404},
    })
    urls = {b["url"]: b for b in result["broken_links"]}
    assert urls[SITE + "/pagina-inventada"]["internal"] is True
    assert urls["https://externo.example/roto"]["internal"] is False
    # The page each broken link was found on is what makes it fixable.
    assert "/" in urls[SITE + "/pagina-inventada"]["found_on"]


def test_catalogue_links_do_not_spend_the_budget_before_the_blog(monkeypatch):
    """/productos lists hundreds of build-generated links; with a cap of 5 they used to
    exhaust it, so a dead CTA on a blog post was never looked at (Shoroban, 2026-11)."""
    monkeypatch.setattr(health, "LINK_CHECK_CAP", 5)
    shelf = "".join(f'<a href="/productos/p{i}">p{i}</a>' for i in range(10))
    result = run(monkeypatch, overrides={
        SITE + "/productos": {"status": 200, "body": page(body=shelf)},
        SITE + "/blog/post-vivo": {
            "status": 200, "body": page(body='<a href="https://retirado.example/contacto">CTA</a>')},
        "https://retirado.example/contacto": {"status": 401},
    })
    urls = {b["url"] for b in result["broken_links"]}
    assert "https://retirado.example/contacto" in urls
    assert not any("/productos/p" in u for u in urls)


def test_a_lookalike_host_is_not_the_clients_own_site(monkeypatch):
    """Internal means the same host; a prefix match would call cliente.example.evil.test internal."""
    lookalike = SITE + ".evil.test/x"
    result = run(monkeypatch, overrides={
        SITE + "/blog/post-vivo": {"status": 200, "body": page(body=f'<a href="{lookalike}">x</a>')},
        lookalike: {"status": 404},
    })
    broken = {b["url"]: b for b in result["broken_links"]}
    assert broken[lookalike]["internal"] is False


def test_whatsapp_links_do_not_spend_the_link_budget(monkeypatch):
    """Each page pre-fills its own wa.me text, so they are all unique URLs: 74 of Shoroban's 120
    probes went to them and the dead CTA behind them was never reached (2026-11-20)."""
    monkeypatch.setattr(health, "LINK_CHECK_CAP", 3)
    chat = "".join(f'<a href="https://wa.me/34600000000?text=pagina{i}">w</a>' for i in range(8))
    result = run(monkeypatch, overrides={
        SITE + "/blog/post-vivo": {
            "status": 200,
            "body": page(body=chat + '<a href="https://retirado.example/contacto">CTA</a>')},
        "https://retirado.example/contacto": {"status": 401},
    })
    urls = {b["url"] for b in result["broken_links"]}
    assert "https://retirado.example/contacto" in urls
    assert not any("wa.me" in u for u in urls)


def test_mailto_and_anchors_are_never_checked(monkeypatch):
    result = run(monkeypatch)
    assert not any("mailto:" in b["url"] for b in result["broken_links"])


def test_valid_internal_routes_are_published_for_the_agent(monkeypatch):
    # The agent rewrites broken internal links to one of these and may not
    # invent a route, so the list has to come from the tool, not the prompt.
    result = run(monkeypatch)
    assert "/servicios" in result["valid_internal_routes"]
    assert "/privacidad" in result["valid_internal_routes"]


SPANISH_ONLY = ("/quienes-somos", "/servicios", "/contacto", "/privacidad", "/uso-de-ia")


@pytest.mark.parametrize("lang, own", [
    ("de", ("/ueber-uns", "/leistungen", "/kontakt", "/datenschutz", "/ki-nutzung")),
    ("en", ("/about-us", "/services", "/contact", "/privacy", "/ai-use")),
    ("fr", ("/qui-sommes-nous", "/services", "/contact", "/confidentialite", "/usage-ia")),
])
def test_a_site_is_checked_at_its_default_languages_paths(monkeypatch, lang, own):
    # The German test site was reported down on five Spanish paths it never serves (2026-12-22).
    config = {**CONFIG, "default_language": lang, "site_languages": "es,en"}
    result = run(monkeypatch, config=config,
                 overrides={SITE + path: {"status": 404} for path in SPANISH_ONLY})
    assert result["availability"]["down"] == []
    assert result["daily_tests"]["checks"]["uptime"] == "pass"
    visited = {p["path"] for p in result["pages"]}
    assert set(own) <= visited
    assert set(own) <= set(result["valid_internal_routes"])
    assert not visited & set(SPANISH_ONLY)


def test_a_page_down_on_a_german_site_is_still_reported(monkeypatch):
    result = run(monkeypatch, config={**CONFIG, "default_language": "de"},
                 overrides={SITE + "/kontakt": {"status": 404}})
    assert [d["path"] for d in result["availability"]["down"]] == ["/kontakt"]


def test_an_unknown_default_language_falls_back_to_spanish(monkeypatch):
    result = run(monkeypatch, config={**CONFIG, "default_language": "it"})
    assert "/contacto" in {p["path"] for p in result["pages"]}


def test_publish_drift_is_a_published_post_that_404s(monkeypatch):
    result = run(monkeypatch, overrides={SITE + "/blog/post-vivo": {"status": 404}})
    assert [d["slug"] for d in result["publish_drift"]] == ["post-vivo"]


def test_drafts_are_not_expected_to_be_reachable(monkeypatch):
    result = run(monkeypatch)
    assert all(d["slug"] != "post-borrador" for d in result["publish_drift"])
    assert result["posts"] == {"published": 1, "total": 2}


def test_empty_sitemap_is_detected(monkeypatch):
    result = run(monkeypatch, sitemap=SITEMAP_EMPTY)
    assert result["sitemap"]["urls"] == 0
    assert result["sitemap"]["not_indexable"] is False


def test_a_staging_site_says_its_empty_sitemap_is_on_purpose(monkeypatch):
    robots = {"status": 200, "body": "User-agent: *\nDisallow: /\n"}
    result = run(monkeypatch, sitemap=SITEMAP_EMPTY, overrides={SITE + "/robots.txt": robots})
    assert result["sitemap"] == {**result["sitemap"], "urls": 0, "not_indexable": True}


def test_a_noindex_header_alone_marks_the_site_not_indexable(monkeypatch):
    noindex = {"status": 200, "body": PAGE_HTML, "headers": {**ALL_GOOD_HEADERS, "x-robots-tag": "noindex, nofollow"}}
    result = run(monkeypatch, overrides={SITE + "/": noindex})
    assert result["sitemap"]["not_indexable"] is True


def test_missing_security_header_is_reported(monkeypatch):
    headers = {h: "x" for h in health.EXPECTED_HEADERS if h != "strict-transport-security"}
    result = run(monkeypatch, overrides={
        SITE + "/": {"status": 200, "headers": headers, "body": PAGE_HTML},
    })
    assert result["missing_security_headers"] == ["strict-transport-security"]


def test_image_issues_split_missing_alt_from_hotlinked(monkeypatch):
    result = run(monkeypatch)
    issues = {(i["src"], i["issue"]) for i in result["image_issues"]}
    assert ("/uploads/b.webp", "missing_alt") in issues
    assert ("https://otrodominio.example/c.jpg", "hotlinked") in issues
    assert not any(i["src"] == "/uploads/a.webp" for i in result["image_issues"])


def test_the_empty_alt_of_an_infographic_poster_is_not_an_issue(monkeypatch):
    """It is required there; flagging it set two agents undoing each other's work."""
    figure = ('<figure class="article-infographic article-infographic--poster">'
              '<img src="/uploads/poster.webp" alt=""><svg></svg></figure>'
              '<figure class="article-infographic"><img src="/uploads/sin-alt.webp"></figure>'
              '<figure class="foto"><img src="/uploads/foto.webp" alt=""></figure>')
    result = run(monkeypatch, overrides={
        SITE + "/": {"status": 200, "body": page(body=figure)}})
    missing = {i["src"] for i in result["image_issues"] if i["issue"] == "missing_alt"}
    assert "/uploads/poster.webp" not in missing
    assert {"/uploads/sin-alt.webp", "/uploads/foto.webp"} <= missing


def test_slow_and_heavy_pages_use_fixed_budgets(monkeypatch):
    result = run(monkeypatch, overrides={
        SITE + "/servicios": {
            "status": 200, "ms": health.SLOW_PAGE_MS + 1,
            "bytes": health.HEAVY_PAGE_BYTES + 1, "body": PAGE_HTML,
        },
    })
    assert [p["path"] for p in result["slow_pages"]] == ["/servicios"]
    assert [p["path"] for p in result["heavy_pages"]] == ["/servicios"]


def test_empty_config_fields_are_reported_never_filled(monkeypatch, fake_api):
    result = run(monkeypatch, config={
        **CONFIG, "legal_id": "", "biz_phone": "   ", "page_servicios_desc": "",
    })
    assert result["empty_legal_fields"] == ["legal_id"]
    assert result["empty_business_fields"] == ["biz_phone"]
    assert result["empty_page_fields"] == ["page_servicios_desc"]


def test_history_accumulates_and_rolls_up(monkeypatch):
    run(monkeypatch)
    run(monkeypatch, overrides={SITE + "/": {"status": 500}})
    result = run(monkeypatch)
    assert result["history"]["runs_recorded"] == 3
    assert result["history"]["incidents_in_window"] == 1
    assert result["history"]["uptime_pct"] == pytest.approx(66.7)


def test_report_is_due_once_per_month_and_stamping_is_idempotent(monkeypatch):
    result = run(monkeypatch)
    period = result["report_period"]
    assert result["report_due"] is True

    first = json.loads(health.bl_site_health(action="record_report", period=period, summary="ok"))
    assert first == {"success": True, "period": period, "already_recorded": False}

    # A retried run must not produce a second report for the same month.
    assert run(monkeypatch)["report_due"] is False
    second = json.loads(health.bl_site_health(action="record_report", period=period))
    assert second["already_recorded"] is True


# ---------------------------------------------------------------------------
# Social and contact endpoints
# ---------------------------------------------------------------------------

def test_malformed_contact_endpoints_are_their_own_category(monkeypatch):
    result = run(monkeypatch, config={
        **CONFIG,
        "whatsapp_number": "12",              # too few digits to dial
        "biz_phone": "600 00",                # ditto
        "legal_email": "legal-at-cliente",    # no @
    })
    found = {(i["kind"], i["source"]) for i in result["social_contact_issues"]}
    assert ("whatsapp", "config:whatsapp_number") in found
    assert ("phone", "config:biz_phone") in found
    assert ("email", "config:legal_email") in found
    # And it stays out of broken_links — "2 dead social links" has to be
    # readable as such in the report.
    assert not any("legal-at-cliente" in b["url"] for b in result["broken_links"])


def test_wellformed_contact_endpoints_are_silent(monkeypatch):
    assert run(monkeypatch)["social_contact_issues"] == []


def test_dead_social_profile_is_reported(monkeypatch):
    result = run(
        monkeypatch,
        config={**CONFIG, "biz_instagram": "https://instagram.com/se-fue"},
        overrides={"https://instagram.com/se-fue": {"status": 404}},
    )
    issues = [i for i in result["social_contact_issues"] if i["kind"] == "social"]
    assert [i["issue"] for i in issues] == ["dead_profile"]


def test_bot_blocked_social_profile_is_not_called_dead(monkeypatch):
    # Facebook/Instagram/LinkedIn answer 403/429/999 to a datacenter IP. Calling
    # that "dead" would be a monthly false positive on a working profile.
    for status in (403, 429, 999):
        result = run(
            monkeypatch,
            config={**CONFIG, "biz_facebook": "https://facebook.com/cliente"},
            overrides={"https://facebook.com/cliente": {"status": status}},
        )
        assert result["social_contact_issues"] == [], status


def test_social_field_that_is_not_a_url_is_reported_without_fetching(monkeypatch):
    result = run(monkeypatch, config={**CONFIG, "biz_facebook": "@cliente"})
    assert [i["issue"] for i in result["social_contact_issues"]] == ["invalid_url"]


def test_malformed_mailto_in_page_html_is_caught(monkeypatch):
    # _normalize skips mailto:/tel:/whatsapp: on purpose, so nothing checked
    # these until this category existed.
    result = run(monkeypatch, overrides={
        SITE + "/contacto": {
            "status": 200,
            "body": page(body='<a href="mailto:hola cliente.example">Mail</a>'),
        },
    })
    assert [(i["kind"], i["issue"]) for i in result["social_contact_issues"]] == [
        ("email", "invalid_format"),
    ]


# ---------------------------------------------------------------------------
# Duplicate / thin content
# ---------------------------------------------------------------------------

def test_identical_titles_across_pages_are_flagged(monkeypatch):
    # Every page in the fixture serves the same <title>.
    result = run(monkeypatch)
    pairs = result["duplicate_content"]["duplicate_titles"]
    assert pairs
    assert all(p["ratio"] >= health.DUPLICATE_RATIO for p in pairs)


def test_distinct_titles_and_descriptions_are_silent(monkeypatch):
    def fetcher(url, method="GET"):
        if url.endswith("/sitemap.xml"):
            body = SITEMAP_WITH_URLS
        elif url.endswith("/robots.txt"):
            body = "User-agent: *"
        else:
            slug = url.rsplit("/", 1)[-1] or "inicio"
            # Genuinely different prose, not the same sentence with one word
            # swapped — that would (correctly) trip the similarity threshold.
            body = page(
                title=f"Titulo unico de {slug}",
                desc=" ".join(
                    f"{slug}{n}" for n in hashlib.sha1(slug.encode(), usedforsecurity=False).hexdigest()[:14]
                ),
                ld=GOOD_LD,
            )
        return {"url": url, "status": 200, "ms": 100, "bytes": len(body),
                "headers": dict(ALL_GOOD_HEADERS) if url == SITE + "/" else {}, "body": body}

    monkeypatch.setattr(health, "_fetch", fetcher)
    dup = health._run_check(SITE, "tok")["duplicate_content"]
    assert dup["duplicate_titles"] == []
    assert dup["duplicate_descriptions"] == []
    assert dup["thin_descriptions"] == []


def test_short_meta_description_is_thin(monkeypatch):
    result = run(monkeypatch, overrides={
        SITE + "/servicios": {"status": 200, "body": page(desc="Servicios")},
    })
    thin = result["duplicate_content"]["thin_descriptions"]
    assert [t["page"] for t in thin] == ["/servicios"]
    assert thin[0]["chars"] < health.THIN_META_MIN_CHARS


def test_duplicate_content_is_never_auto_fixed(monkeypatch):
    # The tool reports; there is no write path for it. Guards the boundary.
    result = run(monkeypatch)
    assert set(result["duplicate_content"]) == {
        "duplicate_titles", "duplicate_descriptions", "missing_titles",
        "thin_descriptions", "similarity_threshold", "thin_below_chars",
    }


# ---------------------------------------------------------------------------
# Structured data
# ---------------------------------------------------------------------------

def test_valid_jsonld_produces_no_issues(monkeypatch):
    sd = run(monkeypatch)["structured_data"]
    assert sd["issues"] == []
    assert sd["blocks_checked"] > 0


def test_unparseable_jsonld_is_reported(monkeypatch):
    result = run(monkeypatch, overrides={
        SITE + "/servicios": {"status": 200, "body": page(ld="{ nope, }")},
    })
    issues = result["structured_data"]["issues"]
    assert [i["issue"] for i in issues] == ["invalid_json"]
    assert issues[0]["page"] == "/servicios"


def test_missing_required_schema_field_is_reported(monkeypatch):
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "BlogPosting",
        "headline": "Como cambiar un grifo", "author": {"@type": "Organization", "name": "X"},
    })
    result = run(monkeypatch, overrides={
        SITE + "/blog/post-vivo": {"status": 200, "body": page(ld=ld)},
    })
    issues = result["structured_data"]["issues"]
    assert [(i["issue"], i["field"]) for i in issues] == [
        ("missing_required_field", "datePublished"),
    ]


def test_faq_with_an_empty_answer_is_reported(monkeypatch):
    # The exact drift class that has bitten biglobster.top twice: a FAQPage
    # whose structured data no longer matches what the page says.
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "FAQPage",
        "mainEntity": [
            {"@type": "Question", "name": "Cuanto tarda?",
             "acceptedAnswer": {"@type": "Answer", "text": "Un dia"}},
            {"@type": "Question", "name": "Y el precio?",
             "acceptedAnswer": {"@type": "Answer", "text": "  "}},
        ],
    })
    result = run(monkeypatch, overrides={
        SITE + "/blog/post-vivo": {"status": 200, "body": page(ld=ld)},
    })
    issues = result["structured_data"]["issues"]
    assert [(i["issue"], i["item"]) for i in issues] == [("faq_answer_empty", 1)]


def test_article_pointing_at_the_wrong_url_is_reported(monkeypatch):
    # What a blank or stale site_url config key produces.
    ld = json.dumps({
        "@context": "https://schema.org", "@type": "BlogPosting",
        "headline": "H", "author": "A", "datePublished": "2026-01-01T00:00:00Z",
        "url": "https://otro-sitio.example/blog/post-vivo",
    })
    result = run(monkeypatch, overrides={
        SITE + "/blog/post-vivo": {"status": 200, "body": page(ld=ld)},
    })
    issue = result["structured_data"]["issues"][0]
    assert issue["issue"] == "url_mismatch"
    assert issue["expected"] == SITE + "/blog/post-vivo"


def test_localbusiness_site_wide_url_is_not_a_mismatch(monkeypatch):
    # base.njk emits the same LocalBusiness on every page, carrying the site
    # root URL by design. Flagging that would be noise on every run.
    assert run(monkeypatch)["structured_data"]["issues"] == []


def test_graph_and_list_wrappers_are_unwrapped_not_rejected(monkeypatch):
    # A @graph and a bare array are both legal JSON-LD. Reporting either as
    # broken would be a false positive on a perfectly valid page.
    ld = json.dumps({"@graph": [json.loads(GOOD_LD), json.loads(GOOD_LD)]})
    result = run(monkeypatch, overrides={
        SITE + "/servicios": {"status": 200, "body": page(ld=ld)},
    })
    assert result["structured_data"]["issues"] == []


def test_a_list_valued_type_is_not_reported_as_missing(monkeypatch):
    # schema.org allows @type: ["Store", "Plumber"].
    ld = json.dumps({
        "@context": "https://schema.org", "@type": ["Store", "Plumber"],
        "name": "Fontanería García",
    })
    result = run(monkeypatch, overrides={
        SITE + "/servicios": {"status": 200, "body": page(ld=ld)},
    })
    assert result["structured_data"]["issues"] == []


def test_hostile_jsonld_never_crashes_the_check(monkeypatch):
    # Whatever a client's template emits, the daily run has to survive it —
    # a traceback here means no report at all that day.
    ld = json.dumps([
        "una cadena suelta",
        {"@context": "https://schema.org", "@type": "FAQPage",
         "mainEntity": [{"@type": "Question", "name": 7, "acceptedAnswer": "no soy objeto"}]},
        {"@context": 5, "@type": "BlogPosting", "url": {"nope": True},
         "headline": "H", "author": "A", "datePublished": "x", "sameAs": "no soy lista"},
    ])
    result = run(monkeypatch, overrides={
        SITE + "/servicios": {"status": 200, "body": page(ld=ld)},
    })
    kinds = {i["issue"] for i in result["structured_data"]["issues"]}
    assert "not_an_object" in kinds
    assert "faq_answer_empty" in kinds
    assert "missing_context" in kinds
    assert "wrong_type" in kinds


def test_page_without_any_jsonld_is_listed(monkeypatch):
    result = run(monkeypatch, overrides={
        SITE + "/contacto": {"status": 200, "body": page(ld=None)},
    })
    assert result["structured_data"]["pages_without_jsonld"] == ["/contacto"]


# ---------------------------------------------------------------------------
# Old-site redirect sweep
# ---------------------------------------------------------------------------

OLD = "https://vieja.example"
OLD_SITEMAP = (
    "<urlset>"
    f"<url><loc>{OLD}/servicios</loc></url>"
    f"<url><loc>{OLD}/vieja-pagina</loc></url>"
    f"<url><loc>{OLD}/foto.jpg</loc></url>"
    "</urlset>"
)


def test_sweep_does_not_run_without_an_old_site(monkeypatch):
    assert run(monkeypatch)["old_site_redirects"] is None


def test_old_paths_that_dead_end_on_the_new_site_are_reported(monkeypatch):
    monkeypatch.setattr(health, "_get_old_site_url", lambda: OLD)
    result = run(monkeypatch, overrides={
        OLD + "/sitemap.xml": {"status": 200, "body": OLD_SITEMAP},
        SITE + "/vieja-pagina": {"status": 404},
    })
    sweep = result["old_site_redirects"]
    assert sweep["path_source"] == "sitemap"
    # /foto.jpg is an asset, not a lost page — it never enters the sweep.
    assert sweep["paths_checked"] == 2
    assert sweep["resolved"] == 1
    assert [d["new_url"] for d in sweep["dead_ends"]] == [SITE + "/vieja-pagina"]


def test_sweep_falls_back_to_homepage_links_without_a_sitemap(monkeypatch):
    monkeypatch.setattr(health, "_get_old_site_url", lambda: OLD)
    result = run(monkeypatch, overrides={
        OLD + "/sitemap.xml": {"status": 404},
        OLD + "/": {"status": 200, "body": page(body=(
            f'<a href="/quienes-somos">Nosotros</a>'
            f'<a href="{OLD}/tarifas">Tarifas</a>'
            f'<a href="https://otro.example/x">Fuera</a>'
        ))},
        SITE + "/tarifas": {"status": 404},
    })
    sweep = result["old_site_redirects"]
    assert sweep["path_source"] == "homepage_links"
    # Only the old site's own paths; an outbound link is not a path to migrate.
    assert sweep["paths_checked"] == 2
    assert [d["new_url"] for d in sweep["dead_ends"]] == [SITE + "/tarifas"]


# ---------------------------------------------------------------------------
# Release drift
# ---------------------------------------------------------------------------

def test_matching_versions_are_not_outdated(monkeypatch):
    release = run(monkeypatch)["release"]
    assert release == {"deployed": "1.3.0", "latest": "1.3.0", "outdated": False}


def test_stale_instance_is_outdated(monkeypatch, fake_api):
    fake_api.status = {**STATUS, "version": "1.2.0"}
    release = run(monkeypatch)["release"]
    assert release == {"deployed": "1.2.0", "latest": "1.3.0", "outdated": True}


def test_instance_ahead_of_main_is_also_outdated(monkeypatch, fake_api):
    # Deployed > released means something shipped outside the release flow.
    # Drift in either direction is BigLobster's to reconcile.
    fake_api.status = {**STATUS, "version": "1.4.0"}
    assert run(monkeypatch)["release"]["outdated"] is True


def test_instance_without_the_status_endpoint_is_null_not_a_crash(monkeypatch, fake_api):
    # An instance predating bl-site-package PR #32 404s /api/site/status.
    # That is itself drift evidence and must never take down the whole check.
    fake_api.status = None
    result = run(monkeypatch)
    assert result["release"]["deployed"] is None
    assert result["release"]["outdated"] is None
    assert result["availability"]["all_up"] is True


def test_github_outage_degrades_latest_to_unknown(monkeypatch):
    release = run(monkeypatch, overrides={
        health.RELEASED_PACKAGE_JSON_URL: {"status": 503},
    })["release"]
    assert release == {"deployed": "1.3.0", "latest": None, "outdated": None}


def test_garbage_package_json_is_unknown_not_a_crash(monkeypatch):
    release = run(monkeypatch, overrides={
        health.RELEASED_PACKAGE_JSON_URL: {
            "status": 200, "body": "<html>rate limited</html>",
        },
    })["release"]
    assert release["latest"] is None
    assert release["outdated"] is None


# ---------------------------------------------------------------------------
# Daily live tests
# ---------------------------------------------------------------------------

def _posts_to(fake_api, path):
    return [body for url, body in fake_api.posts if url == path]


def test_daily_healthy_site_passes_all_four_and_sends_one_report(monkeypatch, fake_api):
    dt = run(monkeypatch)["daily_tests"]
    assert dt["ran"] is True
    assert dt["checks"] == {
        "uptime": "pass", "links": "pass", "form": "pass", "order": "pass",
    }
    assert dt["failed"] == []
    assert dt["emails"]["failure_alert"] is None
    subjects = [n["subject"] for n in fake_api.notifies]
    # The all-clear is the daily report now (tools/maintenance_report.py); the form and order
    # "TEST:" receipts are the site's own e-mails, not notifies.
    assert subjects == ["Revisión diaria de tu web — Fontanería García — 01/06/2026: todo lo crítico funciona"]
    # The POSTs are the same visitor calls the contract defines.
    assert _posts_to(fake_api, "/api/contact")[0]["test"] is True
    assert _posts_to(fake_api, "/api/reservations")[0]["test"] is True
    saved = health._load_history()["daily_tests"]
    assert len(saved) == 1 and saved[0]["status"] == "done"


def test_daily_second_run_same_day_does_nothing(monkeypatch, fake_api):
    run(monkeypatch)
    posts = len(fake_api.posts)
    notifies = len(fake_api.notifies)
    second = run(monkeypatch)["daily_tests"]
    assert second["ran"] is False
    assert second["reason"] == "already_ran_today"
    assert len(fake_api.posts) == posts
    assert len(fake_api.notifies) == notifies


def test_daily_run_is_stamped_before_the_first_post(monkeypatch, fake_api):
    # A failed submission must still burn the day's attempt — otherwise every
    # retry re-mails the client.
    fake_api.fail_post = True
    first = run(monkeypatch)["daily_tests"]
    assert first["checks"]["form"] == "fail"
    saved = health._load_history()["daily_tests"]
    assert saved[-1]["status"] == "done"
    assert "form" in saved[-1]["failed"]
    contacts = len(_posts_to(fake_api, "/api/contact"))
    assert run(monkeypatch)["daily_tests"]["ran"] is False
    assert len(_posts_to(fake_api, "/api/contact")) == contacts


@pytest.mark.parametrize("status", [
    {key: value for key, value in STATUS.items() if key != "test_mode"},
    None,
])
def test_daily_form_and_order_need_test_mode(monkeypatch, fake_api, status):
    fake_api.status = status
    dt = run(monkeypatch)["daily_tests"]
    assert dt["checks"]["form"] == "not_available"
    assert dt["checks"]["order"] == "not_available"
    assert [
        url for url, _ in fake_api.posts
        if url in ("/api/contact", "/api/reservations")
    ] == []
    assert any("redeploy" in notice for notice in dt["operator_notices"])
    assert dt["emails"]["failure_alert"] is None


@pytest.mark.parametrize(("error", "detail", "customer"), [
    ("ESOCKET", "could not connect to its mail server (ESOCKET)", "no pudo conectar con el servidor de correo"),
    ("EAUTH", "mail server refused the notification (EAUTH)", "rechazó el aviso"),
])
def test_a_lost_connection_is_not_reported_as_a_rejection(error, detail, customer):
    payload = {"persisted": True, "owner_email": {"sent": False, "error": error}}
    check = health._owner_delivery(payload, "not stored")
    assert check["status"] == "fail" and detail in check["detail"]
    assert customer in health._failure_detail_es("form", check)


def test_daily_form_reports_unconfigured_mailer(monkeypatch, fake_api):
    fake_api.owner_error = "smtp_not_configured"
    dt = run(monkeypatch)["daily_tests"]
    assert dt["checks"]["form"] == "fail"
    alert = dt["emails"]["failure_alert"]
    assert alert["sent"] is True
    assert alert["operator_copied"] is True
    notify = next(n for n in fake_api.notifies if n["subject"].startswith("TEST FALLIDO"))
    assert "formulario" in notify["subject"]
    assert notify["operator_copy"] is True


def test_daily_order_is_skipped_when_nothing_is_sold(monkeypatch, fake_api):
    fake_api.products = []
    dt = run(monkeypatch)["daily_tests"]
    assert dt["checks"]["order"] == "skipped"
    assert _posts_to(fake_api, "/api/reservations") == []


def test_daily_order_carries_the_first_shipping_zone(monkeypatch, fake_api):
    zones = json.dumps([{"id": "otros"}, {"id": "peninsula"}])
    run(monkeypatch, config={**CONFIG, "shipping_zones": zones})
    body = _posts_to(fake_api, "/api/reservations")[0]
    assert body["shipping_zone"] == "peninsula"


def test_daily_uptime_failure_alerts_and_leads_the_report(monkeypatch, fake_api):
    result = run(monkeypatch, overrides={SITE + "/contacto": {"status": 502}})
    dt = result["daily_tests"]
    assert dt["checks"]["uptime"] == "fail"
    assert dt["emails"]["failure_alert"]["sent"] is True
    report = next(n for n in fake_api.notifies if n["subject"].startswith("Revisión diaria"))
    assert "1 punto crítico" in report["subject"] and report["operator_copy"] is True
    critical = report["body_markdown"].split("PUNTOS CRÍTICOS")[1].split("AVISOS")[0]
    assert "La página /contacto no respondió (código 502)." in critical
    subject = next(
        n["subject"] for n in fake_api.notifies if n["subject"].startswith("TEST FALLIDO")
    )
    assert "la web" in subject


def test_daily_links_fail_when_the_number_is_not_linked(monkeypatch):
    dt = run(monkeypatch, config={**CONFIG, "whatsapp_number": "34600999888"})["daily_tests"]
    assert dt["checks"]["links"] == "fail"


def test_daily_notify_failure_is_recorded_not_raised(monkeypatch, fake_api):
    fake_api.fail_notify = True
    fake_api.owner_error = "smtp_not_configured"
    result = run(monkeypatch)
    dt = result["daily_tests"]
    assert dt["ran"] is True
    assert dt["notify_failed"] is True
    assert dt["emails"]["failure_alert"]["sent"] is False
    assert "503" in dt["emails"]["failure_alert"]["error"]
    daily = result["customer_emails"]["daily"]
    assert daily["sent"] is False and "503" in daily["error"] and daily["channel"] == "site_notify"


def test_daily_checks_can_be_limited(monkeypatch, fake_api):
    monkeypatch.setattr(health, "_daily_test_config",
                        lambda: daily_config(checks={"uptime"}))
    dt = run(monkeypatch)["daily_tests"]
    assert set(dt["checks"]) == {"uptime"}
    assert [
        url for url, _ in fake_api.posts
        if url in ("/api/contact", "/api/reservations")
    ] == []


def test_daily_extra_urls_fail_and_feed_the_link_search(monkeypatch, fake_api):
    monkeypatch.setattr(health, "_daily_test_config", lambda: daily_config(
        extra_urls=["https://extra.example/ok", "https://extra.example/down"]))
    # The core pages carry 600000000; the configured phone is only on the extra
    # page, so links can pass only if that page's HTML reaches the search.
    dt = run(monkeypatch, config={**CONFIG, "biz_phone": "600000001"}, overrides={
        "https://extra.example/ok": {
            "status": 200, "body": page(body='<a href="tel:600000001">Llama</a>')},
        "https://extra.example/down": {"status": 500},
    })["daily_tests"]
    assert dt["checks"]["extra_urls"] == "fail"
    assert dt["checks"]["links"] == "pass"


def test_daily_tests_rollup_counts_days(monkeypatch):
    days = iter([datetime(2026, 6, 1, 9, 5), datetime(2026, 6, 2, 9, 5)])  # one reading per run
    monkeypatch.setattr(health, "_local_now", lambda tz: next(days).replace(tzinfo=tz))
    run(monkeypatch)
    rollup = run(monkeypatch)["daily_tests_30d"]
    assert rollup["days_run"] == 2
    assert rollup["days_all_passed"] == 2
    assert rollup["failures_by_check"] == {}


def test_daily_tests_run_on_a_legacy_history_file(monkeypatch):
    # Old files still carry the monthly probe's key; it must load and be ignored.
    health._history_path().write_text(json.dumps({
        "runs": [], "reports": [],
        "form_checks": [{"period": "2026-05", "result": "persisted"}],
    }), encoding="utf-8")
    result = run(monkeypatch)
    assert result["daily_tests"]["ran"] is True
    assert health._load_history()["daily_tests"][-1]["status"] == "done"


def test_tool_refuses_without_profile_credentials(monkeypatch):
    monkeypatch.setattr(health, "_get_site_credentials", lambda: (None, None))
    out = health.bl_site_health(action="check")
    assert "BL_SITE_URL" in out


@pytest.fixture(autouse=True)
def _creds(monkeypatch):
    monkeypatch.setattr(health, "_get_site_credentials", lambda: (SITE, "pw"))
    monkeypatch.setattr(health, "_get_jwt", lambda url, pw: "tok")



# ---------------------------------------------------------------------------
# Boilerplate meta descriptions (advisory, probabilistic)
# ---------------------------------------------------------------------------

def _fake_typesafe(monkeypatch, noul=None, *, error=None, per_path=None):
    """Serve one System One answer per call. Returns the captured requests."""
    import io
    import json as _json
    import urllib.request

    captured = []

    def fake_urlopen(request, timeout=None):
        body = _json.loads(request.data.decode("utf-8"))
        captured.append({"url": request.full_url,
                         "headers": dict(request.headers),
                         "body": body})
        if error is not None:
            raise error
        value = noul
        if per_path is not None:
            value = per_path.get(body["state"]["page_path"], 0.0)
        payload = {"model": "jev-latest",
                   "answers": {"is_boilerplate": {"type": "noul", "noul": value}}}
        return io.BytesIO(_json.dumps(payload).encode("utf-8"))

    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-test")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return captured


LONG_A = "Servicio profesional de fontanería con atención rápida en toda la ciudad."
LONG_B = "Reparación de calderas de gas y mantenimiento anual certificado en Vigo."


def test_check_is_skipped_without_a_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    out = health._check_boilerplate_descriptions({"/a": "A"}, {"/a": LONG_A})
    assert out["status"] == "skipped"
    assert "TYPESAFE_API_KEY" in out["reason"]
    assert out["generic"] == []


def test_the_key_comes_from_the_runs_profile_scope_not_the_process_env(monkeypatch):
    """A rental run bills its own scope's key, never the default profile's."""
    from agent.secret_scope import reset_secret_scope, set_secret_scope

    captured = _fake_typesafe(monkeypatch, noul=0.1)  # os.environ: "sk-test"
    token = set_secret_scope({"TYPESAFE_API_KEY": "sk-rental"})
    try:
        out = health._check_boilerplate_descriptions({"/a": "A"}, {"/a": LONG_A})
    finally:
        reset_secret_scope(token)
    assert out["status"] == "ok"
    assert [c["headers"]["Authorization"] for c in captured] == ["Bearer sk-rental"]


def test_an_empty_scope_skips_the_check_even_with_a_process_key(monkeypatch):
    """Under multiplex (production) the scope is authoritative: a rental whose .env
    lacks the key skips the check instead of billing BigLobster's."""
    from agent import secret_scope
    from agent.secret_scope import reset_secret_scope, set_secret_scope

    monkeypatch.setattr(secret_scope, "_MULTIPLEX_ACTIVE", True)
    captured = _fake_typesafe(monkeypatch, noul=0.93)
    token = set_secret_scope({})
    try:
        out = health._check_boilerplate_descriptions({"/a": "A"}, {"/a": LONG_A})
    finally:
        reset_secret_scope(token)
    assert out["status"] == "skipped" and captured == []


def test_decisive_boilerplate_is_reported(monkeypatch):
    _fake_typesafe(monkeypatch, noul=0.93)
    out = health._check_boilerplate_descriptions({"/a": "A"}, {"/a": LONG_A})
    assert out["status"] == "ok"
    assert [g["page"] for g in out["generic"]] == ["/a"]
    assert out["generic"][0]["probability"] == 0.93


def test_specific_and_uncertain_descriptions_stay_silent(monkeypatch):
    """Silence inside the band is what keeps a daily run stable."""
    _fake_typesafe(monkeypatch, per_path={"/a": 0.04, "/b": 0.55})
    out = health._check_boilerplate_descriptions(
        {"/a": "A", "/b": "B"}, {"/a": LONG_A, "/b": LONG_B})
    assert out["status"] == "ok"
    assert out["checked"] == 2
    assert out["generic"] == []


def test_thin_descriptions_are_not_sent(monkeypatch):
    """They are already reported deterministically; asking twice adds nothing."""
    captured = _fake_typesafe(monkeypatch, noul=0.99)
    out = health._check_boilerplate_descriptions(
        {"/a": "A", "/thin": "T"}, {"/a": LONG_A, "/thin": "corto"})
    assert out["checked"] == 1
    assert [c["body"]["state"]["page_path"] for c in captured] == ["/a"]
    assert [g["page"] for g in out["generic"]] == ["/a"]


def test_cap_is_reported_as_truncated(monkeypatch):
    _fake_typesafe(monkeypatch, noul=0.01)
    n = health.BOILERPLATE_CHECK_CAP + 5
    descriptions = {f"/p{i}": f"{LONG_A} {i}" for i in range(n)}
    out = health._check_boilerplate_descriptions({}, descriptions)
    assert out["checked"] == health.BOILERPLATE_CHECK_CAP
    assert out["eligible"] == n
    assert out["truncated"] is True


def test_a_failed_call_skips_rather_than_reporting_a_clean_result(monkeypatch):
    """A partial check must never render as 'looked and found nothing'."""
    _fake_typesafe(monkeypatch, error=TimeoutError("timed out"))
    out = health._check_boilerplate_descriptions({"/a": "A"}, {"/a": LONG_A})
    assert out["status"] == "skipped"
    assert "TimeoutError" in out["reason"]
    assert out["generic"] == []


def test_request_matches_the_documented_system_one_shape(monkeypatch):
    captured = _fake_typesafe(monkeypatch, noul=0.5)
    health._check_boilerplate_descriptions({"/a": "Inicio"}, {"/a": LONG_A})
    assert len(captured) == 1
    req = captured[0]
    assert req["url"] == "https://api.typesafe.ai/v1/systemone"
    assert req["headers"]["Authorization"] == "Bearer sk-test"
    assert req["body"]["model"] == "jev-latest"
    assert req["body"]["state"] == {
        "page_path": "/a", "page_title": "Inicio", "meta_description": LONG_A}
    assert req["body"]["questions"]["is_boilerplate"]["type"] == "noul"


def test_report_carries_the_section_and_degrades_without_a_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    section = run(monkeypatch)["boilerplate_descriptions"]
    assert section["status"] == "skipped"
    assert section["generic"] == []


# --- Site access (HTTP Basic Auth gate) ------------------------------------

import base64


def _patch_site_access(monkeypatch, *, site_url, env=None):
    """Wire _site_access_header to a fake profile scope (no real profile/env)."""
    import sys
    import types

    values = env or {}

    def fake_get_env_value(key, *args, **kwargs):
        return values.get(key)

    # hermes_cli.config may not be importable in a bare env; patch the module
    # attribute directly so the in-function `from hermes_cli.config import ...` sees it.
    config_mod = sys.modules.get("hermes_cli.config")
    if config_mod is None:
        config_mod = types.ModuleType("hermes_cli.config")
        monkeypatch.setitem(sys.modules, "hermes_cli.config", config_mod)
        if "hermes_cli" not in sys.modules:
            pkg = types.ModuleType("hermes_cli")
            pkg.__path__ = []
            monkeypatch.setitem(sys.modules, "hermes_cli", pkg)
        monkeypatch.setattr(sys.modules["hermes_cli"], "config", config_mod, raising=False)
    monkeypatch.setattr(config_mod, "get_env_value", fake_get_env_value, raising=False)
    monkeypatch.setattr(health, "_get_site_credentials", lambda: (site_url, "pw"))


def test_site_access_header_none_when_keys_unset(monkeypatch):
    _patch_site_access(monkeypatch, site_url="https://cliente.example", env={})
    assert health._site_access_header("https://cliente.example/") is None


def test_site_access_header_none_when_only_one_key(monkeypatch):
    _patch_site_access(monkeypatch, site_url="https://cliente.example",
                       env={"BL_SITE_ACCESS_USER": "u"})
    assert health._site_access_header("https://cliente.example/") is None
    _patch_site_access(monkeypatch, site_url="https://cliente.example",
                       env={"BL_SITE_ACCESS_PASSWORD": "p"})
    assert health._site_access_header("https://cliente.example/") is None


def test_site_access_header_same_host_and_rejects_foreign(monkeypatch):
    _patch_site_access(monkeypatch, site_url="https://cliente.example",
                       env={"BL_SITE_ACCESS_USER": "user", "BL_SITE_ACCESS_PASSWORD": "pa:ss"})

    header = health._site_access_header("https://cliente.example/ruta")
    assert header == "Basic " + base64.b64encode(b"user:pa:ss").decode("ascii")
    # case-insensitive host
    assert health._site_access_header("https://CLIENTE.example/x") == header
    # scheme differs
    assert health._site_access_header("http://cliente.example/") is None
    # lookalike / other host
    assert health._site_access_header("https://cliente.example.evil.test/") is None
    assert health._site_access_header("https://otro.example/") is None


def _start_http_server(handler_cls):
    """Start a local ThreadingHTTPServer and return (server, base_url, thread)."""
    import threading
    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}", thread


def test_fetch_sends_site_access_header_only_when_configured(monkeypatch):
    from http.server import BaseHTTPRequestHandler

    expected = "Basic " + base64.b64encode(b"user:secret").decode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Authorization") == expected:
                body = b"ok"
                self.send_response(200)
            else:
                body = b"nope"
                self.send_response(401)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # silence test output
            pass

    server, base_url, thread = _start_http_server(Handler)
    try:
        # keys set -> header sent -> 200
        _patch_site_access(monkeypatch, site_url=base_url,
                           env={"BL_SITE_ACCESS_USER": "user", "BL_SITE_ACCESS_PASSWORD": "secret"})
        res = health._fetch(base_url + "/")
        assert res["status"] == 200
        assert res["body"] == "ok"

        # keys unset -> no header -> 401
        _patch_site_access(monkeypatch, site_url=base_url, env={})
        res2 = health._fetch(base_url + "/")
        assert res2["status"] == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_fetch_drops_authorization_on_cross_host_redirect(monkeypatch):
    from http.server import BaseHTTPRequestHandler

    seen = {"auth": "SENTINEL"}

    class TargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen["auth"] = self.headers.get("Authorization")
            body = b"target"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    target_server, target_url, target_thread = _start_http_server(TargetHandler)
    try:
        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/go":
                    self.send_response(302)
                    self.send_header("Location", target_url + "/landed")
                    self.end_headers()
                else:
                    body = b"other"
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        first_server, first_url, first_thread = _start_http_server(RedirectHandler)
        try:
            _patch_site_access(monkeypatch, site_url=first_url,
                               env={"BL_SITE_ACCESS_USER": "user", "BL_SITE_ACCESS_PASSWORD": "secret"})
            res = health._fetch(first_url + "/go")
            assert res["status"] == 200
            assert res["body"] == "target"
            assert seen["auth"] is None
        finally:
            first_server.shutdown()
            first_server.server_close()
            first_thread.join(timeout=5)
    finally:
        target_server.shutdown()
        target_server.server_close()
        target_thread.join(timeout=5)


def test_a_translation_is_probed_at_the_url_the_site_gives_it(monkeypatch):
    # bl-site-package 1.36.2+: translations live under their language prefix; a post
    # whose language is not live has url None and no page to probe.
    posts = {"posts": [
        {"id": 1, "slug": "post-vivo", "status": "published", "url": "/blog/post-vivo"},
        {"id": 3, "slug": "post-vivo", "lang": "en", "status": "published", "url": "/en/blog/post-vivo"},
        {"id": 4, "slug": "post-vivo", "lang": "de", "status": "published", "url": None},
    ]}
    monkeypatch.setitem(globals(), "POSTS", posts)
    seen = []
    fetch = make_fetcher(overrides={SITE + "/blog/post-vivo": {"status": 200}})

    def _recording(url, method="GET"):
        seen.append(url)
        return fetch(url, method)

    monkeypatch.setattr(health, "_fetch", _recording)
    result = health._run_check(SITE, "tok")
    assert result["publish_drift"] == []
    assert SITE + "/en/blog/post-vivo" in seen
    assert not any(u.endswith("/de/blog/post-vivo") for u in seen)


def test_a_translation_missing_at_its_url_is_drift(monkeypatch):
    posts = {"posts": [{"id": 3, "slug": "post-vivo", "lang": "en", "status": "published", "url": "/en/blog/post-vivo"}]}
    monkeypatch.setitem(globals(), "POSTS", posts)
    result = run(monkeypatch, overrides={SITE + "/en/blog/post-vivo": {"status": 404}})
    assert [d["path"] for d in result["publish_drift"]] == ["/en/blog/post-vivo"]


@pytest.mark.parametrize("url", [
    "@evil.example/x", "//evil.example/blog/x", "https://evil.example/blog/x",
    "/contacto", "/blog/a b", "/blog/x@evil.example", "/../blog/x", 42,
    "/blog/..", "/blog/.", "/en/blog/../contacto", "/blog/%2e%2e", "/blog/%2e%2e/contacto",
])
def test_a_url_that_is_not_a_post_path_falls_back_to_blog_slug(url):
    # The url is appended to the site's own address: it must never change the host or
    # answer a post probe with a fixed route's status.
    assert health._post_path({"slug": "post-vivo", "url": url}) == "/blog/post-vivo"


def test_post_path_shapes():
    assert health._post_path({"slug": "s", "url": "/en/blog/s"}) == "/en/blog/s"
    assert health._post_path({"slug": "s", "url": "/pt-BR/blog/s/"}) == "/pt-BR/blog/s/"
    assert health._post_path({"slug": "s", "url": None}) is None
    assert health._post_path({"slug": "s"}) == "/blog/s"
