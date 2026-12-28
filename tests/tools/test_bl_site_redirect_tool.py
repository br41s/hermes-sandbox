"""Behaviour tests for the redirect discovery/write tool.

Two things matter here: `find_target` must only ever trust structured data
(never guess from prose, the way `judge_by_text` is allowed to when
*confirming* a known candidate), and `propose`/`publish` must pass the site's
own validation through readably rather than swallowing it as an opaque HTTP
error.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest


@pytest.fixture
def as_tool():
    from tools.bl_site_product_tool import _AS_TOOL

    token = _AS_TOOL.set(True)
    yield
    _AS_TOOL.reset(token)


@pytest.fixture(autouse=True)
def _dispatched_as_tool(as_tool):
    yield


from tools import bl_site_redirect_tool as mod

SITE = "https://cliente.example"


@pytest.fixture(autouse=True)
def _credentials(monkeypatch):
    monkeypatch.setattr(mod, "_get_site_credentials", lambda: (SITE, "panel-pw"))
    monkeypatch.setattr(mod, "_get_jwt", lambda _u, _p: "jwt-token")


def wire_routes(monkeypatch, routes, capture=None):
    """Answer each request by the first route fragment its URL contains."""

    def _request(method, url, token, body=None):
        if capture is not None:
            capture.append((method, url, body))
        for fragment, response in routes.items():
            if fragment in url:
                return response
        raise AssertionError(f"unexpected request to {url}")

    monkeypatch.setattr(mod, "_request", _request)


def test_reports_a_profile_without_a_site(monkeypatch):
    monkeypatch.setattr(mod, "_get_site_credentials", lambda: (None, None))
    assert "BL_SITE_URL" in mod.bl_site_redirect(action="list")


def test_refuses_to_run_from_a_script():
    from tools.bl_site_product_tool import _AS_TOOL

    token = _AS_TOOL.set(False)
    try:
        out = mod.bl_site_redirect(action="list")
    finally:
        _AS_TOOL.reset(token)
    assert "no desde un script" in out


def test_works_when_dispatched_as_a_tool(monkeypatch):
    import types

    from tools.registry import registry

    mod.register(types.SimpleNamespace(register_tool=registry.register))

    seen = {}

    def fake(**_k):
        seen["ran"] = True
        return "ok"

    monkeypatch.setattr(mod, "bl_site_redirect", fake)
    entry = registry.get_entry("bl_site_redirect")
    entry.handler({"action": "list"})
    assert seen.get("ran") is True


def test_unknown_action():
    out = mod.bl_site_redirect(action="wat")
    assert "Acción desconocida" in out


# --- find_target: discovery is structured-data-only ------------------------


def test_find_target_requires_old_path():
    assert "old_path" in mod.bl_site_redirect(action="find_target")


def test_no_archive_snapshot_is_a_clean_not_found(monkeypatch):
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: None)

    out = json.loads(mod.bl_site_redirect(action="find_target", old_path="/productos/viejo.html"))
    assert out["found"] is False
    assert "archivada" in out["reason"]


def test_snapshot_fetch_failure_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: "https://web.archive.org/web/x")

    def boom(_url):
        raise TimeoutError("timed out")

    monkeypatch.setattr(mod, "_fetch_snapshot", boom)
    out = json.loads(mod.bl_site_redirect(action="find_target", old_path="/productos/viejo.html"))
    assert out["found"] is False
    assert "no se pudo leer" in out["reason"]


def test_snapshot_with_no_structured_identifiers_is_not_found(monkeypatch):
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: "https://web.archive.org/web/x")
    monkeypatch.setattr(mod, "_fetch_snapshot", lambda _url: "<html><body>sin datos</body></html>")

    out = json.loads(mod.bl_site_redirect(action="find_target", old_path="/productos/viejo.html"))
    assert out["found"] is False
    assert "estructurados" in out["reason"]


def test_snapshot_with_no_structured_identifiers_never_queries_the_catalogue(monkeypatch):
    # A dead CONTENT page (a blog post, say) has no gtin/mpn to search on at
    # all — this must not make an unnecessary API call, let alone a wrong one.
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: "https://web.archive.org/web/x")
    monkeypatch.setattr(mod, "_fetch_snapshot", lambda _url: "<html><body>un artículo</body></html>")

    def unexpected(*_a, **_k):
        raise AssertionError("should not call the catalogue lookup")

    monkeypatch.setattr(mod, "_request", unexpected)
    mod.bl_site_redirect(action="find_target", old_path="/blog/viejo-post")


def _archived_html(**fields):
    parts = ", ".join(f'"{k}": "{v}"' for k, v in fields.items())
    return (
        '<html><body><script type="application/ld+json">'
        f'{{"@type": "Product", {parts}}}'
        "</script></body></html>"
    )


def test_finds_the_live_product_by_gtin(monkeypatch):
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: "https://web.archive.org/web/x")
    monkeypatch.setattr(
        mod, "_fetch_snapshot", lambda _url: _archived_html(gtin13="50043859629256")
    )
    calls = []
    wire_routes(monkeypatch, {"/api/products": {"products": [{"sku": "100", "slug": "destructora-100"}]}}, calls)

    out = json.loads(mod.bl_site_redirect(action="find_target", old_path="/productos/viejo.html"))
    assert out["found"] is True
    assert out["new_path"] == "/productos/destructora-100.html"
    assert out["match_tier"] == "gtin"
    assert out["evidence"] == {"gtin": "50043859629256"}
    assert out["sku"] == "100"
    assert any("gtin=50043859629256" in url for _m, url, _b in calls)


def test_finds_the_live_product_by_mpn_when_no_gtin(monkeypatch):
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: "https://web.archive.org/web/x")
    monkeypatch.setattr(mod, "_fetch_snapshot", lambda _url: _archived_html(mpn="4691001"))
    wire_routes(monkeypatch, {"/api/products": {"products": [{"sku": "100", "slug": "destructora-100"}]}})

    out = json.loads(mod.bl_site_redirect(action="find_target", old_path="/productos/viejo.html"))
    assert out["match_tier"] == "mpn"
    assert out["evidence"] == {"mpn": "4691001"}


def test_an_identifier_with_no_current_match_is_not_found(monkeypatch):
    # The product existed once but is gone from the catalogue entirely —
    # different from "never had an identifier to check" and worth saying so.
    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: "https://web.archive.org/web/x")
    monkeypatch.setattr(
        mod, "_fetch_snapshot", lambda _url: _archived_html(gtin13="50043859629256")
    )
    wire_routes(monkeypatch, {"/api/products": {"products": []}})

    out = json.loads(mod.bl_site_redirect(action="find_target", old_path="/productos/viejo.html"))
    assert out["found"] is False
    assert "ningún producto vivo" in out["reason"]


# --- propose / publish / list / remove --------------------------------------


def test_propose_requires_both_paths():
    assert "old_path" in mod.bl_site_redirect(action="propose", new_path="/x")
    assert "old_path" in mod.bl_site_redirect(action="propose", old_path="/x")


def test_propose_sends_tier_and_evidence_verbatim(monkeypatch):
    calls = []
    wire_routes(monkeypatch, {"/api/redirects": {"success": True, "id": 7, "status": "pending"}}, calls)

    mod.bl_site_redirect(
        action="propose",
        old_path="/muerta",
        new_path="/productos/destructora-100.html",
        match_tier="gtin",
        evidence={"gtin": "50043859629256"},
    )

    method, _url, body = calls[0]
    assert method == "POST"
    assert body == {
        "old_path": "/muerta",
        "new_path": "/productos/destructora-100.html",
        "match_tier": "gtin",
        "evidence": {"gtin": "50043859629256"},
    }


def test_propose_omits_tier_and_evidence_when_not_given(monkeypatch):
    calls = []
    wire_routes(monkeypatch, {"/api/redirects": {"success": True}}, calls)

    mod.bl_site_redirect(action="propose", old_path="/muerta", new_path="/destino")

    _method, _url, body = calls[0]
    assert "match_tier" not in body
    assert "evidence" not in body


def test_propose_surfaces_the_sites_blockers_readably(monkeypatch):
    import urllib.error

    def refuse(*_a, **_k):
        raise urllib.error.HTTPError(
            f"{SITE}/api/redirects", 422, "Unprocessable",
            {}, __import__("io").BytesIO(
                json.dumps({"blockers": ["new_path no resuelve en el sitio construido ahora mismo"]}).encode()
            ),
        )

    monkeypatch.setattr(mod.urllib.request, "urlopen", refuse)
    out = mod.bl_site_redirect(action="propose", old_path="/a", new_path="/b")
    assert "no pasa la validación" in out
    assert "no resuelve" in out


def test_publish_requires_redirect_id():
    assert "redirect_id" in mod.bl_site_redirect(action="publish")


def _listing(tier, redirect_id=7):
    """The site's GET /api/redirects, carrying one row at the given tier.

    Route order matters: the publish POST's URL also contains
    "/api/redirects", so the more specific fragment has to come first.
    """
    return {
        f"/{redirect_id}/publish": {"success": True, "status": "live"},
        "/api/redirects": {
            "redirects": [
                {
                    "id": redirect_id,
                    "old_path": "/muerta",
                    "new_path": "/productos/destructora-100.html",
                    "match_tier": tier,
                    "status": "pending",
                }
            ]
        },
    }


def test_publish_posts_to_the_right_endpoint(monkeypatch):
    calls = []
    wire_routes(monkeypatch, _listing("gtin"), calls)

    out = json.loads(mod.bl_site_redirect(action="publish", redirect_id=7))
    assert out["status"] == "live"
    method, url, _body = calls[-1]
    assert method == "POST"
    assert url.endswith("/api/redirects/7/publish")


# --- publish is gated on the tier the SITE stored --------------------------
#
# Until this gate existed, "identifier-tier only" was an instruction in the
# tool description and the agent prompt, enforced by neither side: this tool
# posted whatever id it was handed, and the site's POST /:id/publish re-checks
# only that new_path still resolves on disk. A 'human'-tier redirect — the one
# the docs say waits for a person — went live on one call.


def test_publish_refuses_a_redirect_the_site_did_not_verify(monkeypatch):
    calls = []
    wire_routes(monkeypatch, _listing("human"), calls)

    out = mod.bl_site_redirect(action="publish", redirect_id=7)

    assert "human" in out and "pending" in out
    assert not any(method == "POST" for method, _url, _body in calls), (
        "a refused publish must never reach the site"
    )


def test_publish_allows_both_identifier_tiers(monkeypatch):
    for tier in ("gtin", "mpn"):
        calls = []
        wire_routes(monkeypatch, _listing(tier), calls)

        out = json.loads(mod.bl_site_redirect(action="publish", redirect_id=7))

        assert out["status"] == "live", f"{tier} is self-verifying and may publish"
        assert calls[-1][0] == "POST"


def test_publish_reads_the_tier_from_the_site_not_from_the_caller(monkeypatch):
    """An agent that would publish a weak match would assert a strong tier.

    Passing match_tier='gtin' alongside a row the site stored as 'human' must
    change nothing — the argument is for `propose`, and the gate ignores it.
    """
    calls = []
    wire_routes(monkeypatch, _listing("human"), calls)

    out = mod.bl_site_redirect(action="publish", redirect_id=7, match_tier="gtin")

    assert "human" in out
    assert not any(method == "POST" for method, _url, _body in calls)


def test_publish_refuses_an_id_the_site_does_not_have(monkeypatch):
    calls = []
    wire_routes(monkeypatch, _listing("gtin", redirect_id=7), calls)

    out = mod.bl_site_redirect(action="publish", redirect_id=99)

    assert "99" in out
    assert not any(method == "POST" for method, _url, _body in calls)


def test_publish_fails_closed_when_the_tier_cannot_be_read(monkeypatch):
    """A refused publish leaves the row pending, which a person can fix. A
    wrong live 301 on a client's site is not recoverable that way."""
    def _request(method, url, token, body=None):
        if method == "GET":
            raise RuntimeError("No se pudo contactar el sitio")
        raise AssertionError("must not publish without reading the tier")

    monkeypatch.setattr(mod, "_request", _request)

    out = mod.bl_site_redirect(action="publish", redirect_id=7)
    assert "no se publica" in out.lower()


def test_publish_matches_the_row_across_id_types(monkeypatch):
    """The site returns JSON ids; callers pass whatever propose handed back.
    A str/int mismatch would fail closed on a legitimate publish."""
    calls = []
    routes = _listing("gtin")
    routes["/api/redirects"]["redirects"][0]["id"] = "7"
    wire_routes(monkeypatch, routes, calls)

    out = json.loads(mod.bl_site_redirect(action="publish", redirect_id=7))
    assert out["status"] == "live"


def test_publish_reads_the_tier_before_it_writes_anything(monkeypatch):
    """The ordering IS the guarantee.

    CLAUDE.md described redirects as auto-publishing "only on a checksum-
    verified barcode or manufacturer-reference match". That was a mechanical
    gate nowhere — not in this tool, and not in the site, whose
    POST /:id/publish re-checks only that new_path still resolves. It is real
    now, and it depends on the read happening first: a publish that POSTed
    before reading would be no gate at all.
    """
    calls = []
    wire_routes(monkeypatch, _listing("gtin"), calls)

    mod.bl_site_redirect(action="publish", redirect_id=7)

    methods = [method for method, _url, _body in calls]
    assert methods == ["GET", "POST"], (
        "the tier must be read from the site before the redirect goes live"
    )


def test_the_schema_reserves_publishing_for_identifier_tier_matches():
    """The only guard in this repo, and it is prose in a tool description.

    A trimmed description would remove it silently while the tool behaves
    identically, so assert the load-bearing words are still there.
    """
    description = mod.BL_SITE_REDIRECT_SCHEMA["description"]

    assert "'gtin' or 'mpn'" in description, (
        "the schema must name the tiers publishing is allowed for"
    )
    lowered = description.lower()
    assert "must stay proposed" in lowered and "never published by you" in lowered, (
        "the schema must tell the model a title-similarity match is a human's "
        "call, not its own"
    )
    assert "always saves as pending" in lowered, (
        "the schema must say proposing never goes live"
    )


def test_remove_requires_redirect_id():
    assert "redirect_id" in mod.bl_site_redirect(action="remove")


def test_remove_deletes_the_right_id(monkeypatch):
    calls = []
    wire_routes(monkeypatch, {"/7": {"success": True}}, calls)

    mod.bl_site_redirect(action="remove", redirect_id=7)
    method, url, _body = calls[0]
    assert method == "DELETE"
    assert url.endswith("/api/redirects/7")


def test_list_passes_through(monkeypatch):
    wire_routes(monkeypatch, {"/api/redirects": {"redirects": [{"id": 1}]}})
    out = json.loads(mod.bl_site_redirect(action="list"))
    assert out["redirects"] == [{"id": 1}]


# --- scan: run-to-run sitemap diff, two-run confirmation --------------------
#
# Moved here from bl_site_health_tool.py: detection belongs with the SEO
# agent that acts on it (every bl-site-package client's onsite-seo agent),
# not tied to whichever client happened to also buy Website Maintenance.

SITEMAP_TWO_URLS = (
    "<urlset>"
    f"<url><loc>{SITE}/</loc></url>"
    f"<url><loc>{SITE}/productos/viejo.html</loc></url>"
    "</urlset>"
)
SITEMAP_ONE_URL = f"<urlset><url><loc>{SITE}/</loc></url></urlset>"
DEAD_PATH = SITE + "/productos/viejo.html"


@pytest.fixture(autouse=True)
def _scan_history(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_scan_history_path", lambda: tmp_path / "redirect_history.json")
    monkeypatch.setattr(mod, "SCAN_PAUSE_SECONDS", 0)


def run_scan(monkeypatch, sitemap, overrides=None):
    """Fake _scan_fetch: sitemap.xml returns `sitemap`; everything else 200
    unless overridden per URL."""
    overrides = overrides or {}

    def _scan_fetch(url):
        if url in overrides:
            return {"body": "", **overrides[url]}
        if url.endswith("/sitemap.xml"):
            return {"status": 200, "body": sitemap}
        return {"status": 200, "body": ""}

    monkeypatch.setattr(mod, "_scan_fetch", _scan_fetch)
    return json.loads(mod.bl_site_redirect(action="scan"))


def test_scan_first_run_ever_has_nothing_to_diff_against(monkeypatch):
    result = run_scan(monkeypatch, SITEMAP_TWO_URLS)
    assert result["checked"] == 0
    assert result["confirmed_dead"] == []


def test_scan_url_missing_next_run_and_dead_is_pending_not_confirmed(monkeypatch):
    run_scan(monkeypatch, SITEMAP_TWO_URLS)
    result = run_scan(monkeypatch, SITEMAP_ONE_URL, overrides={DEAD_PATH: {"status": 404}})
    assert result["confirmed_dead"] == []
    assert [c["url"] for c in result["pending_confirmation"]] == [DEAD_PATH]


def test_scan_url_dead_on_two_separate_runs_is_confirmed(monkeypatch):
    run_scan(monkeypatch, SITEMAP_TWO_URLS)
    run_scan(monkeypatch, SITEMAP_ONE_URL, overrides={DEAD_PATH: {"status": 404}})
    result = run_scan(monkeypatch, SITEMAP_ONE_URL, overrides={DEAD_PATH: {"status": 404}})
    assert [c["url"] for c in result["confirmed_dead"]] == [DEAD_PATH]
    assert result["pending_confirmation"] == []


def test_scan_a_5xx_does_not_advance_or_reset_confirmation(monkeypatch):
    run_scan(monkeypatch, SITEMAP_TWO_URLS)
    run_scan(monkeypatch, SITEMAP_ONE_URL, overrides={DEAD_PATH: {"status": 404}})
    # Third run: an outage, not evidence the URL is gone.
    result = run_scan(monkeypatch, SITEMAP_ONE_URL, overrides={DEAD_PATH: {"status": 503}})
    assert result["confirmed_dead"] == []
    assert result["checked"] == 1


def test_scan_url_reappearing_alive_clears_the_watch(monkeypatch):
    run_scan(monkeypatch, SITEMAP_TWO_URLS)
    run_scan(monkeypatch, SITEMAP_ONE_URL, overrides={DEAD_PATH: {"status": 404}})
    result = run_scan(monkeypatch, SITEMAP_TWO_URLS)
    assert result["checked"] == 0
    assert result["confirmed_dead"] == []
    assert result["pending_confirmation"] == []


# --- scan: stay under a client firewall's 404 count (Dec 2026 bans) --------


def _withdrawn(n):
    return [f"{SITE}/productos/p{i:02d}.html" for i in range(n)]


def _count_fetches(monkeypatch, answer):
    """Run one scan against a one-page sitemap; return its result and the URLs asked."""
    asked = []

    def fetch(url):
        if url.endswith("/sitemap.xml"):
            return {"status": 200, "body": SITEMAP_ONE_URL}
        asked.append(url)
        return {"status": answer(url), "body": ""}

    monkeypatch.setattr(mod, "_scan_fetch", fetch)
    return json.loads(mod.bl_site_redirect(action="scan")), asked


def test_scan_stops_after_a_few_dead_urls_and_reaches_the_rest_later(monkeypatch):
    urls = _withdrawn(5)
    _seed_history([f"{SITE}/", *urls])
    confirmed = []
    for _run in range(6):
        result, asked = _count_fetches(monkeypatch, lambda _u: 404)
        assert len(asked) <= mod.SCAN_DEAD_LIMIT
        confirmed += [r["url"] for r in result["confirmed_dead"]]
    assert sorted(confirmed) == urls


def test_scan_does_not_ask_again_for_a_url_it_just_confirmed(monkeypatch):
    _seed_history([f"{SITE}/", DEAD_PATH])
    _count_fetches(monkeypatch, lambda _u: 404)
    confirmed, _ = _count_fetches(monkeypatch, lambda _u: 404)
    assert [r["url"] for r in confirmed["confirmed_dead"]] == [DEAD_PATH]

    result, asked = _count_fetches(monkeypatch, lambda _u: 404)
    assert asked == []
    assert result["confirmed_dead"] == []

    history = json.loads(mod._scan_history_path().read_text(encoding="utf-8"))
    old = (datetime.now(UTC) - timedelta(days=mod.DEAD_RECHECK_DAYS + 1)).isoformat()
    history["redirect_watch"][DEAD_PATH]["confirmed_at"] = old
    mod._scan_history_path().write_text(json.dumps(history), encoding="utf-8")
    result, asked = _count_fetches(monkeypatch, lambda _u: 404)
    assert asked == [DEAD_PATH]
    assert [r["url"] for r in result["confirmed_dead"]] == [DEAD_PATH]


def test_scan_stops_at_the_first_refused_connection_and_loses_nothing(monkeypatch):
    urls = _withdrawn(4)
    _seed_history([f"{SITE}/", *urls])
    result, asked = _count_fetches(monkeypatch, lambda _u: 0)
    assert len(asked) == 1
    assert result["stopped"] == "site_not_answering"
    assert result["left_for_next_run"] == 4
    history = json.loads(mod._scan_history_path().read_text(encoding="utf-8"))
    assert set(urls) <= set(history["known_sitemap_urls"])


def test_scan_pauses_between_requests(monkeypatch):
    pauses = []
    monkeypatch.setattr(mod, "SCAN_PAUSE_SECONDS", 1.0)
    monkeypatch.setattr(mod.time, "sleep", pauses.append)
    _seed_history([f"{SITE}/", *_withdrawn(3)])
    _count_fetches(monkeypatch, lambda _u: 200)
    assert pauses == [1.0, 1.0]


# --- scan: the client's access gate (HTTP Basic Auth on public pages) ------
#
# A bl-site-package client site can have the access gate on while it is shown
# before DNS moves or as our test instance: every public page answers 401 to an
# unauthenticated GET, while /api/* stays exempt. Two things broke there: the
# scan's own fetches carried no credentials, and the 401 sitemap body parsed as
# an empty sitemap, which overwrote the stored snapshot with [] and threw away
# the history every later run diffs against.


def _seed_history(known_sitemap_urls):
    """Write the history file and return its bytes, for an exact comparison."""
    path = mod._scan_history_path()
    path.write_text(json.dumps({"known_sitemap_urls": known_sitemap_urls}), encoding="utf-8")
    return path.read_bytes()


class _FakeResponse:
    status = 200

    def read(self, _n=None):
        return b"<html></html>"

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _FakeOpener:
    """Stands in for urllib's opener, handing every request to ``open_``."""

    def __init__(self, open_):
        self.open = open_


def test_scan_fetch_sends_the_gate_credentials_on_the_sites_own_pages(monkeypatch):
    monkeypatch.setattr(mod, "_site_access_header", lambda _url: "Basic abc")
    seen = {}

    def fake_open(req, timeout=None):
        seen["authorization"] = req.get_header("Authorization")
        seen["timeout"] = timeout
        return _FakeResponse()

    monkeypatch.setattr(
        mod.urllib.request, "build_opener", lambda *_handlers: _FakeOpener(fake_open)
    )

    out = mod._scan_fetch(SITE + "/productos/viejo.html")

    assert out == {"status": 200, "body": "<html></html>"}
    assert seen["authorization"] == "Basic abc"
    assert seen["timeout"] == mod.SCAN_REQUEST_TIMEOUT


def test_scan_fetch_without_gate_credentials_stays_anonymous(monkeypatch):
    monkeypatch.setattr(mod, "_site_access_header", lambda _url: None)
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["authorization"] = req.get_header("Authorization")
        return _FakeResponse()

    def unexpected(*_a, **_k):
        raise AssertionError("no credential-free fetch may build an opener")

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod.urllib.request, "build_opener", unexpected)

    out = mod._scan_fetch(SITE + "/productos/viejo.html")

    assert out["status"] == 200
    assert seen["authorization"] is None


def test_a_redirect_off_the_site_drops_the_gate_credentials():
    import urllib.request

    handler = mod._AuthDropRedirectHandler(SITE + "/a")
    req = urllib.request.Request(SITE + "/a", headers={"Authorization": "Basic abc"})

    new_req = handler.redirect_request(req, None, 302, "Found", {}, "https://other.example/b")

    assert new_req.get_header("Authorization") is None


def test_a_redirect_within_the_site_keeps_the_gate_credentials():
    import urllib.request

    handler = mod._AuthDropRedirectHandler(SITE + "/a")
    req = urllib.request.Request(SITE + "/a", headers={"Authorization": "Basic abc"})

    new_req = handler.redirect_request(req, None, 302, "Found", {}, SITE + "/c")

    assert new_req.get_header("Authorization") == "Basic abc"


def test_a_401_sitemap_stops_the_scan_without_touching_history(monkeypatch):
    before = _seed_history([f"{SITE}/x"])

    result = run_scan(monkeypatch, "", overrides={f"{SITE}/sitemap.xml": {"status": 401}})

    assert result["status"] == 401
    assert "BL_SITE_ACCESS_USER" in result["error"]
    assert mod._scan_history_path().read_bytes() == before


@pytest.mark.parametrize("status", [503, 0])
def test_a_failed_sitemap_fetch_never_counts_as_lost_urls(monkeypatch, status):
    before = _seed_history([f"{SITE}/x"])

    result = run_scan(monkeypatch, "", overrides={f"{SITE}/sitemap.xml": {"status": status}})

    assert result["status"] == status
    assert result["error"]
    assert "BL_SITE_ACCESS_USER" not in result["error"]
    assert mod._scan_history_path().read_bytes() == before


def test_a_healthy_sitemap_still_saves_the_snapshot(monkeypatch):
    run_scan(monkeypatch, SITEMAP_TWO_URLS)

    history = json.loads(mod._scan_history_path().read_text(encoding="utf-8"))
    assert history["known_sitemap_urls"] == sorted([f"{SITE}/", DEAD_PATH])


# --- scan_legacy -------------------------------------------------------

LEGACY_PATH = SITE + "/product/15302-diccionario-vox.html"
LEGACY_CAT_PATH = SITE + "/cat/228-papel.html"


def run_scan_legacy(monkeypatch, cdx_urls, live_overrides=None):
    """Fake _cdx_fetch (network) and _scan_fetch (per-URL live check)."""
    live_overrides = live_overrides or {}

    def _cdx_fetch(_domain):
        return cdx_urls

    def _scan_fetch(url):
        if url in live_overrides:
            return {"body": "", **live_overrides[url]}
        return {"status": 404, "body": ""}

    monkeypatch.setattr(mod, "_cdx_fetch", _cdx_fetch)
    monkeypatch.setattr(mod, "_scan_fetch", _scan_fetch)
    return json.loads(mod.bl_site_redirect(action="scan_legacy"))


def test_scan_legacy_first_run_discovers_and_returns_candidates(monkeypatch):
    result = run_scan_legacy(monkeypatch, [
        "https://old.example.net/product/15302-diccionario-vox.html",
    ])
    assert result["new_candidates"] == [LEGACY_PATH]
    assert result["known_legacy_urls"] == 1


def test_scan_legacy_drops_a_url_that_currently_resolves_live(monkeypatch):
    result = run_scan_legacy(
        monkeypatch,
        ["https://old.example.net/product/15302-diccionario-vox.html"],
        live_overrides={LEGACY_PATH: {"status": 200}},
    )
    assert result["new_candidates"] == []
    assert result["known_legacy_urls"] == 1


def test_scan_legacy_drops_non_sweepable_paths(monkeypatch):
    result = run_scan_legacy(monkeypatch, [
        "https://old.example.net/assets/logo.png",
    ])
    assert result["new_candidates"] == []
    assert result["known_legacy_urls"] == 0


def test_scan_legacy_does_not_requery_cdx_within_the_rediscovery_window(monkeypatch):
    run_scan_legacy(monkeypatch, [
        "https://old.example.net/product/15302-diccionario-vox.html",
    ])

    def _boom(_domain):
        raise AssertionError("CDX should not be queried again this soon")

    monkeypatch.setattr(mod, "_cdx_fetch", _boom)
    monkeypatch.setattr(mod, "_scan_fetch", lambda url: {"status": 404, "body": ""})
    result = json.loads(mod.bl_site_redirect(action="scan_legacy"))
    # Already-known candidate is still served from history, no new CDX call.
    assert result["new_candidates"] == [LEGACY_PATH]


def test_scan_legacy_cdx_failure_is_a_soft_fail_not_a_crash(monkeypatch):
    monkeypatch.setattr(mod, "_cdx_fetch", lambda _domain: None)
    monkeypatch.setattr(mod, "_scan_fetch", lambda url: {"status": 404, "body": ""})
    result = json.loads(mod.bl_site_redirect(action="scan_legacy"))
    assert result["new_candidates"] == []
    assert result["known_legacy_urls"] == 0


def test_scan_legacy_a_url_find_target_already_attempted_is_not_resuggested(monkeypatch):
    run_scan_legacy(monkeypatch, [
        "https://old.example.net/product/15302-diccionario-vox.html",
        "https://old.example.net/cat/228-papel.html",
    ])

    monkeypatch.setattr(mod, "wayback_snapshot_url", lambda _url: None)
    mod.bl_site_redirect(action="find_target", old_path=LEGACY_PATH)

    def _boom(_domain):
        raise AssertionError("CDX should not be queried again this soon")

    monkeypatch.setattr(mod, "_cdx_fetch", _boom)
    monkeypatch.setattr(mod, "_scan_fetch", lambda url: {"status": 404, "body": ""})
    result = json.loads(mod.bl_site_redirect(action="scan_legacy"))
    assert result["new_candidates"] == [LEGACY_CAT_PATH]


def test_scan_legacy_limits_404s_and_keeps_offering_known_dead_urls(monkeypatch):
    found = [f"https://old.example.net/product/{i}-x.html" for i in range(4)]
    first = run_scan_legacy(monkeypatch, found)
    assert len(first["new_candidates"]) == mod.LEGACY_DEAD_LIMIT

    second = run_scan_legacy(monkeypatch, found)
    assert len(second["new_candidates"]) == 2 * mod.LEGACY_DEAD_LIMIT
    asked = []
    monkeypatch.setattr(
        mod, "_scan_fetch", lambda url: asked.append(url) or {"status": 404, "body": ""}
    )
    third = json.loads(mod.bl_site_redirect(action="scan_legacy"))
    assert asked == []
    assert third["new_candidates"] == second["new_candidates"]


def test_scan_legacy_stops_when_the_site_refuses_connections(monkeypatch):
    found = [f"https://old.example.net/product/{i}-x.html" for i in range(3)]
    result = run_scan_legacy(
        monkeypatch, found,
        live_overrides={f"{SITE}/product/0-x.html": {"status": 0}},
    )
    assert result["new_candidates"] == []


# --- scan: the whole sitemap or nothing ------------------------------------


def _serve_sitemap(monkeypatch, body: bytes):
    """Answer the scan's real fetch with ``body``, honouring its read cap."""

    class Response(_FakeResponse):
        def read(self, n=None):
            return body if n is None else body[:n]

    monkeypatch.setattr(mod, "_site_access_header", lambda _url: None)
    monkeypatch.setattr(mod.urllib.request, "urlopen", lambda _req, timeout=None: Response())


def test_scan_reads_a_big_catalogues_whole_sitemap(monkeypatch):
    urls = [f"{SITE}/productos/{i:05d}-{'x' * 90}" for i in range(20_000)]
    body = "<urlset>" + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>\n"
    assert len(body) > 2_000_000
    _serve_sitemap(monkeypatch, body.encode())

    result = json.loads(mod.bl_site_redirect(action="scan"))

    assert "error" not in result
    assert mod._load_scan_history()["known_sitemap_urls"] == urls


def test_scan_leaves_the_history_alone_when_the_sitemap_is_cut_short(monkeypatch):
    run_scan(monkeypatch, SITEMAP_TWO_URLS)
    before = mod._load_scan_history()

    result = run_scan(monkeypatch, SITEMAP_TWO_URLS[: len("<urlset>") + 30])

    assert "incompleto" in result["error"]
    assert mod._load_scan_history() == before
