"""Tests for the memory_curator plugin.

Covers the bundled plugin at ``plugins/memory_curator/``:

  * the manifest: ``kind: backend`` so it auto-loads, ``name: memory_curator``.
  * ``register(ctx)``: exactly one CLI command (``memory-curator``) and one idle task
    (``digest``, every hour, no idle wait, immediate first run).
  * the CLI setup hook builds the real ``status`` / ``run`` subcommands.
  * ``_idle_digest``: the launch-profile-only gate and the ``background=False`` digest call.
  * bundled discovery through ``PluginManager.discover_and_load`` with no opt-in.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from hermes_cli.plugins_idle_tasks import IdleTaskRun

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = REPO_ROOT / "plugins" / "memory_curator"


def _plugin():
    """The bundled plugin module under test."""
    import plugins.memory_curator as mod

    return mod


def _run(idle_for_seconds: float = 60.0) -> IdleTaskRun:
    return IdleTaskRun(name="digest", idle_for_seconds=idle_for_seconds,
                       last_run_at=None, run_count=0)


class _RecordingCtx:
    """The ``ctx`` surface the plugin uses, recording each registration."""

    def __init__(self):
        self.cli_commands: list[dict] = []
        self.idle_tasks: list[dict] = []

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self.cli_commands.append({
            "name": name, "help": help, "setup_fn": setup_fn,
            "handler_fn": handler_fn, "description": description,
        })

    def register_idle_task(self, name, fn, *, interval_hours, min_idle_hours=2.0, first_run="defer"):
        self.idle_tasks.append({
            "name": name, "fn": fn, "interval_hours": interval_hours,
            "min_idle_hours": min_idle_hours, "first_run": first_run,
        })


def _bind_home(monkeypatch, root, sub: str) -> None:
    """Root home is ``root``; the bound home is ``root/sub`` (a served profile) or the root itself."""
    import hermes_constants
    monkeypatch.setattr(hermes_constants, "get_default_hermes_root", lambda **_: root)
    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: root / sub if sub else root)


class TestMemoryCuratorPlugin:
    def test_manifest_is_a_bundled_backend(self):
        from hermes_cli.plugins_manifest import parse_manifest_file

        manifest = parse_manifest_file(PLUGIN_DIR / "plugin.yaml", PLUGIN_DIR, "bundled", "")
        assert manifest is not None
        assert manifest.name == "memory_curator"
        assert manifest.kind == "backend"

    def test_register_wires_one_cli_command_and_one_idle_task(self):
        ctx = _RecordingCtx()
        _plugin().register(ctx)

        assert [c["name"] for c in ctx.cli_commands] == ["memory-curator"]
        command = ctx.cli_commands[0]
        assert callable(command["setup_fn"])
        assert command["handler_fn"] is None
        assert command["description"]

        assert [t["name"] for t in ctx.idle_tasks] == ["digest"]
        task = ctx.idle_tasks[0]
        assert task["fn"] is _plugin()._idle_digest
        assert task["interval_hours"] == 1
        assert task["min_idle_hours"] == 0
        assert task["first_run"] == "immediate"

    def test_setup_fn_builds_the_real_subcommands(self):
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers().add_parser("memory-curator")
        _plugin()._setup_cli(sub)

        for verb in ("status", "run"):
            args = sub.parse_args([verb])
            assert callable(args.func), verb

    def test_idle_digest_never_runs_on_a_named_profile(self, tmp_path, monkeypatch):
        import agent.memory_curator as mc

        calls: list[dict] = []
        _bind_home(monkeypatch, tmp_path, "profiles/bl-shoroban")
        monkeypatch.setattr(mc, "maybe_run_memory_curator", lambda **kwargs: calls.append(kwargs))

        assert _plugin()._idle_digest(_run()) is None
        assert calls == []

    def test_idle_digest_runs_foreground_on_the_default_profile(self, tmp_path, monkeypatch):
        import agent.memory_curator as mc

        calls: list[dict] = []

        def _digest(**kwargs):
            calls.append(kwargs)
            return {"summary": "x"}

        _bind_home(monkeypatch, tmp_path, "")
        monkeypatch.setattr(mc, "maybe_run_memory_curator", _digest)

        assert _plugin()._idle_digest(_run()) == "x"
        assert len(calls) == 1
        assert calls[0]["background"] is False
        assert calls[0]["idle_for_seconds"] == 60.0

    def test_bundled_backend_loads_without_plugins_enabled(self, tmp_path, monkeypatch):
        hermes_home = tmp_path / ".hermes"
        hermes_home.mkdir()
        monkeypatch.setenv("HERMES_HOME", str(hermes_home))

        from hermes_cli import plugins as pmod

        manager = pmod.PluginManager()
        manager.discover_and_load()

        loaded = manager._plugins["memory_curator"]
        assert loaded.manifest.source == "bundled"
        assert loaded.manifest.kind == "backend"
        assert loaded.enabled, loaded.error
        assert not loaded.error
        # The wiring reached the manager: the CLI tree and the idle digest are live.
        assert manager._cli_commands["memory-curator"]["plugin"] == "memory_curator"
