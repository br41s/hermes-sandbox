"""The bundled ``shorts`` plugin's toolset behaves like any other plugin toolset.

``plugins/shorts/`` registers ``shorts_render`` and ``shorts_studio`` under ``toolset="shorts"``,
and ``shorts`` is not one of upstream's static ``TOOLSETS``: it reaches a run the way every
plugin toolset does. These are the answers every run depends on: the rented "Social Shorts"
cron job (``scripts/provision_bl_client.py``, ``AGENT_SOURCES["shorts"]`` sets no toolsets)
keeps it, a saved list that names it keeps it, an explicit empty list gets no plugin toolset,
and the shared metrics never export its names.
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

    def test_cron_default_gets_it(self, loaded_plugin_manager):
        """What the rented "Social Shorts" job relies on: no enabled_toolsets, cron's default."""
        assert "shorts" in toolsets._get_platform_tools({}, "cron")

    def test_explicit_list_naming_it_keeps_it(self, loaded_plugin_manager):
        config = {"platform_toolsets": {"cron": ["shorts", "file"]}}
        assert "shorts" in toolsets._get_platform_tools(config, "cron")

    def test_explicit_list_without_it_keeps_todays_answer(self, loaded_plugin_manager):
        """Today's answer, unchanged: a saved list that does not name it still gets it, because a
        plugin toolset is on by default until unchecking records it in ``known_plugin_toolsets``."""
        config = {"platform_toolsets": {"cron": ["file"]}}
        assert "shorts" in toolsets._get_platform_tools(config, "cron")

    def test_explicit_empty_list_gets_no_shorts(self, loaded_plugin_manager):
        config = {"platform_toolsets": {"cron": []}}
        assert "shorts" not in toolsets._get_platform_tools(config, "cron")

    def test_shared_metrics_never_name_it(self, loaded_plugin_manager):
        assert "shorts" not in toolsets.BUILTIN_TOOLSET_NAMES
        assert "shorts_render" not in toolsets.BUILTIN_TOOL_NAMES

    def test_plugin_toolsets_list_it(self, loaded_plugin_manager):
        """``hermes tools`` shows it as a plugin toolset."""
        assert "shorts" in [key for key, _label, _description in plugins_mod.get_plugin_toolsets()]
