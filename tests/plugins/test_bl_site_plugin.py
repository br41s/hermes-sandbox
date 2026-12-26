"""The rental site tools are a bundled plugin, not a patch on upstream's registry.

``tools/registry.py::_TOOL_MODULES`` is upstream's file, and the fork used to
add its five site tools to that list — a one-line rebase conflict every
upstream release. They now arrive through ``plugins/bl_site/`` instead, a
bundled ``kind: backend`` plugin that auto-loads on every profile, so the
profiles keep the same tools while the patched file goes away.
"""

from pathlib import Path

import hermes_yaml as yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = REPO_ROOT / "plugins" / "bl_site"

EXPECTED_TOOLSETS = {
    "bl_site_health": "bl_site_health",
    "bl_site_product": "bl_site_product",
    "product_enrich": "bl_site_product",
    "bl_site_publish": "bl_site_publish",
    "bl_site_redirect": "bl_site_publish",
    # The Infographic Engineer's WordPress lane (tools/site_infographic_tool.py).
    "site_infographic": "site_infographic",
    # The rented Off-Site GEO Scout (tools/geo_scout_tool.py).
    "geo_scout": "geo_scout",
    # The rented SEO/GEO On-Site agent (tools/seo_onsite.py), in the toolset its live jobs already name.
    "bl_site_seo": "bl_site_publish",
}


class _RecordingCtx:
    """Minimal stand-in for ``PluginContext``: records what register() asks for."""

    def __init__(self):
        self.calls: list[dict] = []

    def register_tool(self, **kwargs) -> None:
        self.calls.append(kwargs)


class TestBlSitePlugin:
    def test_manifest_is_bundled_backend_and_lists_every_tool(self):
        manifest = yaml.safe_load((PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8"))
        assert manifest["kind"] == "backend"
        assert set(manifest["provides_tools"]) == set(EXPECTED_TOOLSETS)

    def test_register_adds_the_five_tools_with_their_toolsets(self):
        from plugins.bl_site import register

        ctx = _RecordingCtx()
        register(ctx)

        assert {c["name"]: c["toolset"] for c in ctx.calls} == EXPECTED_TOOLSETS
        for call in ctx.calls:
            assert callable(call["handler"]), call["name"]
            assert isinstance(call["schema"], dict), call["name"]
            # Never default-on: a plugin toolset without default_platforms is on for every platform.
            assert call["default_platforms"] == ("explicit-only",), call["name"]

    def test_toolsets_stay_off_by_default_and_on_when_named(self, tmp_path, monkeypatch):
        """Loaded for real, no platform turns them on by itself; a job's explicit list still does."""
        home = tmp_path / ".hermes"
        home.mkdir()
        monkeypatch.setenv("HERMES_HOME", str(home))

        from hermes_cli import plugins as pmod
        from tools.toolsets import _enabled_plugin_toolsets

        pmod.get_plugin_manager().discover_and_load()  # the manager the toolset view reads
        scoped = pmod.get_plugin_toolset_default_platforms()
        assert ({ts: scoped.get(ts) for ts in EXPECTED_TOOLSETS.values()}
                == {ts: frozenset({"explicit-only"}) for ts in EXPECTED_TOOLSETS.values()})
        keys = set(EXPECTED_TOOLSETS.values())
        for platform in ("cli", "telegram", "cron"):
            assert not keys & _enabled_plugin_toolsets({}, platform, [], keys, scoped), platform
        assert _enabled_plugin_toolsets({}, "cron", ["bl_site_publish"], keys, scoped) == {"bl_site_publish"}

    def test_plugin_manager_loads_it_on_a_fresh_profile(self, tmp_path, monkeypatch):
        """A bundled backend needs no ``plugins.enabled`` opt-in: every profile gets it."""
        home = tmp_path / ".hermes"
        home.mkdir()
        monkeypatch.setenv("HERMES_HOME", str(home))

        from hermes_cli import plugins as pmod
        from tools.registry import registry

        mgr = pmod.PluginManager()
        mgr.discover_and_load()

        loaded = mgr._plugins["bl_site"]
        assert loaded.manifest.source == "bundled"
        assert loaded.enabled, loaded.error
        entry = registry.get_entry("bl_site_publish", scope=mgr.scope_key)
        assert entry is not None
        assert entry.toolset == "bl_site_publish"

    def test_upstream_tool_list_does_not_name_fork_tools(self):
        from tools.registry import _TOOL_MODULES

        fork_modules = {"tools.bl_site_health_tool", "tools.bl_site_product_tool",
                        "tools.bl_site_publish_tool", "tools.bl_site_redirect_tool",
                        "tools.product_enrich_tool"}
        assert not fork_modules & set(_TOOL_MODULES)
