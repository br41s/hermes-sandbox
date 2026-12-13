"""The SEO/GEO On-Site agent on a WordPress profile: its reads, its writes, its redirects.

What these pin, in order of blast radius:

1. Nothing the owner wrote is written: pages never, owner posts never (title and excerpt
   included), only posts carrying the agent marker.
2. ``fix_link`` changes an href and nothing else, to a target on this site that answers 200.
3. Redirects go through the Redirection plugin only, when the connected user may manage it;
   only the tool's own exact-slug match is enabled, everything else is saved disabled,
   ``publish`` is refused, and the owner's are never removed or switched off.
4. Public reads (sitemap, link targets) carry no credentials and stay on the site's host.
5. The reads give the agent pages and posts with titles, excerpts, links and SEO meta.

Every request goes to a fake WordPress, never the network.
"""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from tools import bl_site_publish_tool as publish
from tools import bl_site_redirect_tool as redirect_tool
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_redirects as wpr
from tools.site_adapters import wordpress_seo as wps

SITE = "https://tienda.example"
INDEX = {"name": "Tienda", "description": "Papelería", "home": SITE, "namespaces": ["wp/v2", "wc/store/v1"]}
ADMIN = {"id": 1, "capabilities": {"edit_posts": True, "publish_posts": True, "upload_files": True}}
AGENT_BODY = (wp.AGENT_MARKER + '\n<p>Mira el <a href="/contacto/">catálogo de bolígrafos</a> y '
              '<a href="https://ine.es/dato">la fuente</a>. Otra vez el '
              '<a href="/contacto/">catálogo</a>.</p>')


class FakeSite:
    """A WordPress answering REST ``routes`` {(METHOD, route): answer} and public ``pages``
    {path: (status, body)}; records every request. An answer or a page may be a callable."""

    def __init__(self, routes=None, pages=None, namespaces=None):
        index = {**INDEX, "namespaces": INDEX["namespaces"] + list(namespaces or [])}
        self.routes = {("GET", "/"): index, ("GET", "/wp/v2/users/me"): ADMIN, **(routes or {})}
        self.pages = pages or {}
        self.calls = []

    def __call__(self, method, url, headers, body):
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        rest = parsed.path.startswith("/wp-json")
        route = (parsed.path.removeprefix("/wp-json") or "/") if rest else None
        self.calls.append({"method": method, "route": route, "path": parsed.path, "query": query,
                           "headers": headers, "body": body, "host": parsed.hostname})
        if not rest:
            page = self.pages.get(parsed.path, (404, "<html>404</html>"))
            status, text = page() if callable(page) else page
            return status, {}, text.encode()
        answer = self.routes.get((method, route), (404, {"code": "rest_no_route", "message": "No route"}))
        if callable(answer):
            answer = answer(self.calls[-1])
        status, value = answer if isinstance(answer, tuple) else (200, answer)
        return status, {"X-WP-TotalPages": "1"}, json.dumps(value).encode()

    def sent(self, method, route):
        return [c for c in self.calls if c["method"] == method and c["route"] == route]

    def json_sent(self, method, route):
        return json.loads(self.sent(method, route)[-1]["body"])

    def writes(self):
        return [c for c in self.calls if c["method"] != "GET"]


@pytest.fixture
def env(monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    monkeypatch.setattr(publish, "_get_jwt", lambda *_: pytest.fail("bl-site login on a WordPress profile"))
    monkeypatch.setattr(redirect_tool, "_get_site_credentials", lambda: pytest.fail("bl-site credentials read"))
    monkeypatch.setattr(redirect_tool, "_refuse_if_scripted", lambda: None)
    return values


def wire(monkeypatch, fake):
    real = wp.site_from_profile
    for module in (wps, wpr):
        monkeypatch.setattr(module, "site_from_profile", lambda: real(transport=fake))
    monkeypatch.setattr("tools.site_adapters.wordpress_publish.site_from_profile", lambda: real(transport=fake))
    return fake


def call(**kwargs):
    return json.loads(publish.bl_site_publish(**kwargs))


def redirect(**kwargs):
    return json.loads(redirect_tool.bl_site_redirect(**kwargs))


def _post(raw, post_id=7, meta=None):
    return {"id": post_id, "slug": "guia", "status": "publish", "link": f"{SITE}/guia/",
            "title": {"raw": "Guía"}, "content": {"raw": raw}, "meta": meta or {}}


# ── 1. Nothing the owner wrote is written ───────────────────────────────────

OWNER_BODY = '<!-- wp:paragraph --><p><a href="/contacto/">catálogo</a></p><!-- /wp:paragraph -->'


@pytest.mark.parametrize("kwargs", [
    {"action": "fix_link", "old_url": "/contacto/", "new_url": "/tienda/", "base_hash": wp.content_hash(OWNER_BODY)},
    {"action": "set_meta_description", "value": "Descripción nueva"},
    {"action": "update_blog_post", "title": "Título nuevo"},
    {"action": "update_blog_post", "excerpt": "Extracto nuevo"},
])
def test_an_owner_post_is_never_written(env, monkeypatch, kwargs):
    fake = wire(monkeypatch, FakeSite({("GET", "/wp/v2/posts/7"): _post(OWNER_BODY)},
                                      pages={"/tienda/": (200, "ok")}, namespaces=["rankmath/v1"]))
    result = call(post_id="7", **kwargs)
    assert "propietario" in result["error"] or "owner" in result["error"]
    assert fake.writes() == []


def test_get_page_is_read_only_and_reads_headings_and_links(env, monkeypatch):
    html = ('<h1>Papelería en Vigo</h1><p>Somos una tienda.</p><h2>Servicios</h2>'
            '<a href="/tienda/">Ver la tienda</a><a href="https://tienda.example/contacto/">Contacto</a>'
            '<a href="https://otra.example/">Fuera</a><a href="mailto:a@b.es">Correo</a>')
    fake = wire(monkeypatch, FakeSite({("GET", "/wp/v2/pages"): [{
        "id": 3, "title": {"rendered": "Inicio"}, "link": f"{SITE}/", "excerpt": {"rendered": "<p>Hola</p>"},
        "content": {"rendered": html}, "yoast_head_json": {"title": "Inicio | Tienda", "description": None}}]}))
    result = call(action="get_page", post_id="inicio")
    assert result["editable"] is False
    assert [h["text"] for h in result["headings"]] == ["Papelería en Vigo", "Servicios"]
    assert [link["path"] for link in result["internal_links"]] == ["/tienda/", "/contacto/"]
    assert result["internal_links"][0]["text"] == "Ver la tienda"
    assert result["external_links"] == 2
    assert result["seo"]["title"] == "Inicio | Tienda"
    assert fake.sent("GET", "/wp/v2/pages")[0]["query"]["slug"] == "inicio"
    assert fake.writes() == []


# ── 2. fix_link ─────────────────────────────────────────────────────────────

def _link_site(target_status=200, body=AGENT_BODY):
    return FakeSite({
        ("GET", "/wp/v2/posts/7"): _post(body),
        ("POST", "/wp/v2/posts/7"): lambda r: _post(json.loads(r["body"])["content"]),
    }, pages={"/tienda/boligrafos/": (target_status, "<html>ok</html>")})


def test_fix_link_changes_the_href_and_nothing_else(env, monkeypatch):
    fake = wire(monkeypatch, _link_site())
    result = call(action="fix_link", post_id="7", old_url="/contacto/", new_url="/tienda/boligrafos/",
                  base_hash=wp.content_hash(AGENT_BODY))
    sent = fake.json_sent("POST", "/wp/v2/posts/7")
    assert set(sent) == {"content"}
    assert sent["content"] == AGENT_BODY.replace('href="/contacto/"', 'href="/tienda/boligrafos/"')
    assert sent["content"].count("<a ") == AGENT_BODY.count("<a ")
    assert result["links_changed"] == 2
    assert result["content_hash"] == wp.content_hash(sent["content"])


def test_fix_link_accepts_a_full_url_on_the_same_site(env, monkeypatch):
    fake = wire(monkeypatch, _link_site())
    call(action="fix_link", post_id="7", old_url="/contacto/", new_url=f"{SITE}/tienda/boligrafos/",
         base_hash=wp.content_hash(AGENT_BODY))
    assert 'href="/tienda/boligrafos/"' in fake.json_sent("POST", "/wp/v2/posts/7")["content"]


@pytest.mark.parametrize("kwargs, message", [
    ({"new_url": "https://otra.example/x"}, "mismo sitio"),
    ({"new_url": "//otra.example/x"}, "mismo sitio"),
    ({"new_url": "javascript:alert(1)"}, "mismo sitio"),
    ({"old_url": "/no-esta/"}, "/contacto/"),
    ({"base_hash": "viejo"}, "cambió"),
    ({"base_hash": None}, "base_hash"),
])
def test_fix_link_refusals_write_nothing(env, monkeypatch, kwargs, message):
    fake = wire(monkeypatch, _link_site())
    args = {"action": "fix_link", "post_id": "7", "old_url": "/contacto/", "new_url": "/tienda/boligrafos/",
            "base_hash": wp.content_hash(AGENT_BODY), **kwargs}
    assert message in call(**args)["error"]
    assert fake.writes() == []


def test_fix_link_refuses_a_target_that_does_not_load(env, monkeypatch):
    fake = wire(monkeypatch, _link_site(target_status=404))
    result = call(action="fix_link", post_id="7", old_url="/contacto/", new_url="/tienda/boligrafos/",
                  base_hash=wp.content_hash(AGENT_BODY))
    assert "404" in result["error"] and fake.writes() == []
    target = next(c for c in fake.calls if c["path"] == "/tienda/boligrafos/")
    assert "Authorization" not in target["headers"], "a public read never carries the password"


def test_fix_link_cannot_inject_attributes(env, monkeypatch):
    evil = '/tienda/boligrafos/" onmouseover="alert(1)'
    fake = wire(monkeypatch, _link_site())
    fake.pages[urlparse(evil).path] = (200, "ok")
    call(action="fix_link", post_id="7", old_url="/contacto/", new_url=evil, base_hash=wp.content_hash(AGENT_BODY))
    body = fake.json_sent("POST", "/wp/v2/posts/7")["content"]
    assert 'onmouseover="' not in body and "&quot;" in body


# ── set_meta_description ────────────────────────────────────────────────────

def test_meta_description_through_a_registered_meta_key(env, monkeypatch):
    fake = wire(monkeypatch, FakeSite({
        ("GET", "/wp/v2/posts/7"): _post(AGENT_BODY, meta={"_yoast_wpseo_metadesc": ""}),
        ("POST", "/wp/v2/posts/7"): _post(AGENT_BODY)}, namespaces=["yoast/v1"]))
    result = call(action="set_meta_description", post_id="7", value="Bolígrafos y papelería en Vigo.")
    assert fake.json_sent("POST", "/wp/v2/posts/7") == {"meta": {"_yoast_wpseo_metadesc": "Bolígrafos y papelería en Vigo."}}
    assert result["via"] == "_yoast_wpseo_metadesc"


def test_meta_description_through_rank_math(env, monkeypatch):
    fake = wire(monkeypatch, FakeSite({
        ("GET", "/wp/v2/posts/7"): _post(AGENT_BODY),
        ("POST", "/rankmath/v1/updateMeta"): {"slug": True}}, namespaces=["rankmath/v1"]))
    call(action="set_meta_description", post_id="7", value="Texto", base_hash=wp.content_hash(AGENT_BODY))
    assert fake.json_sent("POST", "/rankmath/v1/updateMeta") == {
        "objectType": "post", "objectID": 7, "meta": {"rank_math_description": "Texto"}}
    assert fake.sent("POST", "/wp/v2/posts/7") == []


@pytest.mark.parametrize("namespaces, message", [(["yoast/v1"], "Yoast"), ([], "extracto")])
def test_meta_description_without_a_writable_plugin_is_a_recommendation(env, monkeypatch, namespaces, message):
    fake = wire(monkeypatch, FakeSite({("GET", "/wp/v2/posts/7"): _post(AGENT_BODY)}, namespaces=namespaces))
    assert message in call(action="set_meta_description", post_id="7", value="Texto")["error"]
    assert fake.writes() == []


@pytest.mark.parametrize("value", ["", "x" * 161, "<b>negrita</b>", "dos\nlíneas"])
def test_meta_description_is_short_plain_text(env, monkeypatch, value):
    fake = wire(monkeypatch, FakeSite())
    assert "error" in call(action="set_meta_description", post_id="7", value=value)
    assert fake.calls == []


# ── 4./5. Reads ─────────────────────────────────────────────────────────────

def test_seo_inventory_lists_pages_and_posts_with_their_seo(env, monkeypatch):
    fake = wire(monkeypatch, FakeSite({
        ("GET", "/wp/v2/pages"): [{"id": 3, "title": {"rendered": "Inicio"}, "link": f"{SITE}/",
                                   "excerpt": {"rendered": "<p>Hola &amp; adiós</p>"}, "modified_gmt": "2026-12-01",
                                   "yoast_head_json": {"title": "Inicio | Tienda", "description": "Desc",
                                                       "robots": {"index": "index"}}}],
        ("GET", "/wp/v2/posts"): [
            {"id": 7, "title": {"raw": "Guía"}, "link": f"{SITE}/guia/", "excerpt": {"rendered": ""},
             "content": {"raw": AGENT_BODY}, "meta": {"rank_math_description": "Meta"}},
            {"id": 8, "title": {"raw": "Suya"}, "link": f"{SITE}/suya/", "content": {"raw": OWNER_BODY}}],
    }, namespaces=["yoast/v1"]))
    result = call(action="seo_inventory")
    page, agent_post, owner_post = result["items"]
    assert page == {"type": "page", "id": 3, "title": "Inicio", "url": f"{SITE}/", "excerpt": "Hola & adiós",
                    "modified": "2026-12-01", "seo": {"source": "yoast", "title": "Inicio | Tienda",
                                                      "description": "Desc", "canonical": None,
                                                      "robots_index": "index"}}
    assert agent_post["written_by_agent"] is True and agent_post["seo"]["description"] == "Meta"
    assert owner_post["written_by_agent"] is False and owner_post["seo"] is None
    assert "written_by_agent" not in page and result["seo_plugin"] == "yoast"
    assert fake.sent("GET", "/wp/v2/posts")[0]["query"]["status"] == "publish"
    assert fake.writes() == []


def test_seo_inventory_reads_one_kind(env, monkeypatch):
    fake = wire(monkeypatch, FakeSite({("GET", "/wp/v2/pages"): []}))
    assert call(action="seo_inventory", value="pages")["items"] == []
    assert fake.sent("GET", "/wp/v2/posts") == []
    assert "error" in call(action="seo_inventory", value="productos")


SITEMAP_INDEX = (f"<sitemapindex><sitemap><loc>{SITE}/post-sitemap.xml</loc></sitemap>"
                 "<sitemap><loc>https://cdn.otra.example/evil.xml</loc></sitemap></sitemapindex>")


def test_sitemap_follows_robots_and_the_index_on_this_host_only(env, monkeypatch):
    fake = wire(monkeypatch, FakeSite(pages={
        "/robots.txt": (200, f"User-agent: *\nSitemap: {SITE}/sitemap_index.xml\n"),
        "/sitemap_index.xml": (200, SITEMAP_INDEX),
        "/post-sitemap.xml": (200, f"<urlset><url><loc>{SITE}/guia/</loc></url><url><loc>{SITE}/a&amp;b/</loc></url></urlset>"),
    }))
    result = call(action="sitemap")
    assert result["sitemap"] == f"{SITE}/sitemap_index.xml"
    assert result["urls"] == [f"{SITE}/guia/", f"{SITE}/a&b/"]
    assert {c["host"] for c in fake.calls} == {"tienda.example"}
    assert all("Authorization" not in c["headers"] for c in fake.calls if c["route"] is None)


def test_sitemap_falls_back_to_the_core_sitemap_and_says_when_there_is_none(env, monkeypatch):
    wire(monkeypatch, FakeSite(pages={"/wp-sitemap.xml": (200, f"<urlset><url><loc>{SITE}/</loc></url></urlset>")}))
    assert call(action="sitemap")["urls"] == [f"{SITE}/"]
    wire(monkeypatch, FakeSite())
    result = call(action="sitemap")
    assert result["urls"] == [] and "sitemap" in result["note"]


# ── 3. Redirects ────────────────────────────────────────────────────────────

GROUPS = {"items": [{"id": 4, "module_id": 2, "enabled": True}, {"id": 1, "module_id": 1, "enabled": True}]}
OWNER_REDIRECT = {"id": 10, "url": "/vieja-del-dueno/", "action_data": {"url": "/"}, "enabled": True, "title": ""}


def _redirection(rows=None, created_enabled=False, list_status=200, slug_posts=None, enable_works=True):
    """A Redirection site. ``created_enabled`` None keeps what the agent sent; True/False is a
    plugin that ignores it. ``slug_posts`` makes /wp/v2/posts answer a slug lookup."""
    rows = list(rows or [])

    def create(request):
        body = json.loads(request["body"])
        rows.append({"id": 99, "url": body["url"], "action_data": body["action_data"],
                     "enabled": body["enabled"] if created_enabled is None else created_enabled,
                     "title": body["title"]})
        return {"items": rows, "total": len(rows)}

    def bulk(enabled):
        def answer(request):
            ids = json.loads(request["body"])["items"]
            for row in rows:
                if str(row["id"]) in ids and (enabled is False or enable_works):
                    row["enabled"] = enabled
            return {"items": rows}
        return answer

    routes = {
        ("GET", "/redirection/v1/redirect"): lambda r: (list_status, {"items": rows} if list_status == 200
                                                        else {"code": "rest_forbidden", "message": "No"}),
        ("GET", "/redirection/v1/group"): GROUPS,
        ("POST", "/redirection/v1/redirect"): create,
        ("POST", "/redirection/v1/bulk/redirect/disable"): bulk(False),
        ("POST", "/redirection/v1/bulk/redirect/enable"): bulk(True),
        ("POST", "/redirection/v1/bulk/redirect/delete"): {"items": []},
    }
    if slug_posts is not None:
        routes[("GET", "/wp/v2/posts")] = lambda r: [p for p in slug_posts if r["query"].get("slug") == "guia"]
        routes[("GET", "/wp/v2/pages")] = []
    return FakeSite(routes, pages={"/guia/": (200, "ok"), "/2021/05/guia/": (404, "no"),
                                   "/otra-guia/": (200, "ok")}, namespaces=["redirection/v1"])


GUIA_POST = {"id": 7, "link": f"{SITE}/guia/"}


def test_propose_saves_the_redirect_disabled_for_the_owner(env, monkeypatch):
    fake = wire(monkeypatch, _redirection([OWNER_REDIRECT]))
    result = redirect(action="propose", old_path="/2021/05/guia/", new_path=f"{SITE}/guia/")
    sent = fake.json_sent("POST", "/redirection/v1/redirect")
    assert sent["url"] == "/2021/05/guia/" and sent["action_data"] == {"url": "/guia/"}
    assert sent["group_id"] == 1 and sent["action_code"] == 301 and sent["enabled"] is False
    assert sent["title"] == wpr.AGENT_TITLE
    assert result["status"] == "pending" and result["id"] == 99 and "DESACTIVADA" in result["note"]
    assert fake.sent("POST", "/redirection/v1/bulk/redirect/disable") == []


def test_a_redirect_that_comes_back_enabled_is_switched_off(env, monkeypatch):
    fake = wire(monkeypatch, _redirection(created_enabled=True))
    redirect(action="propose", old_path="/2021/05/guia/", new_path="/guia/")
    assert fake.json_sent("POST", "/redirection/v1/bulk/redirect/disable") == {"items": ["99"]}


def test_the_tools_own_exact_slug_match_is_created_enabled(env, monkeypatch):
    fake = wire(monkeypatch, _redirection([OWNER_REDIRECT], created_enabled=None, slug_posts=[GUIA_POST]))
    result = redirect(action="propose", old_path="/2021/05/guia/", new_path="/guia/")
    sent = fake.json_sent("POST", "/redirection/v1/redirect")
    assert sent["enabled"] is True and sent["title"] == wpr.AUTO_TITLE
    assert result["status"] == "live" and result["applied"] is True and result["match_tier"] == "slug"
    # Both URLs were fetched again after the first check, right before the write.
    create_at = fake.calls.index(fake.sent("POST", "/redirection/v1/redirect")[0])
    fetched = [c["path"] for c in fake.calls[:create_at] if c["route"] is None]
    assert fetched.count("/2021/05/guia/") == 2 and fetched.count("/guia/") == 2
    assert fake.sent("POST", "/redirection/v1/bulk/redirect/disable") == []
    assert next(r for r in redirect(action="list")["redirects"] if r["id"] == 99)["auto"] is True


def test_a_plugin_that_ignores_enabled_on_create_gets_a_bulk_enable(env, monkeypatch):
    fake = wire(monkeypatch, _redirection(created_enabled=False, slug_posts=[GUIA_POST]))
    result = redirect(action="propose", old_path="/2021/05/guia/", new_path="/guia/")
    assert fake.json_sent("POST", "/redirection/v1/bulk/redirect/enable") == {"items": ["99"]}
    assert result["status"] == "live" and result["applied"] is True


def test_an_enable_redirection_does_not_keep_is_reported_pending(env, monkeypatch):
    wire(monkeypatch, _redirection(created_enabled=False, slug_posts=[GUIA_POST], enable_works=False))
    result = redirect(action="propose", old_path="/2021/05/guia/", new_path="/guia/")
    assert result["status"] == "pending" and result["applied"] is False and "DESACTIVADA" in result["note"]


@pytest.mark.parametrize("slug_posts, new_path, broken", [
    ([], "/guia/", None),                                         # no exact-slug match
    ([GUIA_POST, {"id": 8, "link": f"{SITE}/b/guia/"}], "/guia/", None),  # ambiguous slug
    ([GUIA_POST], "/otra-guia/", None),                           # a target the agent got elsewhere
    (None, "/guia/", None),                                       # the slug lookup could not run
    ([GUIA_POST], "/guia/", "recheck"),                           # the old URL came back on the recheck
])
def test_anything_but_the_tools_exact_match_stays_disabled(env, monkeypatch, slug_posts, new_path, broken):
    fake = _redirection(created_enabled=None, slug_posts=slug_posts)
    if broken == "recheck":
        answers = iter([(404, "no")])
        fake.pages["/2021/05/guia/"] = lambda: next(answers, (200, "vuelve"))
    wire(monkeypatch, fake)
    result = redirect(action="propose", old_path="/2021/05/guia/", new_path=new_path)
    sent = fake.json_sent("POST", "/redirection/v1/redirect")
    assert sent["enabled"] is False and sent["title"] == wpr.AGENT_TITLE
    assert result["status"] == "pending" and result["applied"] is False
    assert fake.sent("POST", "/redirection/v1/bulk/redirect/enable") == []


def test_scan_switches_off_an_auto_redirect_whose_target_died_and_nothing_else(env, monkeypatch, tmp_path):
    monkeypatch.setattr(redirect_tool, "_scan_history_path", lambda: tmp_path / "history.json")
    dead = {"id": 21, "url": "/a/", "action_data": {"url": "/borrada/"}, "enabled": True, "title": wpr.AUTO_TITLE}
    fine = {"id": 22, "url": "/b/", "action_data": {"url": "/guia/"}, "enabled": True, "title": wpr.AUTO_TITLE}
    owner = {**OWNER_REDIRECT, "action_data": {"url": "/borrada/"}}
    proposal = {"id": 23, "url": "/c/", "action_data": {"url": "/borrada/"}, "enabled": False, "title": wpr.AGENT_TITLE}
    fake = wire(monkeypatch, _redirection([owner, dead, fine, proposal]))
    fake.pages["/wp-sitemap.xml"] = (200, f"<urlset><url><loc>{SITE}/guia/</loc></url></urlset>")
    result = redirect(action="scan")
    assert result["auto_disabled"] == [{"id": 21, "old_path": "/a/", "new_path": "/borrada/", "target_status": 404}]
    assert [json.loads(c["body"]) for c in fake.sent("POST", "/redirection/v1/bulk/redirect/disable")] == [{"items": ["21"]}]
    assert [c for c in fake.writes() if "delete" in (c["route"] or "")] == []


def test_scan_switches_nothing_off_when_the_site_does_not_answer(env, monkeypatch, tmp_path):
    monkeypatch.setattr(redirect_tool, "_scan_history_path", lambda: tmp_path / "history.json")
    auto = {"id": 21, "url": "/a/", "action_data": {"url": "/borrada/"}, "enabled": True, "title": wpr.AUTO_TITLE}
    fake = _redirection([auto])
    fake.pages["/borrada/"] = (0, "")
    wire(monkeypatch, fake)
    assert redirect(action="scan")["auto_disabled"] == []
    assert fake.writes() == []


@pytest.mark.parametrize("site_factory", [
    lambda: FakeSite(pages={"/guia/": (200, "ok"), "/2021/05/guia/": (404, "no")}),  # no plugin
    lambda: _redirection(list_status=403),                                          # an Editor connection
])
def test_without_redirection_or_its_permission_nothing_is_written(env, monkeypatch, site_factory):
    fake = wire(monkeypatch, site_factory())
    result = redirect(action="propose", old_path="/2021/05/guia/", new_path="/guia/")
    assert result["error"].startswith(wpr.NOT_AVAILABLE[:40]) and "Redirection" in result["error"]
    assert fake.writes() == []


@pytest.mark.parametrize("old, new, rows, message", [
    ("/guia/", "/guia/", [], "misma URL"),
    ("/guia/", "/otra/", [], "no 404"),                       # the old URL is live
    ("/2021/05/guia/", "/no-existe/", [], "no 200"),          # the target does not load
    ("/2021/05/guia/", "https://otra.example/x", [], "mismo sitio"),
    ("/2021/05/guia/", "/guia/", [{"id": 5, "url": "/2021/05/guia/", "title": ""}], "Ya hay"),
])
def test_propose_refusals_create_nothing(env, monkeypatch, old, new, rows, message):
    fake = wire(monkeypatch, _redirection(rows))
    assert message in redirect(action="propose", old_path=old, new_path=new)["error"]
    assert fake.writes() == []


def test_publish_is_refused_without_a_request(env, monkeypatch):
    fake = wire(monkeypatch, _redirection())
    assert "DESACTIVADAS" in redirect(action="publish", redirect_id=99)["error"]
    assert fake.calls == []


@pytest.mark.parametrize("title", [wpr.AGENT_TITLE, wpr.AUTO_TITLE])
def test_remove_deletes_only_an_agents_redirect(env, monkeypatch, title):
    mine = {"id": 99, "url": "/x/", "action_data": {"url": "/guia/"}, "enabled": False, "title": title}
    fake = wire(monkeypatch, _redirection([OWNER_REDIRECT, mine]))
    assert "propietario" in redirect(action="remove", redirect_id=10)["error"]
    assert fake.writes() == []
    assert redirect(action="remove", redirect_id=99) == {"success": True, "removed": 99}
    assert fake.json_sent("POST", "/redirection/v1/bulk/redirect/delete") == {"items": ["99"]}


def test_list_tells_the_agents_redirects_from_the_owners(env, monkeypatch):
    mine = {"id": 99, "url": "/x/", "action_data": {"url": "/guia/"}, "enabled": False, "title": wpr.AGENT_TITLE}
    wire(monkeypatch, _redirection([OWNER_REDIRECT, mine]))
    rows = redirect(action="list")["redirects"]
    assert [(r["id"], r["status"], r["by_agent"]) for r in rows] == [(10, "live", False), (99, "pending", True)]


def test_find_target_matches_one_live_post_by_its_exact_slug(env, monkeypatch):
    fake = wire(monkeypatch, FakeSite({
        ("GET", "/wp/v2/posts"): lambda r: [{"id": 7, "link": f"{SITE}/guia/"}] if r["query"]["slug"] == "guia" else [],
        ("GET", "/wp/v2/pages"): []}))
    result = redirect(action="find_target", old_path=f"{SITE}/2021/05/guia/")
    assert result == {"found": True, "new_path": "/guia/", "match_tier": "slug",
                      "evidence": {"slug": "guia", "type": "post", "id": 7}}
    assert fake.writes() == []


def test_find_target_leaves_an_ambiguous_slug_to_a_person(env, monkeypatch):
    wire(monkeypatch, FakeSite({("GET", "/wp/v2/posts"): [{"id": 7, "link": f"{SITE}/guia/"}],
                                ("GET", "/wp/v2/pages"): [{"id": 3, "link": f"{SITE}/servicios/guia/"}]}))
    assert redirect(action="find_target", old_path="/vieja/guia/")["found"] is False


def test_scan_confirms_a_dead_url_over_two_runs_from_the_wordpress_sitemap(env, monkeypatch, tmp_path):
    monkeypatch.setattr(redirect_tool, "_scan_history_path", lambda: tmp_path / "history.json")
    both = f"<urlset><url><loc>{SITE}/guia/</loc></url><url><loc>{SITE}/vieja/</loc></url></urlset>"
    fake = wire(monkeypatch, FakeSite(pages={"/wp-sitemap.xml": (200, both), "/guia/": (200, "ok")}))
    assert redirect(action="scan")["confirmed_dead"] == []
    fake.pages["/wp-sitemap.xml"] = (200, f"<urlset><url><loc>{SITE}/guia/</loc></url></urlset>")
    second = redirect(action="scan")
    assert [r["url"] for r in second["pending_confirmation"]] == [f"{SITE}/vieja/"]
    third = redirect(action="scan")
    assert [r["url"] for r in third["confirmed_dead"]] == [f"{SITE}/vieja/"]
    assert third["sitemap"] == f"{SITE}/wp-sitemap.xml"


def test_scan_without_a_sitemap_keeps_the_history(env, monkeypatch, tmp_path):
    history = tmp_path / "history.json"
    history.write_text('{"known_sitemap_urls": ["https://tienda.example/guia/"]}', encoding="utf-8")
    monkeypatch.setattr(redirect_tool, "_scan_history_path", lambda: history)
    wire(monkeypatch, FakeSite())
    assert "sitemap" in redirect(action="scan")["error"]
    assert json.loads(history.read_text(encoding="utf-8"))["known_sitemap_urls"] == ["https://tienda.example/guia/"]


def test_scan_legacy_runs_the_shared_discovery_for_this_site(env, monkeypatch):
    seen = []
    monkeypatch.setattr(redirect_tool, "_discover_legacy_urls", lambda url: seen.append(url) or {"new_candidates": []})
    wire(monkeypatch, FakeSite())
    assert redirect(action="scan_legacy") == {"new_candidates": []}
    assert seen == [SITE]


# ── The manifest says whether redirects are available ──────────────────────

@pytest.mark.parametrize("list_status, expected", [(200, "rw"), (403, "none")])
def test_the_manifest_reports_redirects(env, monkeypatch, list_status, expected):
    fake = _redirection(list_status=list_status)
    fake.routes[("GET", "/wp/v2/pages")] = []
    wire(monkeypatch, fake)
    manifest = call(action="site_manifest")
    assert manifest["capabilities"]["redirects"] == expected
    assert manifest["plugins"]["redirection"] is True
