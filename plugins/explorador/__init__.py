"""The Explorador's registries — bundled, auto-loaded.

Registers one tool, ``explorador_registro``, into the ``explorador`` toolset. Until
2026-12-19 the Explorador kept these files by running free-form Python through
``phone_exec``, which can read every secret in the pod; that route is closed (the
``plugin_rule:phone_exec`` always-approval is gone), and this tool is the job's only
sanctioned way to write on the server. It touches exactly two files in the
profile's workspace and nothing else (``plugins/explorador/registry.py``). The job
still has ``phone_exec`` for the phone itself; a helpers-only script runs unattended
under the plugin's bypassable classifier, so that residual path is documented in
``ops/phone.md``, not closed by this tool.

The toolset is explicit-only, like ``plugins/bl_site``: no platform turns it on by
itself, so only a job that names ``explorador`` in its own ``enabled_toolsets`` gets it.
"""

from __future__ import annotations

from plugins.explorador.registry import REGISTRO_SCHEMA, handle_registro


def register(ctx) -> None:
    """Register the registry tool. Called once by the plugin loader."""
    ctx.register_tool(
        name="explorador_registro",
        toolset="explorador",
        schema=REGISTRO_SCHEMA,
        handler=handle_registro,
        check_fn=lambda: True,
        emoji="🗂️",
        default_platforms=("explicit-only",),
    )
