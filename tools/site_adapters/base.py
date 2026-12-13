"""The site contract shared by every platform adapter (fork-owned).

Normative description: docs/platform-agnostic-agents.md §4.1 in bl-site-package, whose
``GET /api/agent/v1/manifest`` is the reference implementation of ``manifest``.
"""

from __future__ import annotations

from typing import Any, Optional

from hermes_cli import config as hermes_config

CONTRACT_VERSION = "1"

DEFAULT_PLATFORM = "bl-site"
# Platforms with an adapter in this Hermes. Grows one entry per phase.
SUPPORTED_PLATFORMS = ("bl-site", "wordpress")
# Which site tools each platform's adapter covers. A tool missing here runs on bl-site only:
# bl_site_product and product_enrich speak bl-site-package's own API and are refused on any
# other platform before they send a request. bl_site_health on WordPress is the checks-only
# set (tools/site_adapters/wordpress_health.py).
TOOL_PLATFORMS = {
    "bl_site_publish": ("bl-site", "wordpress"),
    "bl_site_health": ("bl-site", "wordpress"),
    # On WordPress through the Redirection plugin only (tools/site_adapters/wordpress_redirects.py).
    "bl_site_redirect": ("bl-site", "wordpress"),
    # The Infographic Engineer's WordPress lane; on bl-site it writes through bl_site_publish.
    "site_infographic": ("wordpress",),
}
# Platforms the connect flow can recognise (tools/site_adapters/detect.py). Knowing one is
# not supporting it: a profile set to an unsupported platform is refused, never guessed at.
KNOWN_PLATFORMS = ("bl-site", "wordpress", "shopify", "ghost", "webflow", "wix", "squarespace")

# How a new post reaches the site. "live" is what every rental has always done; "draft"
# leaves it for the owner to publish from their own panel. Chosen by the customer when they
# connect (docs §4.3 step 5), stored as SITE_PUBLISH_MODE in the profile's .env.
PUBLISH_MODES = ("live", "draft")
DEFAULT_PUBLISH_MODE = "live"


def _env(key: str) -> str:
    return (hermes_config.get_env_value(key) or "").strip()


def configured_platform() -> str:
    """This profile's platform: ``SITE_PLATFORM``, lower-cased, ``bl-site`` when unset.

    Read through ``get_env_value`` (the profile's secret scope), never ``os.getenv``: a
    profile job's .env never reaches os.environ, so a bare getenv would read the default
    profile's value.
    """
    return _env("SITE_PLATFORM").lower() or DEFAULT_PLATFORM


def platforms_for(tool: str) -> tuple[str, ...]:
    """The platforms ``tool`` can run on."""
    return TOOL_PLATFORMS.get(tool, (DEFAULT_PLATFORM,))


def env_value(key: str) -> str:
    """A profile ``.env`` value, stripped; empty when unset. For the adapters' own keys."""
    return _env(key)


def publish_mode() -> str:
    """``live`` or ``draft``. Anything unrecognised is ``live``, today's behaviour.

    Falling back to live (rather than refusing) is deliberate: the value is written by the
    connect flow, not typed by hand, and a profile that publishes as it always has is the
    safe reading of a typo for every rental that exists today.
    """
    mode = _env("SITE_PUBLISH_MODE").lower()
    return mode if mode in PUBLISH_MODES else DEFAULT_PUBLISH_MODE


def capability(manifest: Optional[dict[str, Any]], name: str, default: Any = None) -> Any:
    """One capability from a manifest, tolerating a missing manifest or key."""
    if not isinstance(manifest, dict):
        return default
    caps = manifest.get("capabilities")
    if not isinstance(caps, dict):
        return default
    return caps.get(name, default)
