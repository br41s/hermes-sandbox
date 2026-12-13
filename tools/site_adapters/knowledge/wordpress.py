"""The Chat Assistant's knowledge from a WordPress site, WooCommerce included (fork-owned).

Read-only: every request is a ``GET``, on the REST API with the rental's Application
Password (``tools/site_adapters/wordpress.py``, SSRF-safe transport) or, for the home page's
structured data, as an anonymous visitor (``fetch_public``). Only published content is read;
a password-protected page or post is skipped.

What maps to what:

* ``business`` — the site title and tagline from the REST index, and its home URL;
* ``pages`` — every published page as plain text (``MAX_PAGES``, ``MAX_PAGE_CHARS`` each);
* ``articles`` — the newest published posts, title and excerpt;
* ``faq`` — the FAQ blocks of those pages and posts (``html_text.faq_pairs``);
* ``products`` / ``categories`` / ``catalogue`` — WooCommerce's public Store API, when the
  site has it and lists a product; ``search_path`` is advertised only then;
* ``operational_facts`` — what the home page's JSON-LD states (``html_text.stated_facts``),
  nothing else. No hours or payment terms are ever made up.

A product's price is carried only for a single-price product in EUR or USD: a variable
product's "from" price would read as its price.
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any, Optional

from tools.site_adapters.knowledge import contract
from tools.site_adapters.knowledge.html_text import faq_pairs, stated_facts
from tools.site_adapters.wordpress import STORE_API, WordPressError, WordPressSite
from tools.site_adapters.wordpress_products import plain_text

_CURRENCY_FIELD = {"EUR": "price_eur", "USD": "price_usd"}
_CONTENT_FIELDS = "link,title,content,excerpt"
_MAX_CATEGORIES = 100
_MAX_RELATED_CATEGORIES = 5
_MIN_TERM = 3


def _rendered(field: Any) -> str:
    return str((field or {}).get("rendered") or "") if isinstance(field, dict) else ""


def _protected(row: dict) -> bool:
    return bool((row.get("content") or {}).get("protected"))


def _price(product: dict) -> dict[str, float]:
    prices = product.get("prices") or {}
    field = _CURRENCY_FIELD.get(str(prices.get("currency_code") or ""))
    raw = str(prices.get("price") or "")
    if not field or not raw.isdigit() or prices.get("price_range"):
        return {}
    return {field: int(raw) / 10 ** int(prices.get("currency_minor_unit") or 2)}


def _product(product: dict) -> dict[str, Any]:
    description = product.get("short_description") or product.get("description")
    return {
        "name": unescape(str(product.get("name") or "")),
        "sku": product.get("sku") or None,
        "description": plain_text(description, 300).replace("\n", " "),
        **_price(product),
        "url": product.get("permalink"),
        "in_stock": bool(product.get("is_in_stock")),
    }


def _category(category: dict) -> dict[str, Any]:
    return {"name": unescape(str(category.get("name") or "")), "url": category.get("permalink"),
            "products": category.get("count")}


def _terms(query: str) -> list[str]:
    return [t for t in re.split(r"\W+", query.lower()) if len(t) >= _MIN_TERM]


class WordPressKnowledge:
    """``KnowledgeSource`` for one WordPress site."""

    def __init__(self, site: WordPressSite):
        self.site = site

    # ── reads ───────────────────────────────────────────────────────────────

    def _get(self, route: str, params: dict) -> tuple[list, dict]:
        found, headers = self.site.raw("GET", route, params=params)
        return (found if isinstance(found, list) else []), headers

    def _language(self) -> Optional[str]:
        """The site language, when the connected user may read the settings."""
        try:
            settings = self.site.call("GET", "/wp/v2/settings")
        except WordPressError:
            return None
        code = str(settings.get("language") or "") if isinstance(settings, dict) else ""
        return code.split("_")[0].split("-")[0].lower() or None

    def _shop(self) -> bool:
        return STORE_API in self.site.namespaces()

    def _categories(self) -> list[dict]:
        found, _headers = self._get("/wc/store/v1/products/categories", {"per_page": _MAX_CATEGORIES})
        return [_category(c) for c in found if isinstance(c, dict) and c.get("count")]

    def _catalogue(self, search_path: str) -> dict[str, Any]:
        """``products``, ``categories`` and ``catalogue``; all empty for a site with no shop."""
        empty = {"products": [], "categories": [], "catalogue": {}}
        if not self._shop():
            return empty
        found, headers = self._get("/wc/store/v1/products", {"per_page": contract.MAX_PRODUCTS,
                                                              "orderby": "popularity", "order": "desc"})
        products = [_product(p) for p in found if isinstance(p, dict)]
        if not products:
            return empty
        total = str(headers.get("x-wp-total") or "")
        return {
            "products": products,
            "categories": self._categories(),
            "catalogue": {"product_count": int(total) if total.isdigit() else len(products),
                          "search_path": search_path},
        }

    # ── KnowledgeSource ─────────────────────────────────────────────────────

    def knowledge(self, search_path: str) -> dict[str, Any]:
        index = self.site.index()
        home = str(index.get("home") or self.site.site_url).rstrip("/")
        lang = self._language()
        pages, _ = self._get("/wp/v2/pages", {"status": "publish", "per_page": contract.MAX_PAGES,
                                              "orderby": "menu_order", "order": "asc", "_fields": _CONTENT_FIELDS})
        posts, _ = self._get("/wp/v2/posts", {"status": "publish", "per_page": contract.MAX_ARTICLES,
                                              "_fields": _CONTENT_FIELDS})
        pages = [p for p in pages if isinstance(p, dict) and not _protected(p)]
        posts = [p for p in posts if isinstance(p, dict) and not _protected(p)]
        faq = [{"q": q, "a": a, "url": row.get("link")}
               for row in pages + posts for q, a in faq_pairs(_rendered(row.get("content")))]
        # The connected URL, not the index's ``home``: fetch_public refuses any other host, and
        # ``home`` may differ by a ``www.``. The site's own redirect, if any, is followed safely.
        _status, home_html = self.site.fetch_public(self.site.site_url + "/")
        return {
            "business": {"name": unescape(str(index.get("name") or "")),
                         "description": unescape(str(index.get("description") or "")), "site_url": home},
            "pages": self._pages(pages, lang),
            "faq": {lang or "site": faq[:contract.MAX_FAQ_ITEMS]} if faq else {},
            "articles": [self._article(p) for p in posts],
            "operational_facts": stated_facts(home_html),
            **self._catalogue(search_path),
        }

    @staticmethod
    def _pages(pages: list[dict], lang: Optional[str]) -> dict[str, dict]:
        out = {}
        for page in pages:
            text = plain_text(_rendered(page.get("content")), contract.MAX_PAGE_CHARS)
            if text and page.get("link"):
                out[page["link"]] = {"title": plain_text(_rendered(page.get("title")), 200), "text": text,
                                     **({"lang": lang} if lang else {})}
        return out

    @staticmethod
    def _article(post: dict) -> dict[str, Any]:
        excerpt = _rendered(post.get("excerpt")) or _rendered(post.get("content"))
        return {"title": plain_text(_rendered(post.get("title")), 200), "url": post.get("link"),
                "excerpt": plain_text(excerpt, 300).replace("\n", " ")}

    def search(self, query: str, limit: int) -> dict[str, Any]:
        query = " ".join(str(query or "").split())[:300]
        limit = max(1, min(int(limit), contract.MAX_SEARCH))
        if not query:
            return {"products": [], "categories": [], "articles": []}
        self.site.index()
        products: list[dict] = []
        categories: list[dict] = []
        if self._shop():
            found, _ = self._get("/wc/store/v1/products", {"search": query, "per_page": limit})
            products = [_product(p) for p in found if isinstance(p, dict)]
            terms = _terms(query)
            categories = [c for c in self._categories()
                          if any(t in c["name"].lower() for t in terms)][:_MAX_RELATED_CATEGORIES]
        hits, _ = self._get("/wp/v2/search", {"search": query, "type": "post", "subtype": "post,page",
                                              "per_page": limit, "_fields": "title,url"})
        articles = [{"title": plain_text(str(h.get("title") or ""), 200), "url": h.get("url"), "excerpt": ""}
                    for h in hits if isinstance(h, dict) and h.get("url")]
        return {"products": products, "categories": categories, "articles": articles}
