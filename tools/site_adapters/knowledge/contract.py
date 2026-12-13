"""The knowledge payload every source returns, and what makes one a source (fork-owned).

The shape is bl-site-package's ``GET /api/knowledge`` (its CLAUDE.md, "WhatsApp add-on"), the
one ``scripts/whatsapp-lead-bot/src/assistant.js`` reads:

* ``business`` — ``{name, description, site_url}``;
* ``pages`` — ``{url: {title, text, lang}}``, the published pages as plain text;
* ``products`` — a sample (``MAX_PRODUCTS``) with ``name, sku, description, price_eur|price_usd,
  url, in_stock``; ``categories`` — ``{name, url, products}``;
* ``faq`` — ``{lang: [{q, a, url}]}``; ``articles`` — ``{title, url, excerpt}``;
* ``operational_facts`` — short strings, only what the site itself states;
* ``catalogue`` — ``{product_count, search_path}``; ``etag`` — over everything else.

A search answers ``{products, categories, articles}``. The bot reads ``products`` and
``categories`` from every site and ``articles`` where a source sends them.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Protocol

MAX_PRODUCTS = 60
MAX_ARTICLES = 40
MAX_PAGES = 30
MAX_PAGE_CHARS = 6000
MAX_FAQ_ITEMS = 60
MAX_SEARCH = 12


class KnowledgeSource(Protocol):
    """One customer's site, read-only. Both methods may raise; the server keeps the last good
    payload and the bot escalates when it has none."""

    def knowledge(self, search_path: str) -> dict[str, Any]:
        """The payload without ``etag``. ``search_path`` is where Hermes serves this client's
        search; a source advertises it in ``catalogue`` only when it has something to search."""

    def search(self, query: str, limit: int) -> dict[str, Any]:
        """``{products, categories, articles}`` matching ``query``."""


def etag(payload: dict[str, Any]) -> str:
    """A strong etag over the content: same site content, same etag, whenever it was built."""
    body = {k: v for k, v in payload.items() if k != "etag"}
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return '"' + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32] + '"'


def with_etag(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "etag": etag(payload)}


class KnowledgeUnavailable(RuntimeError):
    """This client's knowledge cannot be built here at all (``code``), as opposed to a site
    that is briefly down: no source for its platform, or its credentials are missing."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
