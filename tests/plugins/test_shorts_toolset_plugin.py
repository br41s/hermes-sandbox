"""The bundled ``shorts`` plugin's toolset is a plugin toolset that is off unless a job names it.

``plugins/shorts/`` registers ``shorts_render`` and ``shorts_studio`` under ``toolset="shorts"``
for the ``explicit-only`` platform, like ``plugins/bl_site`` and ``plugins/social``. Every job that
renders or publishes a short lists ``shorts`` itself (``scripts/setup_shorts_jobs.py``, the Flow
jobs, ``provision_bl_client.py`` ``AGENT_SOURCES``; checked in the pod on 2026-12-21), so a
default-on toolset only added two schemas to every other chat and cron run. A list that names it
keeps it, nothing else gets it, and the shared metrics never export its names.
"""

import pytest

from hermes_cli import plugins as plugins_mod
from tools import toolsets


@pytest.fixture(autouse=True)
def _isolate_env(tmp_path, monkeypatch):
    """Isolated HERMES_HOME per test, as the other bundled-plugin tests do."""
    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    yield hermes_home


@pytest.fixture
def loaded_plugin_manager(_isolate_env):
    """The global manager — the one the toolset resolver reads — with ``plugins/shorts`` loaded."""
    manager = plugins_mod.get_plugin_manager()
    manager.discover_and_load()
    yield manager
    plugins_mod._reset_plugin_managers_for_tests()


class TestShortsToolsetIsAPluginToolset:
    def test_validate_toolset_accepts_it(self, loaded_plugin_manager):
        assert toolsets.validate_toolset("shorts") is True

    def test_registered_explicit_only(self, loaded_plugin_manager):
        assert plugins_mod.get_plugin_toolset_default_platforms().get("shorts") == frozenset({"explicit-only"})

    def test_no_platform_gets_it_by_default(self, loaded_plugin_manager):
        for platform in ("cli", "telegram", "cron"):
            assert "shorts" not in toolsets._get_platform_tools({}, platform), platform

    def test_explicit_list_naming_it_keeps_it(self, loaded_plugin_manager):
        config = {"platform_toolsets": {"cron": ["shorts", "file"]}}
        assert "shorts" in toolsets._get_platform_tools(config, "cron")

    def test_explicit_list_without_it_does_not_get_it(self, loaded_plugin_manager):
        config = {"platform_toolsets": {"cron": ["file"]}}
        assert "shorts" not in toolsets._get_platform_tools(config, "cron")

    def test_explicit_empty_list_gets_no_shorts(self, loaded_plugin_manager):
        config = {"platform_toolsets": {"cron": []}}
        assert "shorts" not in toolsets._get_platform_tools(config, "cron")

    def test_shared_metrics_never_name_it(self, loaded_plugin_manager):
        assert "shorts" not in toolsets.BUILTIN_TOOLSET_NAMES
        assert "shorts_render" not in toolsets.BUILTIN_TOOL_NAMES

    def test_plugin_toolsets_list_it(self, loaded_plugin_manager):
        """``hermes tools`` shows it as a plugin toolset."""
        assert "shorts" in [key for key, _label, _description in plugins_mod.get_plugin_toolsets()]
