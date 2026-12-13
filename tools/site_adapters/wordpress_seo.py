"""What the SEO/GEO On-Site agent reads and writes on a WordPress profile (fork-owned).

The bl-site lane of that agent (``onsite-seo/bl-site-package-seo-agent.prompt``) reads the
site's own API over the shell and edits page texts. The WordPress lane has no shell and
edits no page, so it gets these ``bl_site_publish`` actions instead:

* ``seo_inventory`` — every published page and post with title, excerpt, URL and, when
  Yoast or Rank Math exposes it, the SEO title and meta description;
* ``get_page`` — one page's headings, word count and links, read-only: a page belongs to
  the theme or page builder, so what the agent finds there is a recommendation for the
  customer, never a write;
* ``sitemap`` — the URLs the site's own sitemap lists (core ``wp-sitemap.xml``, Yoast or
  Rank Math), also what ``bl_site_redirect`` diffs to find dead URLs;
* ``fix_link`` — repoint one internal link in a post an agent wrote. Only the ``href``
  changes: the anchor text, the number of links and every other byte stay, and the new
  target must answer 200 on this site;
* ``set_meta_description`` — the SEO plugin's meta description of a post an agent wrote.

Titles and excerpts of agent posts go through ``update_blog_post``, which refuses any post
the owner wrote. Every write here refuses one too: an owner's post is reported, not edited.
"""

from __future__ import annotations

import json
import re
from html import escape, unescape
from html.parser import HTMLParser
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from tools.site_adapters.wordpress import (
    AGENT_MARKER,
    WordPressSite,
    content_hash,
    site_from_profile,
)
from tools.site_adapters.wordpress_publish import Refusal, _read_post

# Post meta keys under which Yoast and Rank Math keep a post's meta description. WordPress
# returns a key in a post's ``meta`` only when the plugin (or the site) registered it for
# REST, and only then can core's posts route write it.
META_DESCRIPTION_KEYS = ("_yoast_wpseo_metadesc", "rank_math_description")
SEO_TITLE_KEYS = ("_yoast_wpseo_title", "rank_math_title")
RANK_MATH_NAMESPACE = "rankmath/v1"
YOAST_NAMESPACE = "yoast/v1"
META_DESCRIPTION_MAX = 160

_SITEMAP_CANDIDATES = ("/wp-sitemap.xml", "/sitemap_index.xml", "/sitemap.xml")
_SITEMAP_LINE = re.compile(r"^\s*sitemap:\s*(\S+)", re.IGNORECASE | re.MULTILINE)
_LOC = re.compile(r"<loc>\s*([^<]+?)\s*</loc>", re.IGNORECASE)
_MAX_CHILD_SITEMAPS = 25
_MAX_SITEMAP_URLS = 2000
_SHOWN_SITEMAP_URLS = 500
_HREF = re.compile(r"""(?<![\w-])href=(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)
_TAGS = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")
_ROW_FIELDS = "id,slug,title,link,excerpt,modified_gmt,yoast_head_json,meta"


def _plain(html: Optional[str], limit: int = 300) -> str:
    text = _SPACES.sub(" ", unescape(_TAGS.sub(" ", html or ""))).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _rendered(field: Any) -> str:
    if isinstance(field, dict):
        return str(field.get("rendered") or field.get("raw") or "")
    return str(field or "")


class _PageReader(HTMLParser):
    """Links (with their text) and headings of a rendered page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict] = []
        self.headings: list[dict] = []
        self.text: list[str] = []
        self._href: Optional[str] = None
        self._anchor: list[str] = []
        self._heading: Optional[str] = None
        self._heading_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._anchor = []
        elif tag in ("h1", "h2", "h3"):
            self._heading, self._heading_text = tag, []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append({"href": self._href, "text": _SPACES.sub(" ", "".join(self._anchor)).strip()})
            self._href = None
        elif tag == self._heading:
            self.headings.append({"level": tag, "text": _SPACES.sub(" ", "".join(self._heading_text)).strip()})
            self._heading = None

    def handle_data(self, data: str) -> None:
        self.text.append(data)
        if self._href is not None:
            self._anchor.append(data)
        if self._heading:
            self._heading_text.append(data)


def _same_site_path(site: WordPressSite, href: str) -> Optional[str]:
    """The path of ``href`` when it points into this site (relative or same host), else None."""
    parsed = urlparse((href or "").strip())
    if parsed.scheme and parsed.scheme not in ("http", "https"):
        return None
    if parsed.netloc and parsed.hostname != urlparse(site.site_url).hostname:
        return None
    if not parsed.netloc and not parsed.path.startswith("/"):
        return None
    return (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")


def _seo_meta(row: dict) -> Optional[dict]:
    """The SEO title and description the plugin serves for a row, when it exposes them."""
    head = row.get("yoast_head_json")
    if isinstance(head, dict):
        robots = head.get("robots") if isinstance(head.get("robots"), dict) else {}
        return {"source": "yoast", "title": head.get("title"), "description": head.get("description"),
                "canonical": head.get("canonical"), "robots_index": robots.get("index")}
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    for title_key, desc_key, source in (("_yoast_wpseo_title", "_yoast_wpseo_metadesc", "yoast"),
                                        ("rank_math_title", "rank_math_description", "rank_math")):
        if title_key in meta or desc_key in meta:
            return {"source": source, "title": meta.get(title_key) or None,
                    "description": meta.get(desc_key) or None}
    return None


def seo_plugin(site: WordPressSite) -> Optional[str]:
    namespaces = site.namespaces()
    if YOAST_NAMESPACE in namespaces:
        return "yoast"
    if RANK_MATH_NAMESPACE in namespaces:
        return "rank_math"
    return None


# ── reads ───────────────────────────────────────────────────────────────────

def _rows(site: WordPressSite, kind: str) -> list[dict]:
    if kind == "pages":
        return site.list_all("/wp/v2/pages", {"status": "publish", "_fields": _ROW_FIELDS}, max_pages=2)
    return site.list_all("/wp/v2/posts", {"status": "publish", "context": "edit",
                                          "_fields": _ROW_FIELDS + ",content"}, max_pages=3)


def _inventory_row(row: dict, kind: str) -> dict:
    item: dict[str, Any] = {
        "type": kind[:-1],
        "id": row.get("id"),
        "title": _plain(_rendered(row.get("title")), 200),
        "url": row.get("link"),
        "excerpt": _plain(_rendered(row.get("excerpt"))),
        "modified": row.get("modified_gmt"),
        "seo": _seo_meta(row),
    }
    if kind == "posts":
        item["written_by_agent"] = AGENT_MARKER in ((row.get("content") or {}).get("raw") or "")
    return item


def seo_inventory(site: WordPressSite, args: dict) -> str:
    """Every published page and post (``value``: ``pages`` or ``posts`` for one kind)."""
    wanted = (args.get("value") or "").strip().lower()
    if wanted not in ("", "pages", "posts"):
        raise Refusal("seo_inventory: 'value' es 'pages', 'posts' o vacío (las dos cosas).")
    kinds = [wanted] if wanted else ["pages", "posts"]
    items = [_inventory_row(row, kind) for kind in kinds for row in _rows(site, kind)]
    return json.dumps({
        "success": True,
        "seo_plugin": seo_plugin(site),
        "items": items,
        "note": ("Pages and posts written by the owner (written_by_agent false) are read-only: "
                 "report what you would change as a recommendation. Only posts with "
                 "written_by_agent true take fix_link, set_meta_description and update_blog_post."),
    }, ensure_ascii=False)


def get_page(site: WordPressSite, args: dict) -> str:
    """One published page, read-only: headings, word count, links."""
    page_id = str(args.get("post_id") or "").strip()
    if not page_id:
        raise Refusal("get_page requiere 'post_id': el id o el slug de la página (de seo_inventory).")
    site.index()
    fields = _ROW_FIELDS + ",content"
    if page_id.isdigit():
        page = site.call("GET", f"/wp/v2/pages/{page_id}", params={"_fields": fields})
    else:
        found = site.call("GET", "/wp/v2/pages", params={"slug": page_id, "_fields": fields})
        if not found:
            raise Refusal(f"No hay ninguna página publicada con id o slug '{page_id}'. Usa seo_inventory.")
        page = found[0]
    reader = _PageReader()
    reader.feed(_rendered(page.get("content")))
    internal, external = [], 0
    for link in reader.links:
        path = _same_site_path(site, link["href"] or "")
        if path is None:
            external += 1
        else:
            internal.append({"text": link["text"][:80], "href": link["href"], "path": path})
    return json.dumps({
        "success": True,
        "id": page.get("id"),
        "title": _plain(_rendered(page.get("title")), 200),
        "url": page.get("link"),
        "excerpt": _plain(_rendered(page.get("excerpt"))),
        "seo": _seo_meta(page),
        "headings": reader.headings[:40],
        "word_count": len(" ".join(reader.text).split()),
        "internal_links": internal[:100],
        "external_links": external,
        "editable": False,
        "note": ("Read-only: this page belongs to the theme or page builder. Report what you would "
                 "change to the client as a recommendation; nothing here is written."),
    }, ensure_ascii=False)


def _locs(body: str) -> list[str]:
    return [unescape(loc.strip()) for loc in _LOC.findall(body or "") if loc.strip()]


def _sitemap_roots(site: WordPressSite) -> list[str]:
    """Sitemaps robots.txt names on this host, then the usual WordPress locations."""
    status, body = site.fetch_public("/robots.txt")
    host = urlparse(site.site_url).hostname
    named = [url for url in _SITEMAP_LINE.findall(body if status == 200 else "")
             if urlparse(url).hostname == host]
    return named + [site.site_url + path for path in _SITEMAP_CANDIDATES]


def sitemap_urls(site: WordPressSite) -> tuple[Optional[str], list[str], Optional[str]]:
    """``(sitemap url, page urls, error)``. Follows one sitemap index level, on this host only.

    The error is set only when no sitemap loaded at all: an empty list from a sitemap that
    did load is a real answer, and the redirect scan must tell the two apart.
    """
    host = urlparse(site.site_url).hostname
    for root in dict.fromkeys(_sitemap_roots(site)):
        status, body = site.fetch_public(root)
        if status != 200 or "<loc>" not in body.lower():
            continue
        if "<sitemapindex" not in body.lower():
            return root, _locs(body)[:_MAX_SITEMAP_URLS], None
        urls: list[str] = []
        for child in [u for u in _locs(body) if urlparse(u).hostname == host][:_MAX_CHILD_SITEMAPS]:
            child_status, child_body = site.fetch_public(child)
            if child_status != 200:
                return root, [], f"el sitemap {child} respondió {child_status}; la lista estaría incompleta"
            urls.extend(_locs(child_body))
        return root, list(dict.fromkeys(urls))[:_MAX_SITEMAP_URLS], None
    return None, [], "no se encontró ningún sitemap (robots.txt, /wp-sitemap.xml, /sitemap_index.xml, /sitemap.xml)"


def sitemap(site: WordPressSite, _args: dict) -> str:
    root, urls, error = sitemap_urls(site)
    result: dict[str, Any] = {"success": True, "sitemap": root, "count": len(urls),
                              "urls": urls[:_SHOWN_SITEMAP_URLS], "truncated": len(urls) > _SHOWN_SITEMAP_URLS}
    if error:
        result["note"] = error
    return json.dumps(result, ensure_ascii=False)


# ── writes: posts an agent wrote, nothing else ──────────────────────────────

def _agent_post(site: WordPressSite, post_id: Optional[str], base_hash: Optional[str], action: str) -> dict:
    """The post, when an agent wrote it and it is the version the agent read."""
    if not post_id:
        raise Refusal(f"{action} requiere 'post_id'.")
    current = _read_post(site, str(post_id))
    raw = (current.get("content") or {}).get("raw") or ""
    if AGENT_MARKER not in raw:
        raise Refusal(
            "Este artículo lo escribió el propietario del sitio, no un agente, así que no se "
            "modifica (ni enlaces, ni título, ni extracto, ni meta description). No se ha cambiado "
            "nada. Inclúyelo en el informe como recomendación para el cliente.")
    if base_hash is not None and base_hash != content_hash(raw):
        raise Refusal(
            "El artículo cambió después de que lo leyeras (otro agente o el cliente lo editó). "
            "Tu cambio NO se aplicó y no se ha perdido nada. Vuelve a leerlo con get_post si "
            "quieres repetirlo, o anótalo como aviso. Nunca reenvíes con un base_hash viejo.")
    return current


def _target_path(site: WordPressSite, new_url: str) -> str:
    path = _same_site_path(site, new_url)
    if path is None or "\n" in new_url:
        raise Refusal("new_url tiene que ser una URL de este mismo sitio (una ruta como '/tienda/' "
                      "o una URL completa con su dominio).")
    status, _body = site.fetch_public(path)
    if status != 200:
        raise Refusal(f"El destino {path} responde {status or 'sin respuesta'}, no 200: no se enlaza "
                      "a una página que no carga. No se ha cambiado nada.")
    return path


def fix_link(site: WordPressSite, args: dict) -> str:
    """Repoint every link to ``old_url`` in an agent post to ``new_url``. Hrefs only."""
    old_url, new_url = (args.get("old_url") or "").strip(), (args.get("new_url") or "").strip()
    if not old_url or not new_url or not args.get("base_hash"):
        raise Refusal("fix_link requiere 'post_id', 'old_url', 'new_url' y 'base_hash' (el "
                      "content_hash del get_post que acabas de hacer).")
    current = _agent_post(site, args.get("post_id"), args["base_hash"], "fix_link")
    raw = current["content"]["raw"]
    found = [unescape(match.group(2)) for match in _HREF.finditer(raw)]
    if old_url not in found:
        raise Refusal(f"Ningún enlace de este artículo apunta exactamente a '{old_url}'. Sus enlaces: "
                      f"{', '.join(sorted(set(found))) or 'ninguno'}. No se ha cambiado nada.")
    new_href = escape(_target_path(site, new_url), quote=True)
    if new_href == escape(old_url, quote=True):
        raise Refusal("old_url y new_url son el mismo destino; no hay nada que cambiar.")

    def repoint(match: re.Match) -> str:
        if unescape(match.group(2)) != old_url:
            return match.group(0)
        return f'href="{new_href}"'

    body = _HREF.sub(repoint, raw)
    updated = site.call("POST", f"/wp/v2/posts/{current['id']}", {"content": body}, params={"context": "edit"})
    return json.dumps({
        "success": True,
        "id": updated.get("id"),
        "links_changed": found.count(old_url),
        "new_url": unescape(new_href),
        "content_hash": content_hash((updated.get("content") or {}).get("raw")),
        "note": "WordPress keeps the previous version: the owner can restore it from the post's Revisions.",
    }, ensure_ascii=False)


def _meta_description_value(value: Optional[str]) -> str:
    text = (value or "").strip()
    if not text or len(text) > META_DESCRIPTION_MAX or any(c in text for c in "<>\n\r"):
        raise Refusal(f"set_meta_description: 'value' es texto plano de 1 a {META_DESCRIPTION_MAX} "
                      "caracteres, sin HTML ni saltos de línea.")
    return text


def set_meta_description(site: WordPressSite, args: dict) -> str:
    """The SEO plugin's meta description of an agent post: Yoast or Rank Math, never invented."""
    text = _meta_description_value(args.get("value"))
    current = _agent_post(site, args.get("post_id"), args.get("base_hash"), "set_meta_description")
    meta = current.get("meta") if isinstance(current.get("meta"), dict) else {}
    key = next((k for k in META_DESCRIPTION_KEYS if k in meta), None)
    if key:
        site.call("POST", f"/wp/v2/posts/{current['id']}", {"meta": {key: text}})
        via = key
    elif RANK_MATH_NAMESPACE in site.namespaces():
        # The route Rank Math's own editor sidebar saves through; it checks edit_post itself.
        site.call("POST", "/rankmath/v1/updateMeta", {
            "objectType": "post", "objectID": current["id"], "meta": {"rank_math_description": text}})
        via = "rank_math_description"
    elif YOAST_NAMESPACE in site.namespaces():
        raise Refusal(
            "Este sitio usa Yoast, que no deja escribir la meta description por la API de "
            "WordPress. No se ha cambiado nada: inclúyela en el informe como recomendación.")
    else:
        raise Refusal(
            "Este sitio no tiene Yoast ni Rank Math, así que no hay meta description que escribir: "
            "WordPress y la mayoría de temas usan el extracto. Si hace falta, cambia el 'excerpt' "
            "con update_blog_post. No se ha cambiado nada.")
    return json.dumps({"success": True, "id": current["id"], "meta_description": text, "via": via},
                      ensure_ascii=False)


_ACTIONS: dict[str, Callable[[WordPressSite, dict], str]] = {
    "seo_inventory": seo_inventory,
    "get_page": get_page,
    "sitemap": sitemap,
    "fix_link": fix_link,
    "set_meta_description": set_meta_description,
}
ACTIONS = frozenset(_ACTIONS)


def run(action: str, args: dict, *, site: Optional[WordPressSite] = None) -> str:
    """Answer one of ``ACTIONS`` on this profile's WordPress."""
    return _ACTIONS[action](site or site_from_profile(), args)
