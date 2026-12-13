"""The Chat Assistant's knowledge, built from the customer's own site (fork-owned).

The WhatsApp / web-chat lead bot (``scripts/whatsapp-lead-bot``) answers only from one
payload: the shape bl-site-package serves at ``GET /api/knowledge`` (its CLAUDE.md, "WhatsApp
add-on"). A bl-site site keeps serving that itself. For every other platform this package
builds the same payload from the site, read-only, and Hermes serves it to the bot
(``hermes_cli/bl_knowledge``), so the bot keeps one code path and its rules.

* ``contract`` — the payload's shape, its etag, and the ``KnowledgeSource`` protocol;
* ``html_text`` — page text and FAQ blocks out of rendered HTML, plus the facts a site states
  in its own structured data;
* ``wordpress`` — the WordPress (and WooCommerce) source;
* ``sources`` — platform name → source. Another platform (Shopify…) is one module and one row.
"""

from tools.site_adapters.knowledge.contract import KnowledgeSource, with_etag
from tools.site_adapters.knowledge.sources import SOURCES, source_for

__all__ = ["SOURCES", "KnowledgeSource", "source_for", "with_etag"]
