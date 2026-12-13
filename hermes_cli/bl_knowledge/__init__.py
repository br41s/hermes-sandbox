"""The Chat Assistant's knowledge for customers whose site is not bl-site (fork-owned).

The lead bot (``scripts/whatsapp-lead-bot``) reads one payload shape. A bl-site site serves it
at its own ``/api/knowledge``; for a WordPress site (and any later platform in
``tools/site_adapters/knowledge/sources.py``) Hermes builds it from the site with the rental
profile's credentials and serves it here:

* ``GET /api/bl/knowledge?client=<profile>`` — the payload, with a content ``ETag``;
* ``GET /api/bl/knowledge/search?client=<profile>&q=…&limit=…`` — the per-turn search.

``service`` holds the auth and the cache; ``routes`` the HTTP side.
"""

from hermes_cli.bl_knowledge.routes import router

__all__ = ["router"]
