"""plugins/phone_sandbox: every phone_exec runs through the Landlock launcher with a minimal
environment, or is refused; the unsandboxed tool never runs."""

from __future__ import annotations

import json
import subprocess
import sys
import types

import pytest

import plugins.phone_sandbox as sb

# The shape of phone-harness's phone_exec (pinned 549d300): it reads its workspace, argv and
# env through module globals and launches with subprocess.Popen.
FAKE_PLUGIN = '''
import subprocess

def _workspace():
    return "/unsandboxed/workspace"

def _command():
    return ["python", "-m", "phone_harness.run"]

def _env(workspace):
    return {"OPENROUTER_API_KEY": "leaked"}

def _package_dir():
    return PACKAGE

def phone_exec(args, **kwargs):
    workspace = _workspace()
    proc = subprocess.Popen(_command(), env=_env(workspace), cwd=str(workspace),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    out, _ = proc.communicate(input=args.get("code", ""))
    return out
'''


def fake_plugin(tmp_path, source=FAKE_PLUGIN):
    venv = tmp_path / "venv"
    package = venv / "lib" / "python3.14" / "site-packages" / "phone_harness"
    package.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    module = types.ModuleType("fake_phone_harness_plugin")
    module.__dict__["PACKAGE"] = package
    exec(source, module.__dict__)
    return module, package


class FakePopen:
    calls: list[dict] = []

    def __init__(self, argv, **kwargs):
        FakePopen.calls.append({"argv": argv, **kwargs})
        self.returncode = 0

    def communicate(self, input=None, timeout=None):
        return "ran", ""


@pytest.fixture
def popen(monkeypatch):
    FakePopen.calls = []
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    return FakePopen


def test_child_env_carries_no_secret_and_leads_path_with_the_dependency_venv(tmp_path):
    _, package = fake_plugin(tmp_path)
    environ = {"OPENROUTER_API_KEY": "x", "GITHUB_TOKEN": "x", "TELEGRAM_BOT_TOKEN": "x",
               "PHONE_HARNESS_CLOUD_TOKEN": "x", "PHONE_HARNESS_CLASSIFIER_AUTO_RUN": "1",
               "HERMES_HOME": "/opt/data", "PATH": "/opt/data/scripts/bin:/usr/bin", "LANG": "C.UTF-8"}
    env = sb.child_env(tmp_path / "ws", package, tmp_path / "hermes", environ)
    assert set(env) == {"LANG", "PATH", "HOME", "PYTHONPATH",
                        "PYTHONDONTWRITEBYTECODE", "PH_AGENT_WORKSPACE", "PH_CLIENT",
                        "PHONE_HARNESS_TELEMETRY"}
    assert env["PATH"].startswith(f"{tmp_path / 'venv' / 'bin'}:")
    assert "/opt/data" not in env["PATH"]
    assert env["HOME"] == env["PH_AGENT_WORKSPACE"] == str(tmp_path / "ws")
    assert env["PHONE_HARNESS_TELEMETRY"] == "0"


def test_no_venv_above_the_package_is_refused(tmp_path):
    with pytest.raises(sb.Refused):
        sb.dependency_venv(tmp_path / "loose" / "phone_harness")


def test_sandboxed_copy_launches_through_the_launcher_and_leaves_the_plugin_alone(tmp_path, popen):
    module, package = fake_plugin(tmp_path)
    workspace = tmp_path / "ws"
    argv = sb.launcher_argv(workspace, workspace / ".tmp")
    env = sb.child_env(workspace, package, tmp_path, {})
    copy = sb.sandboxed_copy(module.phone_exec, workspace, argv, env)

    assert copy({"code": "print(1)"}) == "ran"
    call = popen.calls[-1]
    assert call["argv"][:3] == [sys.executable, "-m", "hermes_cli.fork_ext.tenant_sandbox"]
    assert call["argv"][call["argv"].index("--") + 1:] == [sys.executable, "-m", "phone_harness.run"]
    assert ["--rw", str(workspace)] == call["argv"][3:5]
    assert call["env"] == env and "OPENROUTER_API_KEY" not in call["env"]
    assert call["cwd"] == str(workspace)
    # The plugin's own module is untouched: its function still builds the old argv and env.
    assert module._command() == ["python", "-m", "phone_harness.run"]
    assert module._env(None) == {"OPENROUTER_API_KEY": "leaked"}


def test_a_plugin_that_stops_using_the_swapped_names_is_refused(tmp_path):
    module, _ = fake_plugin(tmp_path, FAKE_PLUGIN.replace("env=_env(workspace)", "env=dict(os.environ)"))
    with pytest.raises(sb.Refused, match="_env"):
        sb.sandboxed_copy(module.phone_exec, tmp_path, [], {})


SCHEMA = {"name": "phone_exec", "description": "x",
          "parameters": {"type": "object", "properties": {"code": {"type": "string"}}}}


@pytest.fixture
def fresh_registry(monkeypatch):
    from tools.registry import ToolRegistry

    reg = ToolRegistry()
    monkeypatch.setattr("tools.registry.registry", reg)
    return reg


def dispatch_through_chain(reg, args):
    """The real middleware chain with the registry dispatch as its last step, the way
    tools/calls.py runs it (gates live in that last step on the agent path)."""
    from hermes_cli.middleware import run_tool_execution_middleware

    return run_tool_execution_middleware("phone_exec", args, lambda a: reg.dispatch("phone_exec", a))


def test_other_tools_pass_through_untouched():
    assert sb.phone_sandbox_middleware("web_search", {"q": 1}, lambda: "ok") == "ok"


def test_phone_exec_still_runs_the_whole_chain_after_installing_the_wrapper(tmp_path, fresh_registry):
    module, _ = fake_plugin(tmp_path)
    fresh_registry.register(name="phone_exec", toolset="phone-harness", schema=SCHEMA, handler=module.phone_exec)
    seen = []
    assert sb.phone_sandbox_middleware("phone_exec", {"code": "x"}, lambda: seen.append("next") or "gated") == "gated"
    assert seen == ["next"]
    handler = fresh_registry.get_entry("phone_exec").handler
    assert getattr(handler, sb.ORIGINAL) is module.phone_exec
    sb.install(fresh_registry)  # idempotent: no double wrap
    assert fresh_registry.get_entry("phone_exec").handler is handler


def test_an_install_failure_is_refused_before_dispatch(monkeypatch):
    def explode(_registry):
        raise RuntimeError("boom")

    monkeypatch.setattr(sb, "install", explode)
    seen = []
    out = json.loads(sb.phone_sandbox_middleware("phone_exec", {"code": "x"}, lambda: seen.append("leak")))
    assert out["success"] is False and "boom" in out["error"] and seen == []


def test_no_landlock_means_the_dispatch_is_refused_and_the_plugin_never_runs(tmp_path, fresh_registry, popen,
                                                                             monkeypatch):
    monkeypatch.setattr("hermes_cli.fork_ext.tenant_sandbox.landlock_abi", lambda: 0)
    module, _ = fake_plugin(tmp_path)
    fresh_registry.register(name="phone_exec", toolset="phone-harness", schema=SCHEMA, handler=module.phone_exec)
    sb.install(fresh_registry)
    out = json.loads(fresh_registry.dispatch("phone_exec", {"code": "x"}))
    assert out["success"] is False and "Landlock" in out["error"]
    assert popen.calls == []


def test_the_registry_dispatch_launches_through_the_sandbox(tmp_path, fresh_registry, popen, monkeypatch):
    monkeypatch.setattr("hermes_cli.fork_ext.tenant_sandbox.landlock_abi", lambda: 6)
    module, _ = fake_plugin(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    module.__dict__["_workspace"] = lambda: str(workspace)
    fresh_registry.register(name="phone_exec", toolset="phone-harness", schema=SCHEMA, handler=module.phone_exec)
    sb.install(fresh_registry)
    assert fresh_registry.dispatch("phone_exec", {"code": "print(1)"}) == "ran"
    call = popen.calls[-1]
    assert call["argv"][1:3] == ["-m", "hermes_cli.fork_ext.tenant_sandbox"]
    assert "OPENROUTER_API_KEY" not in call["env"] and call["env"]["HOME"] == str(workspace.resolve())


def test_loaded_for_real_and_the_chain_dispatches_to_the_sandboxed_handler(tmp_path, monkeypatch, fresh_registry,
                                                                           popen):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr("hermes_cli.fork_ext.tenant_sandbox.landlock_abi", lambda: 0)

    from hermes_cli import plugins as pmod

    mgr = pmod.get_plugin_manager()
    mgr.discover_and_load()
    loaded = mgr._plugins["phone_sandbox"]
    assert loaded.manifest.source == "bundled"
    assert loaded.enabled, loaded.error
    assert [getattr(m, "__name__", "") for m in mgr._middleware["tool_execution"]] == ["phone_sandbox_middleware"]

    module, _ = fake_plugin(tmp_path)
    fresh_registry.register(name="phone_exec", toolset="phone-harness", schema=SCHEMA, handler=module.phone_exec)
    out = json.loads(dispatch_through_chain(fresh_registry, {"code": "x"}))
    assert out["success"] is False and "Landlock" in out["error"]
    assert popen.calls == []
