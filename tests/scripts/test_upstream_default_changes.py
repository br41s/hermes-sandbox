"""Tests for scripts/upstream_default_changes.py — config defaults upstream changed.

Regression for v1.0.8, which turned ``plugins.auto_apply`` on with no conflict and no failing
test: the change must be found from upstream's own DEFAULT_CONFIG, listed first as turning
something on, and marked when the fork pins the key anyway.
"""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "upstream_default_changes.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("upstream_default_changes", _SCRIPT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


@pytest.mark.parametrize(("old", "new", "on"), [
    (False, True, True), (0, 24, True), ("manual", "auto", True), (None, "x", True), ("", "x", True),
    (True, False, False), ("auto", "manual", False), (20, 250, False), (False, False, False),
])
def test_turned_on(mod, old, new, on):
    assert mod.turned_on(old, new) is on


def test_changes_orders_turned_on_first_and_marks_pins(mod):
    old = {"plugins": {"auto_apply": False, "interval": 24}, "goals": {"max_turns": 20}, "gone": 1}
    new = {"plugins": {"auto_apply": True, "interval": 24}, "goals": {"max_turns": 250},
           "lsp": {"install_strategy": "manual"}, "fresh": {"enabled": True}}
    rows = mod.changes(old, new, pinned={"plugins.auto_apply"})
    assert [r["key"] for r in rows] == ["plugins.auto_apply", "fresh.enabled", "goals.max_turns", "gone",
                                        "lsp.install_strategy"]
    assert mod.describe(rows[0]) == "ON plugins.auto_apply: false → true (pinned by the fork)"
    assert mod.describe(rows[1]) == "ON fresh.enabled: new, defaults to true"
    assert mod.describe(rows[2]) == "goals.max_turns: 20 → 250"
    assert mod.describe(rows[3]) == "gone: removed (was 1)"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, text=True, encoding="utf-8",
                          capture_output=True).stdout.strip()


def test_defaults_are_read_from_each_revisions_own_code(mod, tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "user.name", "t")
    pkg = tmp_path / "hermes_cli"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "config_defaults.py").write_text('DEFAULT_CONFIG = {"plugins": {"auto_apply": False}}\n',
                                            encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "old")
    _git(tmp_path, "tag", "old")
    (pkg / "config_defaults.py").write_text('DEFAULT_CONFIG = {"plugins": {"auto_apply": True}}\n',
                                            encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "new")
    monkeypatch.setattr(mod, "REPO", tmp_path)
    rows = mod.changes(mod.defaults_at("old"), mod.defaults_at("HEAD"), pinned=set())
    assert [mod.describe(r) for r in rows] == ["ON plugins.auto_apply: false → true"]
