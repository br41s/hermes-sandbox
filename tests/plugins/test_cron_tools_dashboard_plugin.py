"""Tests for the bundled cron-tools dashboard plugin (plugins/cron-tools/dashboard).

The plugin carries the fork's "Copy to profile" and "Export backup" features in
their own dashboard tab, so upstream's CronPage stays untouched. It is a
dashboard-only plugin: no plugin.yaml, no backend — copying uses upstream's own
``POST /api/cron/jobs?profile=<target>``. These tests pin that the dashboard's
discovery reads its manifest as a bundled tab, and that the bundle it points at
is really there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hermes_cli import web_server_dashboard
from hermes_cli.plugins import get_bundled_plugins_dir


@pytest.fixture
def discovered(tmp_path, monkeypatch):
    """The bundled dashboard plugins discovered from this checkout's ``plugins/``."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return {
        plugin["name"]: plugin
        for plugin in web_server_dashboard._discover_dashboard_plugins(
            [(get_bundled_plugins_dir(), "bundled")]
        )
    }


def test_cron_tools_is_a_bundled_dashboard_tab(discovered):
    plugin = discovered["cron-tools"]
    assert plugin["source"] == "bundled"
    assert plugin["label"] == "Cron tools"
    assert plugin["tab"]["path"] == "/cron-tools"
    assert plugin["tab"]["position"] == "after:cron"


def test_cron_tools_has_no_backend_and_its_bundle_exists(discovered):
    plugin = discovered["cron-tools"]
    assert plugin["has_api"] is False
    entry = Path(plugin["_dir"]) / plugin["entry"]
    assert entry.is_file(), f"plugin entry missing: {entry}"
