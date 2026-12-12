"""Platform adapters behind the rented agents' site tools (fork-owned).

Phase 0 of docs/platform-agnostic-agents.md in bl-site-package: the agents keep their
tools (``bl_site_publish``, ``bl_site_redirect``, ``bl_site_health``, ``bl_site_product``)
and every profile keeps working unchanged, but which website platform a profile writes to
is now named in one place, ``SITE_PLATFORM`` in the profile's ``.env``.

Unset means ``bl-site``, so every rental provisioned before this exists is a bl-site
profile without any change to its ``.env``. A platform this module knows but has no adapter
for yet (WordPress, Shopify…) is refused with a clear error before the tool touches the
network, rather than sending bl-site-package requests to a site that is not one.
"""

from __future__ import annotations

from typing import Optional

from tools.site_adapters.base import (
    DEFAULT_PLATFORM,
    KNOWN_PLATFORMS,
    PUBLISH_MODES,
    SUPPORTED_PLATFORMS,
    configured_platform,
    publish_mode,
)

__all__ = [
    "DEFAULT_PLATFORM",
    "KNOWN_PLATFORMS",
    "PUBLISH_MODES",
    "SUPPORTED_PLATFORMS",
    "configured_platform",
    "platform_refusal",
    "publish_mode",
]


def platform_refusal(tool: str) -> Optional[str]:
    """Why ``tool`` cannot run for this profile's platform, or None when it can.

    Every site tool calls this first. Only bl-site has an adapter today; the message names
    the value so whoever provisioned the profile can see the typo or the missing adapter.
    """
    platform = configured_platform()
    if platform in SUPPORTED_PLATFORMS:
        return None
    if platform in KNOWN_PLATFORMS:
        return (
            f"{tool} cannot run on this profile: SITE_PLATFORM is '{platform}', and this "
            f"Hermes has no {platform} adapter yet (supported: {', '.join(SUPPORTED_PLATFORMS)}). "
            "Do not retry; report it."
        )
    return (
        f"{tool} cannot run on this profile: SITE_PLATFORM is '{platform}', which is not a "
        f"known platform (known: {', '.join(KNOWN_PLATFORMS)}). Do not retry; report it."
    )
