"""Website Maintenance on WordPress: ``bl_site_health action="check"``, checks only.

What these pin, in order of blast radius:

1. It reads and never writes: no request but GET/HEAD reaches the site, the Application
   Password goes on REST calls only, and public pages are fetched without it.
2. A broken sign-in is named by its cause (header stripped, password revoked, passwords
   disabled), and a revoked password does not also blind the uptime and link checks.
3. Each generic check: uptime, TLS (fake clock and certificate), sitemap, noindex, broken
   internal links in recent posts, JSON-LD, the software inventory the user may see.
4. Publish drift: an agent post seen live and then gone is reported once, by reason.
5. Through the tool: the platform branch, the shared history and the monthly report_due,
   and the bl-site path untouched.

Never the network: REST goes to ``FakeWP``, public pages to ``FakePages``.
"""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from tools import bl_site_health_tool as health
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_health as wph

SITE = "https://tienda.example"
NOW = datetime(2026, 12, 13, 5, 40, tzinfo=UTC)
INDEX = {"name": "Tienda", "home": SITE, "namespaces": ["wp/v2"]}
ADMIN = {"id": 1, "roles": ["administrator"],
         "capabilities": {"edit_posts": True, "activate_plugins": True, "switch_themes": True}}
JSONLD = '<script type="application/ld+json">{"@type": "BlogPosting"}</script>'


def post(pid, slug, *, body="<p>texto</p>", agent=False, status="publish"):
    raw = (wp.AGENT_MARKER + "\n" if agent else "") + body
    return {"id": pid, "link": f"{SITE}/{slug}/", "status": status, "title": {"raw": slug.title()},
            "content": {"raw": raw, "rendered": body}}


class FakeWP:
    """A WordPress REST API answering from ``routes`` {(METHOD, route): answer}; records requests."""

    def __init__(self, routes=None, *, posts=(), all_posts=None):
        self.posts = list(posts)
        self.all_posts = list(posts) if all_posts is None else list(all_posts)
        self.routes = {
            ("GET", "/"): INDEX,
            ("GET", "/wp/v2/users/me"): ADMIN,
            ("GET", "/wp/v2/posts"): self._posts,
            ("GET", "/wp/v2/plugins"): [
                {"plugin": "akismet/akismet", "name": "Akismet", "version": "5.3", "status": "active"},
                {"plugin": "hello/hello", "name": "Hello Dolly", "version": "1.7", "status": "inactive"},
            ],
            ("GET", "/wp/v2/themes"): [
                {"stylesheet": "astra", "name": {"rendered": "Astra"}, "version": "4.8", "status": "active"},
                {"stylesheet": "twentytwenty", "name": {"rendered": "Twenty Twenty"}, "version": "2.7",
                 "status": "inactive"},
            ],
            **(routes or {}),
        }
        self.calls = []

    def _posts(self, request):
        return self.all_posts if "trash" in request["query"].get("status", "") else self.posts

    def __call__(self, method, url, headers, body):
        parsed = urlparse(url)
        route = parsed.path.removeprefix("/wp-json") or "/"
        request = {"method": method, "route": route, "query": {k: v[0] for k, v in parse_qs(parsed.query).items()},
                   "headers": headers}
        self.calls.append(request)
        answer = self.routes.get((method, route), (404, {"code": "rest_no_route", "message": "No route"}))
        if callable(answer):
            answer = answer(request)
        status, value = answer if isinstance(answer, tuple) else (200, answer)
        return status, {"X-WP-TotalPages": "1"}, json.dumps(value).encode()


ROBOTS = f"User-agent: *\nDisallow: /wp-admin/\nSitemap: {SITE}/sitemap_index.xml\n"
SITEMAP = "<?xml version='1.0'?><sitemapindex><sitemap><loc>a</loc></sitemap><sitemap><loc>b</loc></sitemap></sitemapindex>"
HOME = '<html><head><meta name="generator" content="WordPress 6.7.1"></head><body>Hola</body></html>'


class FakePages:
    """Public pages by URL: ``{url: body | (status, body[, headers[, ms]])}``; 404 otherwise."""

    def __init__(self, pages=None):
        self.pages = {SITE + "/": HOME, SITE + "/robots.txt": ROBOTS, SITE + "/sitemap_index.xml": SITEMAP,
                      **(pages or {})}
        self.calls = []

    def __call__(self, url, method="GET"):
        self.calls.append((method, url))
        page = self.pages.get(url, (404, ""))
        if isinstance(page, str):
            page = (200, page)
        status, body = page[0], page[1]
        headers = {k.lower(): v for k, v in (page[2] if len(page) > 2 else {}).items()}
        ms = page[3] if len(page) > 3 else 120
        return {"url": url, "status": status, "ms": ms, "bytes": len(body), "headers": headers, "body": body}


def resolver(table=None):
    """A getaddrinfo stand-in: every host is public (93.184.216.34) unless ``table`` says otherwise."""
    def resolve(host, port):
        ip = (table or {}).get(host, "93.184.216.34")
        return [(2, 1, 6, "", (ip, port or 443))]
    return resolve


PUBLIC = resolver()


def good_cert(_host, _port):
    return {"notAfter": "Feb 11 12:00:00 2027 GMT"}


def check(fake, pages=None, history=None, get_cert=good_cert):
    site = wp.WordPressSite(SITE, "agentes", "abcd efgh", fake)
    return wph.run_check(site, {} if history is None else history, fetch=pages or FakePages(),
                         get_cert=get_cert, now=NOW, resolve=PUBLIC)


def recent(*extra):
    return [post(1, "uno", body=f'<p>Ver <a href="{SITE}/dos/">dos</a></p>'), *extra]


def pages_for(posts, **extra):
    return FakePages({p["link"]: f"<html>{JSONLD}{p['content']['rendered']}</html>" for p in posts} | extra)


# ── 1. reads only; credentials on REST calls only ───────────────────────────

def test_a_healthy_site_reports_nothing_wrong():
    posts = recent(post(2, "dos", agent=True))
    report = check(FakeWP(posts=posts), pages_for(posts))
    assert report["availability"] == {"all_up": True, "checked": 3, "down": []}
    assert report["tls"] == {"host": "tienda.example", "expires": "2027-02-11", "days_remaining": 60}
    assert report["sitemap"]["found"] and report["sitemap"]["named_in_robots_txt"]
    assert report["sitemap"]["entries"] == 2
    assert report["home_noindex"] == {"noindex": False, "source": None}
    assert report["rest_api"]["authenticated"] and report["rest_api"]["problem"] is None
    assert report["broken_links"] == [] and report["links_checked"] == 1
    assert report["structured_data"]["posts_without_jsonld"] == []
    assert report["publish_drift"] == []
    assert report["software"]["core_version_public"] == "6.7.1"


def test_the_check_never_writes_and_sends_the_password_to_rest_only():
    fake, pages = FakeWP(posts=recent()), pages_for(recent())
    check(fake, pages)
    assert {c["method"] for c in fake.calls} == {"GET"}
    assert all(c["headers"]["Authorization"].startswith("Basic ") for c in fake.calls)
    assert {method for method, _url in pages.calls} <= {"GET", "HEAD"}


def test_public_pages_are_fetched_without_credentials():
    seen = []

    def transport(method, url, headers, body):
        seen.append(headers)
        return 200, {"Content-Type": "text/html"}, b"<html></html>"

    res = wph.make_fetch(transport, resolve=PUBLIC)(SITE + "/", "GET")
    assert res["status"] == 200 and "Authorization" not in seen[0]


def test_a_host_that_does_not_answer_is_down_not_a_crash():
    ticks = iter([10.0, 10.25])

    def transport(method, url, headers, body):
        raise OSError("connection refused")

    res = wph.make_fetch(transport, clock=lambda: next(ticks), resolve=PUBLIC)(SITE + "/", "GET")
    assert res["status"] == 0 and res["ms"] == 250 and "refused" in res["error"]


# ── 1b. never a private address (SSRF) ─────────────────────────────────────

def redirecting(to, seen):
    def transport(method, url, headers, body):
        seen.append(url)
        if url == SITE + "/":
            return 301, {"Location": to}, b""
        return 200, {}, b"<html>dentro</html>"
    return transport


@pytest.mark.parametrize("target", ["http://127.0.0.1/admin", "https://127.0.0.1/admin", "https://[::1]/",
                                    "https://169.254.169.254/latest/meta-data/",
                                    "https://metadata.google.internal/", "https://user:pw@tienda.example/"])
def test_a_redirect_to_a_private_or_odd_target_is_never_followed(target):
    seen = []
    res = wph.make_fetch(redirecting(target, seen), resolve=PUBLIC, site_url=SITE)(SITE + "/", "GET")
    assert res["status"] == 0 and res["error"].startswith("blocked")
    assert seen == [SITE + "/"], "the blocked hop is never requested"


def test_a_redirect_to_a_public_https_page_is_followed_and_capped():
    seen = []
    res = wph.make_fetch(redirecting(SITE + "/inicio/", seen), resolve=PUBLIC, site_url=SITE)(SITE + "/", "GET")
    assert res["status"] == 200 and seen == [SITE + "/", SITE + "/inicio/"]

    def loop(method, url, headers, body):
        seen.append(url)
        return 302, {"Location": url}, b""

    looped = wph.make_fetch(loop, resolve=PUBLIC, site_url=SITE)(SITE + "/", "GET")
    assert looped["status"] == 0 and "redirects" in looped["error"]


@pytest.mark.parametrize("ip", ["10.0.0.7", "127.0.0.1", "169.254.169.254", "::1"])
def test_a_host_resolving_to_a_private_address_is_never_requested(ip):
    def transport(*_a):
        pytest.fail("requested a private address")

    fetch = wph.make_fetch(transport, resolve=resolver({"interna.example": ip}), site_url=SITE)
    res = fetch("https://interna.example/sitemap.xml", "GET")
    assert res == {**res, "status": 0, "error": wph.BLOCKED_PRIVATE}


def test_a_site_resolving_privately_gets_no_rest_call_and_no_tls_probe():
    fake = FakeWP()
    site = wp.WordPressSite(SITE, "agentes", "abcd efgh", fake)
    report = wph.run_check(site, {}, get_cert=lambda h, p: pytest.fail("TLS probe"), now=NOW,
                           resolve=resolver({"tienda.example": "10.1.2.3"}),
                           fetch=wph.make_fetch(lambda *a: pytest.fail("fetched"), site_url=SITE,
                                                resolve=resolver({"tienda.example": "10.1.2.3"})))
    assert fake.calls == []
    assert report["rest_api"]["detail"] == wph.BLOCKED_PRIVATE
    assert report["tls"]["error"] == wph.BLOCKED_PRIVATE
    assert report["availability"]["down"][0]["error"] == wph.BLOCKED_PRIVATE


def test_plain_http_only_for_an_http_site_own_host():
    assert wph.block_reason("http://tienda.example/x", SITE, PUBLIC) == "blocked: scheme http"
    assert wph.block_reason("http://tienda.example/x", "http://tienda.example", PUBLIC) is None
    assert wph.block_reason("http://otra.example/x", "http://tienda.example", PUBLIC) == "blocked: scheme http"


def test_a_down_home_page_is_an_outage():
    report = check(FakeWP(), FakePages({SITE + "/": (503, "caído")}))
    assert not report["availability"]["all_up"]
    assert report["availability"]["down"][0]["status"] == 503


def test_a_slow_page_is_reported_against_the_fixed_budget():
    report = check(FakeWP(), FakePages({SITE + "/": (200, HOME, {}, 3100)}))
    assert [p["url"] for p in report["slow_pages"]] == [SITE + "/"]


# ── 2. the REST sign-in ─────────────────────────────────────────────────────

@pytest.mark.parametrize("code, problem", [
    ("rest_not_logged_in", "authorization_header_stripped"),
    ("incorrect_password", "application_password_rejected"),
    ("application_passwords_disabled", "application_passwords_disabled"),
    ("something_else", "authentication_failed"),
])
def test_a_failed_sign_in_names_its_cause(code, problem):
    fake = FakeWP({("GET", "/wp/v2/users/me"): (401, {"code": code, "message": "no"})})
    report = check(fake)
    assert report["rest_api"]["problem"] == problem
    assert report["publish_drift"] is None, "drift needs the raw bodies only a sign-in reads"
    assert report["software"]["plugins"]["visible"] is False
    assert not [c for c in fake.calls if c["route"] in ("/wp/v2/plugins", "/wp/v2/themes")]


def test_a_failed_sign_in_still_checks_the_recent_posts_as_a_visitor():
    fake = FakeWP({("GET", "/wp/v2/users/me"): (401, {"code": "incorrect_password", "message": "no"})})
    posts = recent()
    public = json.dumps(posts)
    url = f"{SITE}/wp-json/wp/v2/posts?status=publish&per_page=5&orderby=date&order=desc&_fields=id%2Clink%2Cstatus%2Ctitle%2Ccontent"
    report = check(fake, pages_for(posts, **{url: public}))
    assert report["recent_posts"] == {"checked": 1, "error": None}
    assert report["broken_links"][0]["url"] == f"{SITE}/dos/"


def test_a_site_without_the_rest_api_is_named_and_the_home_page_still_checked():
    fake = FakeWP({("GET", "/"): (404, {"code": "rest_no_route", "message": "no"})})
    report = check(fake)
    assert report["rest_api"]["problem"] == "rest_api_unreachable"
    assert report["availability"]["checked"] == 1


# ── 3. the generic checks ───────────────────────────────────────────────────

def test_a_certificate_close_to_expiry_and_one_that_cannot_be_read():
    soon = check(FakeWP(), get_cert=lambda h, p: {"notAfter": "Dec 20 00:00:00 2026 GMT"})["tls"]
    assert soon["days_remaining"] == 6 < wph.TLS_WARN_DAYS

    def broken(_host, _port):
        raise OSError("certificate verify failed")

    assert "verify failed" in check(FakeWP(), get_cert=broken)["tls"]["error"]


def test_the_sitemap_falls_back_to_core_and_ignores_another_host():
    pages = FakePages({SITE + "/robots.txt": "Sitemap: https://otro.example/sitemap.xml\n",
                       SITE + "/sitemap_index.xml": (404, ""),
                       SITE + "/wp-sitemap.xml": "<sitemapindex><sitemap><loc>x</loc></sitemap></sitemapindex>"})
    report = check(FakeWP(), pages)
    assert report["sitemap"]["url"] == SITE + "/wp-sitemap.xml"
    assert not report["sitemap"]["named_in_robots_txt"]
    assert ("GET", "https://otro.example/sitemap.xml") not in pages.calls


def test_no_sitemap_lists_what_was_tried():
    pages = FakePages({SITE + "/robots.txt": (404, ""), SITE + "/sitemap_index.xml": (404, "")})
    sitemap = check(FakeWP(), pages)["sitemap"]
    assert not sitemap["found"]
    assert [t["url"] for t in sitemap["tried"]] == [SITE + p for p in wph.SITEMAP_CANDIDATES]


@pytest.mark.parametrize("home, source", [
    ("<html><head><meta name='robots' content='noindex, nofollow' /></head></html>", "meta_robots"),
    ((200, HOME, {"X-Robots-Tag": "noindex"}), "x-robots-tag"),
])
def test_noindex_on_the_home_page(home, source):
    pages = FakePages({SITE + "/": home})
    assert check(FakeWP(), pages)["home_noindex"] == {"noindex": True, "source": source}


def test_broken_internal_links_only_from_post_bodies():
    body = (f'<a href="{SITE}/existe/">a</a> <a href="/roto/">b</a> <a href="https://fuera.example/x">c</a>'
            f' <a href="{SITE}/wp-admin/">d</a> <a href="#faq">e</a> <a href="mailto:a@b.es">f</a>'
            f' <a href="{SITE}/sin-head/">g</a>')
    posts = [post(7, "guia", body=body, agent=True)]
    pages = pages_for(posts, **{f"{SITE}/existe/": "ok", f"{SITE}/sin-head/": "ok"})
    real = pages.__call__

    def refuses_head(url, method="GET"):
        if url.endswith("/sin-head/") and method == "HEAD":
            pages.calls.append((method, url))
            return {"url": url, "status": 405, "ms": 1, "bytes": 0, "headers": {}, "body": ""}
        return real(url, method)

    report = check(FakeWP(posts=posts), refuses_head)
    assert report["broken_links"] == [{"url": f"{SITE}/roto/", "status": 404,
                                       "found_on": [f"{SITE}/guia/"], "in_agent_post": True}]
    assert report["links_checked"] == 3
    assert not [u for _m, u in pages.calls if "fuera.example" in u or "wp-admin" in u]


def test_the_link_sweep_is_capped(monkeypatch):
    monkeypatch.setattr(wph, "LINK_CHECK_CAP", 2)
    body = " ".join(f'<a href="/p{i}/">x</a>' for i in range(5))
    posts = [post(1, "lista", body=body)]
    report = check(FakeWP(posts=posts), pages_for(posts))
    assert report["link_check_capped"] and len(report["broken_links"]) == 2


def test_posts_without_json_ld_or_with_a_broken_block():
    posts = [post(1, "sin"), post(2, "roto")]
    pages = FakePages({f"{SITE}/sin/": "<html>nada</html>",
                       f"{SITE}/roto/": '<script type="application/ld+json">{no json</script>'})
    data = check(FakeWP(posts=posts), pages)["structured_data"]
    assert data["posts_checked"] == 2
    assert data["posts_without_jsonld"] == [f"{SITE}/sin/", f"{SITE}/roto/"]
    assert data["invalid_blocks"] == [{"url": f"{SITE}/roto/", "invalid_blocks": 1}]


def test_the_software_inventory_is_what_the_user_may_see():
    software = check(FakeWP())["software"]
    assert software["plugins"]["active"] == [{"name": "Akismet", "version": "5.3", "plugin": "akismet/akismet"}]
    assert [p["name"] for p in software["plugins"]["inactive"]] == ["Hello Dolly"]
    assert software["themes"]["active"] == {"name": "Astra", "version": "4.8", "status": "active"}
    assert software["updates_visible_via_rest"] is False


def test_an_editor_sees_no_plugins_and_none_are_requested():
    editor = {"id": 2, "roles": ["editor"], "capabilities": {"edit_posts": True}}
    fake = FakeWP({("GET", "/wp/v2/users/me"): editor})
    software = check(fake)["software"]
    assert software["plugins"]["visible"] is False and "activate_plugins" in software["plugins"]["reason"]
    assert software["themes"]["visible"] is False
    assert not [c for c in fake.calls if c["route"] in ("/wp/v2/plugins", "/wp/v2/themes")]


# ── 4. publish drift ────────────────────────────────────────────────────────

def test_an_agent_post_that_leaves_the_site_is_reported_once():
    history = {}
    ours, owners = post(5, "nuestro", agent=True), post(6, "suyo")
    check(FakeWP(posts=[ours, owners]), pages_for([ours, owners]), history)
    assert set(history[wph.LIVE_LEDGER]) == {"5"}, "only agent posts, and only once seen live"

    gone = {**ours, "status": "draft"}
    report = check(FakeWP(posts=[owners], all_posts=[gone, owners]), pages_for([owners]), history)
    assert report["publish_drift"] == [{"id": 5, "title": "Nuestro", "url": f"{SITE}/nuestro/",
                                        "status": "draft", "reason": "unpublished"}]
    again = check(FakeWP(posts=[owners], all_posts=[gone, owners]), pages_for([owners]), history)
    assert again["publish_drift"] == []


@pytest.mark.parametrize("now, reason", [(None, "deleted"), ("trash", "trashed")])
def test_a_deleted_or_trashed_agent_post_is_drift(now, reason):
    history = {}
    ours = post(5, "nuestro", agent=True)
    check(FakeWP(posts=[ours]), pages_for([ours]), history)
    after = [] if now is None else [{**ours, "status": now}]
    report = check(FakeWP(posts=[], all_posts=after), FakePages(), history)
    assert report["publish_drift"][0]["reason"] == reason


def test_a_published_agent_post_that_stops_answering_is_reported_every_run():
    history = {}
    ours = post(5, "nuestro", agent=True)
    check(FakeWP(posts=[ours]), pages_for([ours]), history)
    for _ in range(2):
        report = check(FakeWP(posts=[ours]), FakePages({ours["link"]: (404, "")}), history)
        assert report["publish_drift"][0]["reason"] == "not_answering"
        assert report["publish_drift"][0]["http_status"] == 404


def test_an_older_agent_post_on_a_host_refusing_head_still_counts_as_live(monkeypatch):
    """Drift probes past the recent posts use HEAD, then GET when HEAD is refused, and are capped."""
    monkeypatch.setattr(wph, "RECENT_POSTS", 0)
    monkeypatch.setattr(wph, "DRIFT_PROBE_CAP", 1)
    history = {}
    old, older = post(3, "viejo", agent=True), post(2, "mas-viejo", agent=True)
    pages = FakePages({old["link"]: "ok", older["link"]: "ok"})
    real = pages.__call__

    def refuses_head(url, method="GET"):
        if method == "HEAD":
            return {"url": url, "status": 405, "ms": 1, "bytes": 0, "headers": {}, "body": ""}
        return real(url, method)

    check(FakeWP(posts=[], all_posts=[old, older]), refuses_head, history)
    assert set(history[wph.LIVE_LEDGER]) == {"3"}, "one probe allowed; the other waits for a later run"


def test_a_www_home_is_the_same_site():
    """BL_SITE_URL without www and WordPress's home with it: the posts are still checked."""
    www = "https://www.tienda.example"
    posts = [{**post(1, "uno"), "link": f"{www}/uno/"}, {**post(2, "dos", agent=True), "link": f"{www}/dos/"}]
    pages = FakePages({p["link"]: f"<html>{JSONLD}</html>" for p in posts})
    report = check(FakeWP(posts=posts), pages, history := {})
    assert report["availability"]["checked"] == 3
    assert set(history[wph.LIVE_LEDGER]) == {"2"}


def test_a_draft_mode_post_never_live_is_not_drift():
    history = {}
    draft = post(5, "borrador", agent=True, status="draft")
    report = check(FakeWP(posts=[], all_posts=[draft]), FakePages(), history)
    assert report["publish_drift"] == [] and history[wph.LIVE_LEDGER] == {}


# ── 5. through the tool ─────────────────────────────────────────────────────

@pytest.fixture
def wp_profile(tmp_path, monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    monkeypatch.setattr(health, "_history_path", lambda: tmp_path / "history.json")
    monkeypatch.setattr(health, "_get_site_credentials", lambda: pytest.fail("bl-site credentials read"))
    fake, posts = FakeWP(posts=recent()), recent()
    real = wp.site_from_profile
    monkeypatch.setattr(health.wp_adapter, "site_from_profile", lambda: real(transport=fake))
    monkeypatch.setattr(wph, "make_fetch", lambda **_kw: pages_for(posts))
    monkeypatch.setattr(wph, "peer_cert", good_cert)
    monkeypatch.setattr(wph, "resolve_host", PUBLIC)
    return values


def test_the_tool_runs_the_wordpress_check_with_history_and_report_due(wp_profile):
    first = json.loads(health.bl_site_health(action="check"))
    assert first["platform"] == "wordpress" and first["report_due"] is True
    assert first["history"]["runs_recorded"] == 1 and first["history"]["uptime_pct"] == 100.0
    stamped = json.loads(health.bl_site_health(action="record_report", period=first["report_period"]))
    assert stamped["already_recorded"] is False
    assert json.loads(health.bl_site_health(action="check"))["report_due"] is False
    assert json.loads(health.bl_site_health(action="history"))["rollup"]["runs_recorded"] == 2


def test_a_wordpress_profile_missing_its_password_is_a_tool_error(wp_profile):
    wp_profile.pop("WP_APP_PASSWORD")
    error = json.loads(health.bl_site_health(action="check"))["error"]
    assert "WP_APP_PASSWORD" in error


def test_a_bl_site_profile_never_reaches_the_wordpress_check(monkeypatch, tmp_path):
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: None)
    monkeypatch.setattr(health, "_history_path", lambda: tmp_path / "history.json")
    monkeypatch.setattr(wph, "run_check", lambda *a, **k: pytest.fail("wordpress check on a bl-site profile"))
    monkeypatch.setattr(health, "_get_site_credentials", lambda: (None, None))
    assert "BL_SITE_PANEL_PASSWORD" in json.loads(health.bl_site_health(action="check"))["error"]
