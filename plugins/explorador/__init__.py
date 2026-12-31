"""The Explorador's registries and proposals — bundled, auto-loaded.

``explorador_propuesta`` (``propuestas.py``) decides which of its proposals need the owner, and two
pieces go with it (``decisiones.py``): a hook for his «sí D7» in Telegram, and a middleware that stops the
board's own review step. ``textos.py`` checks what it writes for others before the phone may type it, and
``informe.py`` compares its report with what the run did. All do nothing until ``scripts/setup_explorador_job.py`` switches them on.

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

from plugins.explorador import decisiones, informe, propuestas, textos
from plugins.explorador.registry import REGISTRO_SCHEMA, handle_registro


def register(ctx) -> None:
    """Register the tools and hooks. Called once by the plugin loader."""
    ctx.register_tool(
        name="explorador_registro",
        toolset="explorador",
        schema=REGISTRO_SCHEMA,
        handler=handle_registro,
        check_fn=lambda: True,
        emoji="🗂️",
        default_platforms=("explicit-only",),
    )
    ctx.register_tool(
        name="explorador_propuesta",
        toolset="explorador",
        schema=propuestas.SCHEMA,
        handler=propuestas.handle,
        check_fn=propuestas.active,
        emoji="🙋",
        default_platforms=("explicit-only",),
    )
    ctx.register_hook("post_gateway_admission", decisiones.on_message)
    ctx.register_hook("post_tool_call", informe.record)
    ctx.register_hook("transform_llm_output", informe.compare)
    ctx.register_middleware("tool_execution", decisiones.own_board_middleware)
    ctx.register_middleware("tool_execution", decisiones.review_step_middleware)
    ctx.register_middleware("tool_execution", textos.unchecked_text_middleware)
