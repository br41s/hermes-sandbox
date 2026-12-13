"""``bl_site_health action="check"`` on a WordPress profile (fork-owned).

Website Maintenance on WordPress is the **checks-only** product of
docs/platform-agnostic-agents.md §5/§6 in bl-site-package: we do not host the site, so
there are no restores, no form or order test mode and no deploys, and the agent writes
nothing to the site. What is left is what anyone can measure from outside, plus what the
connected user's REST capabilities show:

* uptime and response time of the home page and the most recent posts;
* days left on the TLS certificate;
* a sitemap that answers (``robots.txt`` ``Sitemap:`` lines, then WordPress core's
  ``/wp-sitemap.xml`` and the SEO plugins' usual names);
* broken internal links in the bodies of the most recent posts;
* JSON-LD on those posts;
* ``noindex`` on the home page (meta tag or ``X-Robots-Tag``);
* the REST API signed in with the stored Application Password, with the usual causes
  told apart: a host that strips the ``Authorization`` header, a revoked password, a
  security plugin that turned Application Passwords off;
* the installed core, plugin and theme versions, as far as the user's capabilities let
  REST show them (``/wp/v2/plugins`` needs ``activate_plugins``). Reported, never acted on;
* publish drift: posts our agents wrote (``AGENT_MARKER``) that were seen live on an
  earlier run and are no longer public.

Every request goes to the customer's own host. Public pages are fetched without
credentials; only the REST calls carry the Application Password (``WordPressSite``).
The run history and the monthly ``report_due`` stay in ``bl_site_health_tool``, shared
with bl-site, which calls :func:`run_check` with the loaded history and saves it after.
"""

from __future__ import annotations

import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any, Callable, Optional
from urllib.parse import urljoin, urldefrag, urlparse

from tools.bl_site_client import USER_AGENT
from utils import url_safety
from tools.site_adapters.wordpress import (
    AGENT_MARKER,
    Transport,
    WordPressError,
    WordPressSite,
)

RECENT_POSTS = 5
SLOW_PAGE_MS = 2500
TLS_WARN_DAYS = 21
LINK_CHECK_CAP = 60
# Agent posts outside the recent ones probed per run for publish drift; the rest keep their
# last known state until a later run reaches them.
DRIFT_PROBE_CAP = 40
TLS_TIMEOUT = 20
# Where a WordPress sitemap usually lives when robots.txt names none: core since 5.5, then
# Yoast / Rank Math / SEOPress (sitemap_index.xml) and the classic plugins (sitemap.xml).
SITEMAP_CANDIDATES = ("/wp-sitemap.xml", "/sitemap_index.xml", "/sitemap.xml")
# The history key that remembers which agent posts were live, for publish drift.
LIVE_LEDGER = "wordpress_live_agent_posts"
# Internal paths that are WordPress machinery, not content a reader follows.
_SKIP_PATH_PREFIXES = ("/wp-admin", "/wp-login.php", "/wp-json", "/xmlrpc.php", "/feed", "/comments/feed")
_POST_FIELDS = "id,link,status,title,content"
# A REST call can fail as WordPress refusing it, or as the host not answering at all.
_REST_ERRORS = (WordPressError, OSError, ValueError)
_DRIFT_STATUSES = "publish,future,draft,pending,private,trash"

# REST error codes, as WordPress answers them, mapped to the cause the report names.
# rest_not_logged_in on /users/me with credentials sent means WordPress never saw them:
# the host (Apache without CGIPassAuth, some proxies) dropped the Authorization header.
_AUTH_PROBLEMS = {
    "rest_not_logged_in": "authorization_header_stripped",
    "incorrect_password": "application_password_rejected",
    "invalid_username": "application_password_rejected",
    "invalid_email": "application_password_rejected",
    "application_passwords_disabled": "application_passwords_disabled",
    "application_passwords_disabled_for_user": "application_passwords_disabled",
}

_HREF_RE = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_JSONLD_RE = re.compile(
    r"""<script\b[^>]*\btype\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""",
    re.IGNORECASE | re.DOTALL,
)
_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""\b(name|content)\s*=\s*["']([^"']*)["']""", re.IGNORECASE)
_LOC_RE = re.compile(r"<loc>", re.IGNORECASE)
_SITEMAP_LINE_RE = re.compile(r"^\s*sitemap\s*:\s*(\S+)", re.IGNORECASE | re.MULTILINE)

Fetch = Callable[[str, str], dict]
PeerCert = Callable[[str, int], dict]


# ── public HTTP, without credentials ───────────────────────────────────────

_REDIRECTS = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 3
BLOCKED_PRIVATE = "blocked: private address"
_MAX_BYTES = 8_000_000


def resolve_host(host: str, port: Optional[int]) -> list:
    """getaddrinfo for ``host``; its own name so a test can swap the resolver."""
    return url_safety._getaddrinfo(host, port)


def block_reason(url: str, site_url: str, resolve: Optional[Callable] = None) -> Optional[str]:
    """Why the check must not request ``url``, or None when it may.

    The customer controls their DNS and their redirects, so a post link, the sitemap or
    the home page could point (or later resolve) at 127.0.0.1, 169.254.169.254 or the
    Hermes host's own network, and the daily check would probe it from inside our
    container. Every request and every redirect hop therefore needs https (http only for
    the site's own host when the site itself is http), no userinfo, and every address the
    host resolves to public. Resolution is checked, not pinned: a rebinding between this
    lookup and the connect is not closed, but the window is milliseconds.
    """
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    own_http = scheme == "http" and urlparse(site_url).scheme == "http" and _same_host(url, site_url)
    if scheme != "https" and not own_http:
        return f"blocked: scheme {scheme or 'none'}"
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return "blocked: userinfo in URL"
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host:
        return "blocked: no host"
    if host in url_safety._BLOCKED_HOSTNAMES:
        return BLOCKED_PRIVATE
    literal = url_safety._parse_ip(host.strip("[]"))
    try:
        answers = ([(host, host, literal)] if literal is not None else
                   list(url_safety._iter_resolved_ips((resolve or resolve_host)(host, parsed.port))))
    except (OSError, UnicodeError) as exc:
        return f"dns: {exc}"
    if not answers:
        return "dns: no address"
    for _raw, _ip_str, ip in answers:
        if ip is None or url_safety._resolved_ip_block_reason(ip, allow_private=False):
            return BLOCKED_PRIVATE
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Hand every 30x back to the caller, which checks the next hop before following it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def no_redirect_transport(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple[int, dict, bytes]:
    """The real transport for public pages: like ``urllib_transport``, but never follows a 30x."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TLS_TIMEOUT) as resp:
            return resp.status, dict(resp.headers.items()), resp.read(_MAX_BYTES)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers.items()), error.read(_MAX_BYTES)


def _failed(url: str, ms: int, error: str) -> dict:
    return {"url": url, "status": 0, "ms": ms, "bytes": 0, "headers": {}, "body": "", "error": error}


def make_fetch(transport: Transport = no_redirect_transport,
               clock: Callable[[], float] = time.monotonic, *,
               site_url: str = "", resolve: Optional[Callable] = None) -> Fetch:
    """A fetcher of public URLs: ``(url, method) -> {status, ms, bytes, headers, body}``.

    It never raises. A host that does not answer (DNS, refused, TLS, timeout) is status 0
    with the reason, because for an availability check both are outages; so is a hop
    :func:`block_reason` refuses (``blocked: private address``). Redirects are followed
    here, at most ``MAX_REDIRECTS`` hops, each one checked first. It sends no
    Authorization header: these are the pages any visitor sees.
    """
    def fetch(url: str, method: str = "GET") -> dict:
        started = clock()
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            reason = block_reason(current, site_url or url, resolve)
            if reason:
                return _failed(url, int((clock() - started) * 1000), reason)
            try:
                status, headers, body = transport(method, current, {"User-Agent": USER_AGENT}, None)
            except (TimeoutError, urllib.error.URLError, ssl.SSLError, OSError, ValueError) as exc:
                return _failed(url, int((clock() - started) * 1000), str(getattr(exc, "reason", exc)))
            lowered = {k.lower(): v for k, v in (headers or {}).items()}
            if status not in _REDIRECTS or not lowered.get("location"):
                return {
                    "url": url,
                    "status": status,
                    "ms": int((clock() - started) * 1000),
                    "bytes": len(body or b""),
                    "headers": lowered,
                    "body": (body or b"").decode("utf-8", errors="replace"),
                }
            current = urljoin(current, lowered["location"])
            if status == 303 and method != "HEAD":
                method = "GET"
        return _failed(url, int((clock() - started) * 1000), f"more than {MAX_REDIRECTS} redirects")
    return fetch


def peer_cert(host: str, port: int) -> dict:
    """The site's TLS certificate as ``ssl`` reports it (verified against the system CAs)."""
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=TLS_TIMEOUT) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            return tls.getpeercert() or {}


def tls_status(site_url: str, now: datetime, get_cert: Optional[PeerCert] = None,
               resolve: Optional[Callable] = None) -> Optional[dict]:
    """Days left on the certificate, or an ``error`` naming why it could not be read."""
    parsed = urlparse(site_url)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    host = parsed.hostname
    blocked = block_reason(site_url, site_url, resolve)
    if blocked:
        return {"host": host, "error": blocked}
    try:
        cert = (get_cert or peer_cert)(host, parsed.port or 443)
    except (OSError, ssl.SSLError) as exc:
        return {"host": host, "error": str(exc)}
    not_after = cert.get("notAfter")
    if not not_after:
        return {"host": host, "error": "certificate carried no notAfter"}
    expires = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
    return {"host": host, "expires": expires.date().isoformat(), "days_remaining": (expires - now).days}


# ── parsing ─────────────────────────────────────────────────────────────────

def _host_key(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host.removeprefix("www.")


def _same_host(url: str, site_url: str) -> bool:
    """Same site, with or without ``www.``: a WordPress whose home is ``www.example.com``
    connected as ``example.com`` is still the customer's own site."""
    return bool(_host_key(url)) and _host_key(url) == _host_key(site_url)


def _status(fetch: Fetch, url: str) -> int:
    """HTTP status of ``url``: HEAD, then one GET when the host refuses HEAD or drops it."""
    res = fetch(url, "HEAD")
    if res["status"] in (0, 405, 501):
        res = fetch(url, "GET")
    return res["status"]


def _internal_target(href: str, base: str, site_url: str) -> Optional[str]:
    """An absolute URL on the site for a link worth checking, or None to skip it."""
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    target = urldefrag(urljoin(base, href))[0]
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not _same_host(target, site_url):
        return None
    if parsed.path.startswith(_SKIP_PATH_PREFIXES) or "replytocom=" in parsed.query:
        return None
    return target


def _meta_robots(html: str) -> str:
    for tag in _META_TAG_RE.findall(html or ""):
        attrs = {k.lower(): v for k, v in _ATTR_RE.findall(tag)}
        if attrs.get("name", "").lower() == "robots":
            return attrs.get("content", "")
    return ""


def _generator_version(html: str) -> Optional[str]:
    for tag in _META_TAG_RE.findall(html or ""):
        attrs = {k.lower(): v for k, v in _ATTR_RE.findall(tag)}
        if attrs.get("name", "").lower() == "generator":
            found = re.match(r"\s*WordPress\s+([0-9][0-9.]*)", attrs.get("content", ""), re.IGNORECASE)
            if found:
                return found.group(1)
    return None


def _jsonld(html: str) -> dict:
    """``{"blocks": n, "invalid": n}`` for one page's ``application/ld+json`` scripts."""
    blocks = invalid = 0
    for raw in _JSONLD_RE.findall(html or ""):
        blocks += 1
        try:
            json.loads(raw.strip())
        except ValueError:
            invalid += 1
    return {"blocks": blocks, "invalid": invalid}


def _title(post: dict) -> Optional[str]:
    title = post.get("title") or {}
    return title.get("raw") if title.get("raw") is not None else title.get("rendered")


def _written_by_agent(post: dict) -> bool:
    content = post.get("content") or {}
    return AGENT_MARKER in (content.get("raw") or content.get("rendered") or "")


# ── the checks ──────────────────────────────────────────────────────────────

def _rest_api(site: WordPressSite) -> tuple[dict, dict]:
    """``(finding, capabilities)``: is the REST API there, and does it accept our password?"""
    try:
        site.index()
    except _REST_ERRORS as error:
        return {"reachable": False, "authenticated": False, "problem": "rest_api_unreachable",
                "detail": str(error)}, {}
    try:
        me = site.me()
    except _REST_ERRORS as error:
        code = getattr(error, "code", "no_answer")
        return {"reachable": True, "authenticated": False,
                "problem": _AUTH_PROBLEMS.get(code, "authentication_failed"),
                "code": code, "detail": str(error)}, {}
    caps = me.get("capabilities") or {}
    return {"reachable": True, "authenticated": True, "problem": None,
            "roles": me.get("roles") or []}, caps


def _recent_posts(site: WordPressSite, authenticated: bool, fetch: Fetch) -> tuple[list[dict], Optional[str]]:
    """The latest published posts with their bodies; raw (with the marker) when signed in.

    Published posts are public, so when the sign-in failed they are read the way a visitor
    would, without credentials: a revoked password must not also blind the uptime and link
    checks.
    """
    params = {"status": "publish", "per_page": RECENT_POSTS, "orderby": "date", "order": "desc",
              "_fields": _POST_FIELDS}
    if authenticated:
        try:
            found, _headers = site.raw("GET", "/wp/v2/posts", params={**params, "context": "edit"})
        except _REST_ERRORS as error:
            return [], str(error)
    else:
        res = fetch(site.endpoint("/wp/v2/posts", params), "GET")
        try:
            found = json.loads(res["body"]) if res["status"] == 200 else None
        except ValueError:
            found = None
        if found is None:
            return [], f"the public posts API answered HTTP {res['status']}"
    return [p for p in found if isinstance(p, dict)] if isinstance(found, list) else [], None


def _pages(fetch: Fetch, site_url: str, posts: list[dict]) -> tuple[list[dict], dict[str, dict]]:
    """Fetch the home page and each recent post; ``(records, url -> response)``."""
    urls = [site_url + "/"] + [p["link"] for p in posts if p.get("link") and _same_host(p["link"], site_url)]
    records, responses = [], {}
    for url in dict.fromkeys(urls):
        res = fetch(url, "GET")
        responses[url] = res
        record = {"url": url, "status": res["status"], "ms": res["ms"], "bytes": res["bytes"]}
        if res.get("error"):
            record["error"] = res["error"]
        records.append(record)
    return records, responses


def _sitemap(fetch: Fetch, site_url: str) -> dict:
    """The first sitemap that answers 200 with sitemap XML, from robots.txt or the usual names."""
    robots = fetch(site_url + "/robots.txt", "GET")
    named = [u for u in _SITEMAP_LINE_RE.findall(robots["body"] if robots["status"] == 200 else "")
             if _same_host(u, site_url)]
    tried = []
    for url in dict.fromkeys(named + [site_url + path for path in SITEMAP_CANDIDATES]):
        res = fetch(url, "GET")
        tried.append({"url": url, "status": res["status"]})
        body = res["body"]
        if res["status"] == 200 and ("<urlset" in body or "<sitemapindex" in body):
            return {"found": True, "url": url, "entries": len(_LOC_RE.findall(body)),
                    "named_in_robots_txt": url in named, "kind": "index" if "<sitemapindex" in body else "urlset"}
    return {"found": False, "url": None, "entries": 0, "named_in_robots_txt": False, "tried": tried}


def _home_noindex(home: Optional[dict]) -> dict:
    if not home or home["status"] != 200:
        return {"noindex": None, "source": None}
    if "noindex" in (home["headers"].get("x-robots-tag") or "").lower():
        return {"noindex": True, "source": "x-robots-tag"}
    if "noindex" in _meta_robots(home["body"]).lower():
        return {"noindex": True, "source": "meta_robots"}
    return {"noindex": False, "source": None}


def _broken_links(fetch: Fetch, site_url: str, posts: list[dict], answered: dict[str, int]) -> tuple[list[dict], int, bool]:
    """Internal links in the recent posts' bodies that do not answer: ``(broken, checked, capped)``."""
    found_on: dict[str, list[dict]] = {}
    for post in posts:
        html = (post.get("content") or {}).get("rendered") or ""
        for href in _HREF_RE.findall(html):
            target = _internal_target(href, post.get("link") or site_url + "/", site_url)
            if target:
                found_on.setdefault(target, []).append(post)
    broken, checked = [], 0
    for target, on in found_on.items():
        status = answered.get(target)
        if status is None:
            if checked >= LINK_CHECK_CAP:
                continue
            checked += 1
            status = _status(fetch, target)
        if status == 0 or status >= 400:
            broken.append({
                "url": target,
                "status": status,
                "found_on": sorted({p.get("link") for p in on if p.get("link")}),
                "in_agent_post": any(_written_by_agent(p) for p in on),
            })
    return broken, len(found_on), checked >= LINK_CHECK_CAP


def _structured_data(posts: list[dict], responses: dict[str, dict]) -> dict:
    """JSON-LD on each recent post that answered: none (or none that parses), or broken blocks."""
    checked, without, invalid = 0, [], []
    for post in posts:
        res = responses.get(post.get("link") or "")
        if not res or res["status"] != 200:
            continue
        checked += 1
        found = _jsonld(res["body"])
        if found["blocks"] == found["invalid"]:
            without.append(post["link"])
        if found["invalid"]:
            invalid.append({"url": post["link"], "invalid_blocks": found["invalid"]})
    return {"posts_checked": checked, "posts_without_jsonld": without, "invalid_blocks": invalid}


def _plugins(site: WordPressSite, caps: dict) -> dict:
    if not caps.get("activate_plugins"):
        return {"visible": False, "reason": "the connected user may not manage plugins (activate_plugins)"}
    try:
        rows = site.call("GET", "/wp/v2/plugins", params={"_fields": "plugin,name,version,status"})
    except _REST_ERRORS as error:
        return {"visible": False, "reason": str(error)}
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def entry(row: dict) -> dict:
        return {"name": row.get("name"), "version": row.get("version"), "plugin": row.get("plugin")}

    return {
        "visible": True,
        "active": [entry(r) for r in rows if r.get("status") in ("active", "network-active")],
        "inactive": [entry(r) for r in rows if r.get("status") not in ("active", "network-active")],
    }


def _themes(site: WordPressSite, caps: dict) -> dict:
    if not (caps.get("switch_themes") or caps.get("edit_theme_options")):
        return {"visible": False, "reason": "the connected user may not manage themes (switch_themes)"}
    try:
        rows = site.call("GET", "/wp/v2/themes", params={"_fields": "stylesheet,name,version,status"})
    except _REST_ERRORS as error:
        return {"visible": False, "reason": str(error)}
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    themes = [{"name": r["name"].get("rendered") if isinstance(r.get("name"), dict) else r.get("name"),
               "version": r.get("version"), "status": r.get("status")} for r in rows]
    active = next((t for t in themes if t["status"] == "active"), None)
    return {"visible": True, "active": active, "inactive": [t for t in themes if t is not active]}


def _software(site: WordPressSite, caps: dict, home: Optional[dict]) -> dict:
    """What is installed, as far as REST and the public home page show. Never acted on.

    WordPress's REST API does not say whether an update is pending (that lives in
    Escritorio → Actualizaciones), so this is an inventory, not an update check.
    """
    authenticated = bool(caps)
    return {
        "core_version_public": _generator_version(home["body"]) if home and home["status"] == 200 else None,
        "plugins": _plugins(site, caps) if authenticated else {"visible": False, "reason": "REST sign-in failed"},
        "themes": _themes(site, caps) if authenticated else {"visible": False, "reason": "REST sign-in failed"},
        "updates_visible_via_rest": False,
    }


# ── publish drift ───────────────────────────────────────────────────────────

def _agent_posts(site: WordPressSite) -> Optional[dict[str, dict]]:
    """Every post an agent wrote, by id, with its status; None when it cannot be listed."""
    try:
        rows = site.list_all("/wp/v2/posts", {"status": _DRIFT_STATUSES, "context": "edit",
                                              "_fields": "id,link,status,title,content"})
    except _REST_ERRORS:
        return None
    return {str(p["id"]): {"title": _title(p), "url": p.get("link"), "status": p.get("status")}
            for p in rows if isinstance(p, dict) and p.get("id") is not None and _written_by_agent(p)}


def _publish_drift(site: WordPressSite, history: dict, authenticated: bool,
                   answered: dict[str, int], fetch: Fetch) -> Optional[list[dict]]:
    """Agent posts seen live before that are no longer public. None when it cannot be told.

    WordPress keeps no "was once published" flag a REST read can trust (a draft's
    ``date_gmt`` is shimmed), so the history remembers which agent posts answered 200 on
    the site. One that left since is reported once — unpublished, trashed or deleted — and
    forgotten, so an owner's deliberate choice is told once, not every day. A post still
    published that stops answering stays remembered and is reported on every run.
    """
    if not authenticated:
        return None
    current = _agent_posts(site)
    if current is None:
        return None
    ledger: dict[str, dict] = history.setdefault(LIVE_LEDGER, {})
    drift, probes = [], 0
    for post_id, seen in list(ledger.items()):
        now = current.get(post_id)
        if now is None or now["status"] != "publish":
            reason = "deleted" if now is None else ("trashed" if now["status"] == "trash" else "unpublished")
            drift.append({"id": int(post_id), "title": seen.get("title"), "url": seen.get("url"),
                          "status": None if now is None else now["status"], "reason": reason})
            del ledger[post_id]
    for post_id, post in current.items():
        if post["status"] != "publish" or not post.get("url") or not _same_host(post["url"], site.site_url):
            continue
        status = answered.get(post["url"])
        if status is None:
            if probes >= DRIFT_PROBE_CAP:
                continue
            probes += 1
            status = _status(fetch, post["url"])
        if status == 200:
            ledger[post_id] = {"title": post["title"], "url": post["url"]}
        elif post_id in ledger:
            drift.append({"id": int(post_id), "title": post["title"], "url": post["url"],
                          "status": "publish", "reason": "not_answering", "http_status": status})
    return drift


# ── the run ─────────────────────────────────────────────────────────────────

def run_check(site: WordPressSite, history: dict, *, fetch: Optional[Fetch] = None,
              get_cert: Optional[PeerCert] = None, now: Optional[datetime] = None,
              resolve: Optional[Callable] = None) -> dict[str, Any]:
    """One maintenance check of a WordPress site. Appends this run to ``history``.

    Reads only: it creates, edits and deletes nothing on the site. A site whose own host
    resolves to a private address gets no REST call at all (the public fetches refuse it
    hop by hop on their own).
    """
    site_url = site.site_url
    fetch = fetch or make_fetch(site_url=site_url, resolve=resolve)
    now = now or datetime.now(UTC)
    blocked = block_reason(site_url + "/", site_url, resolve)
    if blocked == BLOCKED_PRIVATE:
        rest, caps = {"reachable": False, "authenticated": False, "problem": "rest_api_unreachable",
                      "detail": blocked}, {}
    else:
        rest, caps = _rest_api(site)
    authenticated = bool(rest["authenticated"])
    posts, posts_error = _recent_posts(site, authenticated, fetch) if rest["reachable"] else ([], rest.get("detail"))
    pages, responses = _pages(fetch, site_url, posts)
    home = responses.get(site_url + "/")
    answered = {url: res["status"] for url, res in responses.items()}
    down = [p for p in pages if p["status"] != 200]
    broken, links_found, capped = _broken_links(fetch, site_url, posts, answered)
    drift = _publish_drift(site, history, authenticated, answered, fetch)

    history.setdefault("runs", []).append({
        "at": now.isoformat(timespec="seconds"),
        "all_up": not down,
        "down": [d["url"] for d in down],
        "broken_links": len(broken),
        "slowest_ms": max((p["ms"] for p in pages), default=0),
    })
    return {
        "checked_at": now.isoformat(timespec="seconds"),
        "platform": "wordpress",
        "site_url": site_url,
        "availability": {"all_up": not down, "checked": len(pages), "down": down},
        "pages": pages,
        "slow_pages": [p for p in pages if p["status"] == 200 and p["ms"] > SLOW_PAGE_MS],
        "slow_page_ms": SLOW_PAGE_MS,
        "tls": tls_status(site_url, now, get_cert, resolve),
        "tls_warn_days": TLS_WARN_DAYS,
        "sitemap": _sitemap(fetch, site_url),
        "home_noindex": _home_noindex(home),
        "rest_api": rest,
        "recent_posts": {"checked": len(posts), "error": posts_error},
        "broken_links": broken,
        "links_checked": links_found,
        "link_check_capped": capped,
        "structured_data": _structured_data(posts, responses),
        "publish_drift": drift,
        "software": _software(site, caps, home),
        # What bl-site's check has and a WordPress one cannot: the prompt reads this list
        # so it never reports a test that was not run. Forms and the order path are checked
        # daily by wordpress_critical.py, but without a test submission or a placed order.
        "not_checked": ["form_test_submissions", "placed_orders_and_payments", "security_headers",
                        "release_drift", "image_alt"],
    }
