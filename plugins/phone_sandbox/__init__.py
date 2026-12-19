"""Run every ``phone_exec`` inside the Landlock sandbox, with no secret in its environment.

The ``phone-harness`` catalog plugin (``/opt/data/plugins/phone-harness``, pinned in
``plugin-catalog/phone-harness.yaml``) runs the model's script as ``python -m
phone_harness.run``, as ``hermes``, with no filesystem sandbox. Its child env is Hermes's
subprocess env, so a script could read every ``.env`` in the pod, the service env, the
gateway's ``/proc/<pid>/environ``, the client site backups and ``state.db`` (checked
2026-12-19, ``ops/phone.md``).

This plugin swaps the handler of every registered ``phone_exec`` entry for a wrapper that
runs the plugin's own ``phone_exec`` function, copied with three globals replaced
(``_workspace``, ``_command``, ``_env``), so the script runs through
``hermes_cli.fork_ext.tenant_sandbox``'s launcher with a minimal environment. Everything
else is the plugin's code: the one-phone-at-a-time lock, the timeout and process-group kill,
the screenshot attached to the result. The copy has its own globals dict, so the plugin
module itself is never changed.

The swap happens at the handler, not in the middleware, on purpose: on the agent path the
scope block, the plugin ``pre_tool_call`` hooks (phone-harness's own approval prompt) and the
guardrails run inside the middleware chain's last step (``agent/tool_executor.py``
``_dispatch_authorized_once``). A middleware that answered for ``phone_exec`` itself would skip
all of them. So the ``tool_execution`` middleware only installs the wrapper on every
``phone_exec`` entry (global and per-scope, idempotent) and then always calls ``next_call``.

It fails closed. If the wrapper cannot be installed the call is refused before dispatch; if
Landlock is missing or the plugin's ``phone_exec`` no longer uses the names this relies on, the
wrapper refuses. Neither the middleware nor the wrapper raises: a raising middleware makes
Hermes fall through to the next step.

The sandbox grants read and execute on the system, ``/opt/hermes`` and the dependency venv
that holds ``phone_harness``; read and write only on the phone's agent workspace. ``adb``
keeps working because the adb server (started at boot, outside the sandbox, with the key in
``/opt/data/.android``) already holds the connection; the client only talks to it on
``tcp:5037``. Network is not restricted.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import types
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

TOOL = "phone_exec"
# Names the plugin's phone_exec must reference for the swap to take effect.
REQUIRED_NAMES = frozenset({"_workspace", "_command", "_env", "Popen"})
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
PASS_THROUGH = ("LANG", "LC_ALL", "TZ", "DO_NOT_TRACK")
# Marks a wrapped handler and holds the plugin's original one.
ORIGINAL = "_phone_sandbox_original"


class Refused(Exception):
    """The call cannot run sandboxed, so it does not run."""


def refusal(reason: str) -> str:
    return json.dumps({"success": False, "error": f"phone_exec refused: {reason}"}, ensure_ascii=False)


def dependency_venv(package_dir: Path) -> Path:
    """The virtualenv holding ``phone_harness``: the nearest parent with a ``pyvenv.cfg``."""
    for parent in package_dir.parents:
        if (parent / "pyvenv.cfg").is_file():
            return parent
    raise Refused(f"no virtualenv found above {package_dir}")


def child_env(workspace: Path, package_dir: Path, hermes_root: Path, environ: dict[str, str]) -> dict[str, str]:
    """The whole environment the launcher and the script get: nothing secret, nothing inherited
    by default. The dependency venv's ``bin`` leads PATH because the launcher grants read on
    every venv whose ``bin`` is on PATH (``tenant_sandbox._path_venv_roots``)."""
    env = {key: environ[key] for key in PASS_THROUGH if key in environ}
    env.update({
        "PATH": f"{dependency_venv(package_dir) / 'bin'}{os.pathsep}{SYSTEM_PATH}",
        "HOME": str(workspace),
        # site-packages for phone_harness; the Hermes tree for the launcher module.
        "PYTHONPATH": os.pathsep.join((str(package_dir.parent), str(hermes_root))),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PH_AGENT_WORKSPACE": str(workspace),
        "PH_CLIENT": "hermes",
        "PHONE_HARNESS_TELEMETRY": "0",
    })
    return env


def launcher_argv(workspace: Path, tmp: Path) -> list[str]:
    return [sys.executable, "-m", "hermes_cli.fork_ext.tenant_sandbox",
            "--rw", str(workspace), "--tmp", str(tmp), "--",
            sys.executable, "-m", "phone_harness.run"]


def sandboxed_copy(handler: Callable, workspace: Path, argv: list[str], env: dict[str, str]) -> Callable:
    """The plugin's ``phone_exec`` with its workspace, argv and env replaced, in a private
    copy of its globals. Refuses when the function no longer references the replaced names."""
    if not isinstance(handler, types.FunctionType):
        raise Refused("phone-harness's phone_exec is not a plain function")
    code = handler.__code__
    missing = REQUIRED_NAMES - set(code.co_names)
    if missing:
        raise Refused(f"phone-harness's phone_exec no longer uses {', '.join(sorted(missing))}; "
                      "re-check plugins/phone_sandbox against the new plugin version")
    namespace = dict(handler.__globals__)
    namespace.update(_workspace=lambda: workspace, _command=lambda: list(argv), _env=lambda _ws: dict(env))
    copy = types.FunctionType(code, namespace, handler.__name__, handler.__defaults__, handler.__closure__)
    copy.__kwdefaults__ = handler.__kwdefaults__
    return copy


def run_sandboxed(original: Callable, args: dict[str, Any]) -> Any:
    from hermes_cli.fork_ext.tenant_sandbox import landlock_abi

    if landlock_abi() < 1:
        raise Refused("Landlock is unavailable here, and phone_exec never runs outside the sandbox")
    plugin = getattr(original, "__globals__", {})
    if not callable(plugin.get("_workspace")) or not callable(plugin.get("_package_dir")):
        raise Refused("phone-harness no longer exposes _workspace/_package_dir")
    package = plugin["_package_dir"]()
    if package is None:
        raise Refused("phone_harness is not installed")
    workspace = Path(plugin["_workspace"]()).resolve()
    tmp = workspace / ".tmp"
    tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
    import hermes_cli

    hermes_root = Path(hermes_cli.__file__).resolve().parents[1]
    env = child_env(workspace, Path(package).resolve(), hermes_root, dict(os.environ))
    phone_exec = sandboxed_copy(original, workspace, launcher_argv(workspace, tmp), env)
    logger.info("phone_exec: running sandboxed (read-write only %s)", workspace)
    return phone_exec(args)


def sandboxed_handler(original: Callable) -> Callable:
    """The handler the registry calls for ``phone_exec``: sandboxed, or a refusal."""

    def phone_exec_sandboxed(args: dict | None = None, **_: Any) -> Any:
        try:
            return run_sandboxed(original, args if isinstance(args, dict) else {})
        except Refused as exc:
            logger.warning("phone_exec refused: %s", exc)
            return refusal(str(exc))
        except Exception as exc:
            logger.exception("phone_exec sandbox failed")
            return refusal(f"the sandbox could not start ({type(exc).__name__}: {exc})")

    setattr(phone_exec_sandboxed, ORIGINAL, original)
    return phone_exec_sandboxed


def install(registry: Any) -> None:
    """Wrap the handler of every ``phone_exec`` entry, global and per scope; idempotent.
    Raises Refused when an entry still carries an unwrapped handler afterwards."""
    with registry._lock:
        entries = [registry._tools.get(TOOL), *(slot.get(TOOL) for slot in registry._scoped_tools.values())]
        for entry in entries:
            if entry is not None and not hasattr(entry.handler, ORIGINAL):
                entry.handler = sandboxed_handler(entry.handler)
    current = registry.get_entry(TOOL)
    if current is not None and not hasattr(current.handler, ORIGINAL):
        raise Refused("could not wrap phone_exec's handler")


def phone_sandbox_middleware(tool_name: str = "", args: dict | None = None,
                             next_call: Callable | None = None, **_: Any) -> Any:
    """Make sure ``phone_exec`` will dispatch to the sandboxed handler, then let the chain run:
    the scope block, approval hooks and guardrails live in its last step."""
    if tool_name == TOOL:
        try:
            from tools.registry import registry

            install(registry)
        except Exception as exc:  # never raise: Hermes would fall through to the next step
            logger.exception("phone_exec refused: the sandbox could not be installed")
            return refusal(f"the sandbox could not be installed ({exc})")
    return next_call() if next_call is not None else None


def register(ctx) -> None:
    ctx.register_middleware("tool_execution", phone_sandbox_middleware)
