"""WordPress adapter: the REST client and the site contract's manifest (fork-owned).

Phase 1 of docs/platform-agnostic-agents.md in bl-site-package. A profile with
``SITE_PLATFORM=wordpress`` publishes to the customer's own WordPress through its REST API
(``/wp-json/wp/v2``), signed in with an Application Password the customer created for us
(WordPress core since 5.6; the connect page asks for it through WordPress's own
"authorize application" screen, so we never see the account's real password).

The profile's ``.env`` holds ``BL_SITE_URL`` (the site, as for bl-site), ``WP_USERNAME`` and
``WP_APP_PASSWORD``. The password is sent to that host only, over HTTPS, and never across a
redirect (``add_unredirected_header``): a site that redirects to another host gets no
credentials there.

What an agent may do on WordPress is narrower than on bl-site, on purpose:

* posts: create, read, and edit the ones our agents wrote (marked with ``AGENT_MARKER``);
  a post the owner wrote in WordPress is never rewritten;
* media: upload a cover image;
* pages: read only. A WordPress page is usually built with the theme or a page builder
  (Elementor, Divi, blocks), and a text field written over it would break its layout;
* no proposal queue, no translations. The manifest says so, and the publish tool refuses
  those actions with a message the agent can act on;
* redirects only through the Redirection plugin, when the connected user may manage it
  (``redirection_ready``; ``wordpress_redirects.py``).

Bodies arrive as Markdown, the same as on bl-site, and are rendered here
(``render_markdown``) with raw HTML escaped and links limited to web schemes: an
administrator's Application Password can publish unfiltered HTML, so this is the only point
that stands between a prompt-injected agent and a script on the customer's site.
"""

from __future__ import annotations

import base64
import hashlib
import json
import xml.etree.ElementTree as etree
from typing import Any, Callable, Optional
from urllib.parse import urlencode, urlparse

import markdown as markdown_lib
from markdown.treeprocessors import Treeprocessor

from tools.bl_site_client import USER_AGENT
from tools.site_adapters import public_net
from tools.site_adapters.base import CONTRACT_VERSION, env_value

PLATFORM = "wordpress"
URL_ENV = "BL_SITE_URL"
USER_ENV = "WP_USERNAME"
PASSWORD_ENV = "WP_APP_PASSWORD"

# Written at the top of every post an agent creates. It is how update_blog_post tells our
# posts from the owner's: an HTML comment survives WordPress's sanitizer (block markup is
# made of them) and shows nowhere on the page.
AGENT_MARKER = "<!-- bl-agent -->"

# (method, url, headers, body) -> (status, response headers, body). Swapped in tests.
Transport = Callable[[str, str, dict, Optional[bytes]], tuple[int, dict, bytes]]

_TIMEOUT = 30
_MAX_BYTES = 8_000_000
_LOCAL_HOSTS = ("localhost", "127.0.0.1")
_SAFE_SCHEMES = ("http", "https", "mailto", "tel")


class WordPressError(RuntimeError):
    """A REST call WordPress refused, with its own error code (``rest_cannot_publish``…)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"WordPress answered HTTP {status} ({code}): {message}")
        self.status = status
        self.code = code


def urllib_transport(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple[int, dict, bytes]:
    """The real transport: public hosts only, every redirect hop checked, and ``Authorization``
    never sent past the first request (``public_net``). A developer's ``localhost`` site
    passes; nothing it redirects to elsewhere does."""
    return public_net.request(method, url, headers, body, timeout=_TIMEOUT, max_bytes=_MAX_BYTES,
                              allow_local=(urlparse(url).hostname or "") in _LOCAL_HOSTS)


class WordPressSite:
    """One customer's WordPress, signed in with an Application Password."""

    def __init__(self, site_url: str, username: str, app_password: str,
                 transport: Transport = urllib_transport):
        parsed = urlparse(site_url or "")
        if parsed.scheme != "https" and parsed.hostname not in _LOCAL_HOSTS:
            # WordPress itself only offers Application Passwords over HTTPS; refusing here
            # keeps the password off a plain-text connection even if a site allowed it.
            raise ValueError(f"{URL_ENV} must be an https:// URL for a WordPress site, not {site_url!r}.")
        self.site_url = site_url.rstrip("/")
        self._auth = "Basic " + base64.b64encode(
            f"{username}:{app_password.replace(' ', '')}".encode()).decode("ascii")
        self._transport = transport
        self._pretty: Optional[bool] = None
        self._index: Optional[dict] = None

    # ── transport ──────────────────────────────────────────────────────────

    def endpoint(self, route: str, params: Optional[dict] = None) -> str:
        """The URL of a REST route, with pretty permalinks (``/wp-json``) or without."""
        query = {k: v for k, v in (params or {}).items() if v is not None}
        if self._pretty is False:
            return f"{self.site_url}/?{urlencode({'rest_route': route, **query})}"
        suffix = f"?{urlencode(query)}" if query else ""
        return f"{self.site_url}/wp-json{route}{suffix}"

    def raw(self, method: str, route: str, *, params: Optional[dict] = None,
            body: Optional[bytes] = None, headers: Optional[dict] = None) -> tuple[Any, dict]:
        """``(decoded JSON, response headers)``; raises WordPressError on an HTTP error."""
        sent = {"User-Agent": USER_AGENT, "Accept": "application/json", "Authorization": self._auth}
        sent.update(headers or {})
        status, resp_headers, data = self._transport(method, self.endpoint(route, params), sent, body)
        try:
            decoded = json.loads(data.decode("utf-8")) if data else None
        except ValueError:
            decoded = None
        if status >= 400:
            error = decoded if isinstance(decoded, dict) else {}
            raise WordPressError(status, str(error.get("code") or "http_error"),
                                 str(error.get("message") or data[:200].decode("utf-8", "replace")))
        if decoded is None:
            raise WordPressError(status, "not_json", "the answer was not JSON — is this the WordPress REST API?")
        return decoded, {k.lower(): v for k, v in resp_headers.items()}

    def call(self, method: str, route: str, payload: Optional[dict] = None,
             params: Optional[dict] = None) -> Any:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else None
        return self.raw(method, route, params=params, body=body, headers=headers)[0]

    # ── discovery ──────────────────────────────────────────────────────────

    def index(self) -> dict:
        """The REST index (site name, home URL, namespaces). Also settles the URL style.

        A site with "plain" permalinks has no ``/wp-json/``: its API answers at
        ``/?rest_route=/`` instead, and every later call must use that form.
        """
        if self._index is not None:
            return self._index
        try:
            self._pretty = True
            found = self.call("GET", "/")
        except WordPressError as error:
            if error.status != 404 and error.code != "not_json":
                raise
            self._pretty = False
            found = self.call("GET", "/")
        if not isinstance(found, dict) or "wp/v2" not in (found.get("namespaces") or []):
            raise WordPressError(200, "not_wordpress", f"{self.site_url} has no WordPress REST API (wp/v2).")
        self._index = found
        return found

    def namespaces(self) -> set[str]:
        return set(self.index().get("namespaces") or [])

    def me(self) -> dict:
        """The signed-in user with its capabilities. 401 here means a bad Application Password."""
        self.index()
        return self.call("GET", "/wp/v2/users/me", params={"context": "edit"})

    def fetch_public(self, url: str) -> tuple[int, str]:
        """``(status, body)`` of one public page of this site, as a visitor gets it.

        No credentials are sent, and a URL on any other host is refused: the SEO reads
        (sitemap, a link target's status) look at the public site, never the API.
        Status 0 means the site could not be reached.
        """
        target = url if url.startswith(("http://", "https://")) else self.site_url + "/" + url.lstrip("/")
        if urlparse(target).hostname != urlparse(self.site_url).hostname:
            raise ValueError(f"{url!r} is not on {self.site_url}.")
        try:
            status, _headers, data = self._transport("GET", target, {"User-Agent": USER_AGENT}, None)
        except (OSError, ValueError):
            return 0, ""
        return status, data.decode("utf-8", "replace")

    def list_all(self, route: str, params: dict, max_pages: int = 5) -> list[dict]:
        """Every row of a paged collection, up to ``max_pages`` of 100."""
        self.index()
        rows: list[dict] = []
        for page in range(1, max_pages + 1):
            found, headers = self.raw("GET", route, params={**params, "per_page": 100, "page": page})
            rows.extend(found if isinstance(found, list) else [])
            if page >= int(headers.get("x-wp-totalpages") or 1):
                break
        return rows


def site_from_profile(transport: Transport = urllib_transport) -> WordPressSite:
    """The profile's WordPress, from its ``.env``; a clear error when a key is missing."""
    site_url, user, password = env_value(URL_ENV), env_value(USER_ENV), env_value(PASSWORD_ENV)
    missing = [key for key, value in ((URL_ENV, site_url), (USER_ENV, user), (PASSWORD_ENV, password)) if not value]
    if missing:
        raise RuntimeError(
            f"This WordPress profile is missing {', '.join(missing)} in its .env. This tool only "
            "works under a client's dedicated profile, connected from the connect page."
        )
    try:
        return WordPressSite(site_url, user, password, transport)
    except ValueError as error:
        raise RuntimeError(str(error)) from error


def content_hash(raw_content: Optional[str]) -> str:
    """The fingerprint of a post body, as ``get_post`` reports it and ``base_hash`` checks it."""
    return hashlib.sha256((raw_content or "").encode("utf-8")).hexdigest()


# ── Markdown ────────────────────────────────────────────────────────────────

class _SafeLinks(Treeprocessor):
    """Drops an ``href``/``src`` whose scheme is not a web one (``javascript:``, ``data:``…)."""

    def run(self, root: etree.Element) -> None:
        for element in root.iter():
            for attr in ("href", "src"):
                value = element.get(attr)
                if value is None:
                    continue
                scheme = urlparse(value.strip()).scheme.lower()
                if scheme and scheme not in _SAFE_SCHEMES:
                    del element.attrib[attr]


class _OwnImages(Treeprocessor):
    """Removes every image not served by the site itself, and a link left empty by it.

    bl-site shows only images of its own catalogue; this is the WordPress equivalent. A
    WooCommerce product photo lives in the site's media library (``/wp-content/uploads``),
    so a guide keeps its photos, while an image from anywhere else (a tracking pixel, another
    shop's photo) never reaches the customer's page.
    """

    def __init__(self, md, hosts: frozenset[str]):
        super().__init__(md)
        self.hosts = hosts

    def _own(self, src: str) -> bool:
        """An allowlist, not a blocklist: browsers read ``\\`` as ``/``, so ``https:\\\\evil``
        or ``/\\evil`` load from another host while urlparse sees none."""
        if not src or "\\" in src or any(ord(c) < 0x21 for c in src):
            return False
        parsed = urlparse(src)
        if parsed.scheme:
            return (parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)
                    and "@" not in parsed.netloc and (parsed.hostname or "").lower() in self.hosts)
        return len(src) > 1 and src[0] == "/" and src[1] not in "/\\"

    def _foreign(self, element: etree.Element) -> bool:
        return element.tag == "img" and not self._own((element.get("src") or "").strip())

    @staticmethod
    def _remove(parent: etree.Element, child: etree.Element) -> None:
        """Remove ``child`` but keep the text that followed it."""
        tail = child.tail or ""
        index = list(parent).index(child)
        if index:
            previous = parent[index - 1]
            previous.tail = (previous.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
        parent.remove(child)

    def run(self, root: etree.Element) -> None:
        for parent in list(root.iter()):
            for child in list(parent):
                if self._foreign(child):
                    self._remove(parent, child)
            if parent.tag == "a" and not len(parent) and not (parent.text or "").strip():
                parent.text = None
                parent.attrib.clear()
                parent.tag = "span"


def site_hosts(site_url: str) -> frozenset[str]:
    """The site's host with and without ``www.``: where its own media is served."""
    host = (urlparse(site_url).hostname or "").lower().removeprefix("www.")
    return frozenset({host, f"www.{host}"}) if host else frozenset()


def render_markdown(text: str, image_hosts: Optional[frozenset[str]] = None) -> str:
    """HTML for a post body written in Markdown, with raw HTML shown as text, never run.

    Tables, footnotes and definition lists come from ``extra``. The raw-HTML handlers are
    removed after the extensions load, so a ``<script>`` or an ``onerror=`` in the Markdown
    reaches the page escaped. With ``image_hosts``, an image on any other host is removed.
    """
    md = markdown_lib.Markdown(extensions=["extra", "sane_lists"], output_format="html")
    md.preprocessors.deregister("html_block")
    md.inlinePatterns.deregister("html")
    md.treeprocessors.register(_SafeLinks(md), "bl_safe_links", 0)
    if image_hosts is not None:
        md.treeprocessors.register(_OwnImages(md, image_hosts), "bl_own_images", 1)
    return md.convert(text or "")


# ── manifest ────────────────────────────────────────────────────────────────

def _language(site: WordPressSite) -> Optional[str]:
    """The site language (``es``), when the user may read the settings; None otherwise."""
    try:
        settings = site.call("GET", "/wp/v2/settings")
    except WordPressError:
        return None
    code = str(settings.get("language") or "") if isinstance(settings, dict) else ""
    return code.split("_")[0].split("-")[0].lower() or None


STORE_API = "wc/store/v1"


def has_catalogue(site: WordPressSite) -> bool:
    """True when the site runs WooCommerce's public Store API and lists at least one product.

    The Product Guide is sold to a WordPress site only when this holds: a shop with no
    product published has nothing for a guide to be built around. A Store API error reads
    as no catalogue, never as one.
    """
    if STORE_API not in site.namespaces():
        return False
    try:
        found = site.call("GET", "/wc/store/v1/products", params={"per_page": 1})
    except WordPressError:
        return False
    return isinstance(found, list) and bool(found)


def _path(url: str) -> str:
    return urlparse(url or "").path or "/"


REDIRECTION_NAMESPACE = "redirection/v1"


def redirection_ready(site: WordPressSite) -> bool:
    """Whether the Redirection plugin is active AND the connected user may manage it.

    Redirection answers its REST routes to ``manage_options`` by default (its
    ``redirection_role`` filter), so an Editor connection sees the namespace and is still
    refused: one cheap read settles both.
    """
    if REDIRECTION_NAMESPACE not in site.namespaces():
        return False
    try:
        site.call("GET", "/redirection/v1/redirect", params={"per_page": 1})
    except WordPressError:
        return False
    return True


def manifest(site: WordPressSite) -> dict:
    """The site contract's manifest for a WordPress site, the shape bl-site serves.

    Capabilities come from what the signed-in user may do, not from the WordPress version:
    an Application Password inherits its user's role, and an Author cannot publish pages or
    upload where an Administrator can.
    """
    index = site.index()
    namespaces = site.namespaces()
    caps = site.me().get("capabilities") or {}
    woo = bool({"wc/v3", STORE_API} & namespaces)
    catalogue = has_catalogue(site)
    can_publish = bool(caps.get("publish_posts"))
    language = _language(site)
    pages = site.list_all("/wp/v2/pages", {"status": "publish", "_fields": "id,slug,title,link"}, max_pages=1)
    return {
        "contract": CONTRACT_VERSION,
        "platform": PLATFORM,
        "source": "wordpress",
        "version": None,
        "site_url": (index.get("home") or site.site_url).rstrip("/"),
        "name": index.get("name"),
        "languages": {"default": language, "live": [language] if language else []},
        "capabilities": {
            "posts": "rw" if caps.get("edit_posts") else "r",
            "pages": "r",
            "media": "w" if caps.get("upload_files") else "none",
            "redirects": "rw" if redirection_ready(site) else "none",
            "products": "r" if catalogue else "none",
            "catalogue": catalogue,
            "revisions": "native",
            "conditional_write": False,
            "propose_edit": False,
            "inline_svg": False,
            "translations": "none",
            "buy_buttons": "link" if catalogue else "none",
            "test_mode": False,
            "publish_modes": ["live", "draft"] if can_publish else ["draft"],
        },
        "pages": [
            {"key": page.get("slug"), "route": _path(page.get("link")), "configured": True,
             "title": (page.get("title") or {}).get("rendered")}
            for page in pages
        ],
        "routes": {"blog": None, "products": None},
        "plugins": {
            "woocommerce": woo,
            "redirection": "redirection/v1" in namespaces,
            "yoast": "yoast/v1" in namespaces,
            "rank_math": "rankmath/v1" in namespaces,
        },
    }


# ── connect flow (hermes_cli/bl_connect) ────────────────────────────────────

# A 1×1 transparent PNG: what verify_write_access uploads and deletes again.
_PROBE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


def authorize_url(index: dict) -> Optional[str]:
    """Where this site asks its owner to approve an Application Password, from its REST index.

    None when Application Passwords are off: WordPress before 5.6, a site without HTTPS, or a
    security plugin that disables them. The connect page then explains how to turn them on.
    """
    auth = index.get("authentication") if isinstance(index, dict) else None
    endpoints = ((auth or {}).get("application-passwords") or {}).get("endpoints") or {}
    url = endpoints.get("authorization")
    return url if isinstance(url, str) and url.startswith("https://") else None


def verify_write_access(site: WordPressSite) -> list[str]:
    """Problems that would stop the agents, each a short code; empty when all is well.

    Does what the agents do, once, and undoes it: creates a draft post and deletes it, uploads
    a 1×1 image and deletes it. A host that strips the ``Authorization`` header passes the
    sign-in check on some setups and fails here, which is the point of doing it for real.
    """
    problems = []
    caps = site.me().get("capabilities") or {}
    for cap, code in (("edit_posts", "cannot_edit_posts"), ("upload_files", "cannot_upload")):
        if not caps.get(cap):
            problems.append(code)
    if problems:
        return problems
    try:
        post = site.call("POST", "/wp/v2/posts", {"title": "BigLobster: prueba de conexión", "status": "draft"})
        site.call("DELETE", f"/wp/v2/posts/{post['id']}", params={"force": "true"})
    except WordPressError:
        problems.append("post_write_failed")
    try:
        media, _headers = site.raw("POST", "/wp/v2/media", body=_PROBE_PNG, headers={
            "Content-Type": "image/png", "Content-Disposition": 'attachment; filename="bl-probe.png"'})
        site.call("DELETE", f"/wp/v2/media/{media['id']}", params={"force": "true"})
    except WordPressError:
        problems.append("media_write_failed")
    return problems
