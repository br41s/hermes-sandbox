"""Rented agents' client-site tools — bundled, auto-loaded.

A plugin so the fork no longer patches upstream's ``tools/registry.py`` ``_TOOL_MODULES``
list: a bundled ``kind: backend`` plugin loads on every profile, while the tool modules
stay in ``tools/`` where their tests import them.
"""


def register(ctx) -> None:
    """Register the five rental site tools. Called once per profile by the plugin loader."""
    from tools import (bl_site_health_tool, bl_site_product_tool, bl_site_publish_tool,
                       bl_site_redirect_tool, product_enrich_tool)
    for module in (bl_site_health_tool, bl_site_product_tool, product_enrich_tool,
                   bl_site_publish_tool, bl_site_redirect_tool):
        module.register(ctx)
