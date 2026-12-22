"""The bl-site-package adapter (fork-owned).

Today the bl-site request code itself still lives in the ``bl_site_*`` tool modules,
where their tests patch it; this module owns what is new in phase 0, the manifest. It takes
the caller's request function so the tool's own ``_http_json`` (and every test that patches
it) stays the one request path.

A site on bl-site-package >= 1.37.0 answers ``GET /api/agent/v1/manifest``. An older one
answers 404, and the manifest is derived from what those versions already expose: the
public config, ``/api/site/status`` and ``/api/products/count``, with each capability
tied to the release that shipped it (AGENT_RENTAL_SETUP.md). ``source`` says which.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from tools.site_adapters.base import CONTRACT_VERSION

Http = Callable[..., dict]

# Release that shipped each capability, for sites too old to describe themselves.
_REVISIONS_SINCE = (1, 8, 0)      # PUT /posts/:id stores the replaced body, honours base_hash
_BUY_BUTTONS_SINCE = (1, 20, 0)   # guide-buy rendered at build time with the price
_TRANSLATIONS_SINCE = (1, 36, 0)  # the site translates posts and page texts itself

_SUPPORTED_LANGS = ("es", "de", "en", "fr")
_PAGES = (
    ("index", "/", "page_index_title"),
    ("quienes", "/quienes-somos", "page_quienes_title"),
    ("servicios", "/servicios", "page_servicios_title"),
    ("contacto", "/contacto", "page_contacto_title"),
)


def _version(value: Any) -> Optional[tuple[int, int, int]]:
    match = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)", str(value or ""))
    if not match:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def _at_least(version: Optional[tuple[int, int, int]], since: tuple[int, int, int]) -> bool:
    return version is not None and version >= since


def _is_404(error: Exception) -> bool:
    return str(error).startswith("HTTP 404 ")


def manifest(site_url: str, token: str, http: Http) -> dict:
    """This site's manifest: its own answer when it has one, else derived from older APIs."""
    try:
        own = http("GET", f"{site_url}/api/agent/v1/manifest", token=token)
    except RuntimeError as error:
        if not _is_404(error):
            raise
    else:
        if isinstance(own, dict) and own.get("contract"):
            return {**own, "source": "site"}
    return derived_manifest(site_url, token, http)


def _configured_languages(config: dict) -> list[str]:
    default = str(config.get("default_language") or "").strip().lower()
    languages = [default if default in _SUPPORTED_LANGS else "es"]
    for code in str(config.get("site_languages") or "").split(","):
        code = code.strip().lower()
        if code in _SUPPORTED_LANGS and code not in languages:
            languages.append(code)
    return languages


def derived_manifest(site_url: str, token: str, http: Http) -> dict:
    """The manifest of a site older than the manifest endpoint.

    ``languages.live`` is the configured list here: those versions do not say which extra
    language has its home title translated, so it can list a language that is not built
    yet. ``source: "derived"`` lets a caller that cares re-check.
    """
    config = http("GET", f"{site_url}/api/site/config", token=token)
    status: dict = {}
    try:
        status = http("GET", f"{site_url}/api/site/status", token=token)
    except RuntimeError:
        pass  # very old instances have no status route; every version check then reads "no"
    try:
        catalogue = int(http("GET", f"{site_url}/api/products/count").get("count") or 0) > 0
    except (RuntimeError, ValueError, TypeError):
        catalogue = False

    version = _version(status.get("version"))
    languages = _configured_languages(config)
    revisions = _at_least(version, _REVISIONS_SINCE)
    translations = _at_least(version, _TRANSLATIONS_SINCE) and len(languages) > 1

    return {
        "contract": CONTRACT_VERSION,
        "platform": "bl-site",
        "source": "derived",
        "version": status.get("version"),
        "site_url": (str(config.get("site_url") or "").rstrip("/") or None),
        "languages": {"default": languages[0], "live": languages},
        "capabilities": {
            "posts": "rw",
            "pages": "rw",
            "media": "w",
            "redirects": "rw",
            "products": "r" if catalogue else "none",
            "revisions": "native" if revisions else "none",
            "conditional_write": revisions,
            "propose_edit": revisions,
            "inline_svg": True,
            "translations": "site" if translations else "none",
            "buy_buttons": "build" if catalogue and _at_least(version, _BUY_BUTTONS_SINCE) else (
                "link" if catalogue else "none"),
            "test_mode": bool(status.get("test_mode")),
            "publish_modes": ["live", "draft"],
        },
        "pages": [
            {"key": key, "route": route,
             "configured": key == "index" or bool(str(config.get(title_key) or "").strip())}
            for key, route, title_key in _PAGES
        ],
        "routes": {"blog": "/blog", "products": "/productos/" if catalogue else None},
    }
