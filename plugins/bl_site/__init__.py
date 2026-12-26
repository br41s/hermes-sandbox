"""Rented agents' client-site tools — bundled, auto-loaded.

A plugin so the fork no longer patches upstream's ``tools/registry.py`` ``_TOOL_MODULES``
list: a bundled ``kind: backend`` plugin loads on every profile, while the tool modules
stay in ``tools/`` where their tests import them.
"""


# Upstream turns a plugin toolset ON by default on every platform; these never were. As built-in
# registry tools they reached a run only through an explicit list (a rental job's enabled_toolsets),
# and a default-on toolset would put five client-site schemas in every chat's prompt. Upstream has
# no "default off" flag for plugin toolsets yet (ops/upstream-decoupling.md, wave 3), so the
# toolsets default on only for a platform no surface has: off everywhere unless a job names them.
EXPLICIT_ONLY = ("explicit-only",)


class _ExplicitOnly:
    """Pass-through ctx that registers every tool with ``default_platforms=EXPLICIT_ONLY``."""

    def __init__(self, ctx) -> None:
        self._ctx = ctx

    def register_tool(self, **kwargs):
        return self._ctx.register_tool(default_platforms=EXPLICIT_ONLY, **kwargs)


def register(ctx) -> None:
    """Register the rental site tools. Called once per profile by the plugin loader."""
    from tools import (bl_site_health_tool, bl_site_product_tool, bl_site_publish_tool,
                       bl_site_redirect_tool, geo_scout_tool, product_enrich_tool, seo_onsite, site_infographic_tool)
    for module in (bl_site_health_tool, bl_site_product_tool, product_enrich_tool,
                   bl_site_publish_tool, bl_site_redirect_tool, site_infographic_tool, geo_scout_tool):
        module.register(_ExplicitOnly(ctx))
    seo_onsite.register(_ExplicitOnly(ctx), bl_site_publish_tool.profile_notify)
