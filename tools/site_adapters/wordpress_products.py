"""WooCommerce catalogue reads for ``bl_site_publish`` on a WordPress profile (fork-owned).

What the bl-site Product Guide reads over the shell from ``/api/products`` and
``/api/products/facets``, a WordPress lane reads through these actions instead: it has no
terminal, so the tool is its only way to the site. Every read uses WooCommerce's public
Store API (``/wc/store/v1``), the same data any visitor's browser gets, and every URL in a
result is the one WooCommerce returned (``permalink``, image ``src``), never one built here.

* ``product_facets`` — the shop's categories with their product count and real URL;
* ``list_products`` (``value`` = a category slug or id) — its products in stock;
* ``get_product`` (``post_id`` = a product id or slug) — one product in full: description,
  attributes, photos, stock;
* ``list_guides`` — the posts an agent wrote, each with the product its CTA button points
  at, so a product is never the protagonist of two guides.

A price is returned only so the agent can rank products ("the most complete", "the best
value"). The prompt forbids writing it: a shop's prices change faster than a post.
"""

from __future__ import annotations

import json
import re
from html import unescape
from html.parser import HTMLParser
from typing import Any, Optional
from urllib.parse import urlparse

from tools.site_adapters.wordpress import AGENT_MARKER, STORE_API, WordPressSite, site_hosts

_LIST_STATUSES = "publish,future,draft,pending,private"
_PRODUCTS_PER_CATEGORY = 20
_MAX_DESCRIPTION = 6000
_CTA_HREF = re.compile(r'class="wp-block-button__link wp-element-button" href="([^"]+)"')
_HREF = re.compile(r'href="([^"]+)"')
_NO_SHOP = "This site has no WooCommerce shop (no Store API): there are no products to read."


class ProductRefusal(RuntimeError):
    """A catalogue read that cannot be answered, with what the agent should do instead."""


class _Text(HTMLParser):
    """The text of a product description, one line per block, scripts and styles dropped."""

    _BLOCKS = {"p", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "div", "ul", "ol", "table"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in self._BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def plain_text(html: Optional[str], limit: int = _MAX_DESCRIPTION) -> str:
    """HTML from the shop as plain text: what the agent reads, never markup it could copy."""
    parser = _Text()
    parser.feed(html or "")
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.parts).splitlines()]
    return "\n".join(line for line in lines if line)[:limit]


def _store(site: WordPressSite) -> bool:
    return STORE_API in site.namespaces()


def _price(product: dict) -> Optional[float]:
    prices = product.get("prices") or {}
    raw = str(prices.get("price") or "")
    if not raw.isdigit():
        return None
    return int(raw) / 10 ** int(prices.get("currency_minor_unit") or 2)


def _names(terms: Any) -> list[str]:
    return [t.get("name") for t in terms or [] if isinstance(t, dict) and t.get("name")]


def _row(product: dict) -> dict:
    """One product as every action returns it."""
    images = product.get("images") or []
    first = images[0] if images and isinstance(images[0], dict) else {}
    return {
        "id": product.get("id"),
        "name": unescape(str(product.get("name") or "")),
        "slug": product.get("slug"),
        "url": product.get("permalink"),
        "sku": product.get("sku") or None,
        "price": _price(product),
        "currency": (product.get("prices") or {}).get("currency_code"),
        "in_stock": bool(product.get("is_in_stock")),
        "stock_text": plain_text((product.get("stock_availability") or {}).get("text"), 200) or None,
        "categories": _names(product.get("categories")),
        "brands": _names(product.get("brands")),
        "image_url": first.get("src") or None,
        "image_alt": first.get("alt") or None,
    }


def product_facets(site: WordPressSite, _args: dict) -> str:
    """The shop's categories that hold products, each with its slug, count and real URL."""
    if not _store(site):
        return json.dumps({"success": True, "categories": [], "note": _NO_SHOP})
    found = site.call("GET", "/wc/store/v1/products/categories", params={"per_page": 100})
    return json.dumps({"success": True, "categories": [
        {"id": c.get("id"), "name": unescape(str(c.get("name") or "")), "slug": c.get("slug"),
         "count": c.get("count"), "url": c.get("permalink"), "parent": c.get("parent") or None}
        for c in found if isinstance(c, dict) and c.get("count")
    ]})


def _category_id(site: WordPressSite, value: str) -> int:
    if value.isdigit():
        return int(value)
    found = site.call("GET", "/wc/store/v1/products/categories", params={"per_page": 100})
    for category in found:
        if isinstance(category, dict) and category.get("slug") == value:
            return int(category["id"])
    raise ProductRefusal(f"No shop category with slug '{value}'. Call product_facets for the real ones.")


def list_products(site: WordPressSite, args: dict) -> str:
    """The products of one shop category that are in stock, most expensive first."""
    value = str(args.get("value") or "").strip()
    if not value:
        raise ProductRefusal("list_products requires 'value': a category slug or id from product_facets.")
    if not _store(site):
        return json.dumps({"success": True, "products": [], "note": _NO_SHOP})
    found = site.call("GET", "/wc/store/v1/products", params={
        "category": _category_id(site, value), "stock_status": "instock",
        "per_page": _PRODUCTS_PER_CATEGORY, "orderby": "price", "order": "desc"})
    rows = [_row(p) for p in found if isinstance(p, dict) and p.get("is_in_stock")]
    return json.dumps({"success": True, "products": rows})


def _find_product(site: WordPressSite, product: str) -> dict:
    if product.isdigit():
        return site.call("GET", f"/wc/store/v1/products/{int(product)}")
    found = site.call("GET", "/wc/store/v1/products", params={"slug": product, "per_page": 10})
    # Filter by slug here as well: a Store API that ignored the parameter would answer with
    # the first products of the shop, and the agent would describe the wrong one.
    match = next((p for p in found if isinstance(p, dict) and p.get("slug") == product), None)
    if match is None:
        raise ProductRefusal(f"No product with id or slug '{product}'. Take one from list_products.")
    return match


def get_product(site: WordPressSite, args: dict) -> str:
    """One product in full: the only source of its technical data the guide may use."""
    product_id = str(args.get("post_id") or "").strip()
    if not product_id:
        raise ProductRefusal("get_product requires 'post_id': the id or slug of the product.")
    if not _store(site):
        raise ProductRefusal(_NO_SHOP)
    product = _find_product(site, product_id)
    return json.dumps({
        "success": True,
        **_row(product),
        "short_description": plain_text(product.get("short_description"), 1500),
        "description": plain_text(product.get("description")),
        "attributes": [
            {"name": a.get("name"), "values": _names(a.get("terms"))}
            for a in product.get("attributes") or [] if isinstance(a, dict)
        ],
        "images": [{"url": i.get("src"), "alt": i.get("alt") or None}
                   for i in product.get("images") or [] if isinstance(i, dict) and i.get("src")],
    })


def _guide(post: dict, hosts: frozenset[str]) -> Optional[dict]:
    raw = (post.get("content") or {}).get("raw") or ""
    if AGENT_MARKER not in raw:
        return None
    cta = _CTA_HREF.search(raw)
    links = []
    for href in (unescape(h) for h in _HREF.findall(raw)):
        if (urlparse(href).hostname or "").lower() in hosts and href not in links:
            links.append(href)
    title = post.get("title") or {}
    status = post.get("status")
    return {
        "id": post.get("id"),
        "title": title.get("raw") if title.get("raw") is not None else title.get("rendered"),
        "url": post.get("link"),
        "status": "published" if status == "publish" else status,
        "cta_url": unescape(cta.group(1)) if cta else None,
        "site_links": links,
    }


def list_guides(site: WordPressSite, _args: dict) -> str:
    """The posts an agent wrote, with their CTA product and the site URLs they link to."""
    posts = site.list_all("/wp/v2/posts", {"status": _LIST_STATUSES, "context": "edit",
                                          "_fields": "id,status,link,title,content"}, max_pages=3)
    hosts = site_hosts(site.site_url)
    return json.dumps({"success": True, "guides": [g for g in (_guide(p, hosts) for p in posts) if g]})


READS = {
    "product_facets": product_facets,
    "list_products": list_products,
    "get_product": get_product,
    "list_guides": list_guides,
}
