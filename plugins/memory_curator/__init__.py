"""Memory curator as a plugin: the ``hermes memory-curator`` CLI plus its periodic idle digest.

It lives here, not in core, so the fork does not patch upstream's ``hermes_cli/main.py``,
``hermes_cli/cli_tui_runtime_mixin.py`` and ``gateway/run.py`` to wire one feature: the plugin
surface (``ctx.register_cli_command`` + ``ctx.register_idle_task``) already reaches both the
``hermes`` argparse tree and every host that polls idle tasks. The engine itself
(``agent/memory_curator.py``) and the CLI shell (``hermes_cli/memory_curator.py``) stay where
they are, unchanged.

The idle task runs on the launch (default) profile only, as the removed gateway chore did; the
curator's own config (``memory_curator.enabled``, ``interval_hours``, ``min_idle_hours``) is the
real gate inside ``maybe_run_memory_curator``.
"""

from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

# The description ``hermes memory-curator --help`` showed when main.py wired the subparser itself.
_DESCRIPTION = (
    "The memory curator is an auxiliary-model background task that mines recent "
    "sessions for unsaved corrections and resolved errors and writes a proposal "
    "digest. Slice 1 is read-only: it never writes to memory. Opt-in via "
    "memory_curator.enabled.")


def _on_default_profile() -> bool:
    """True when the bound home is the root (default) home, not a served profile's.

    Published API only (``hermes_constants``): the same test ``hermes_cli.profiles``
    ``get_active_profile_name() == "default"`` makes, which a plugin may not import.
    """
    from hermes_constants import get_default_hermes_root, get_hermes_home
    return get_hermes_home().resolve() == get_default_hermes_root().resolve()


def _idle_digest(run) -> Optional[str]:
    """Idle-task body: a read-only digest pass on the default (launch) profile only.

    Rented/client profiles never run it even with ``memory_curator.enabled`` set, matching the
    launch-profile-only gateway chore this replaces. Returns the run summary for the idle-task
    state, or None when the curator did not run.
    """
    try:
        from agent.memory_curator import maybe_run_memory_curator
    except ImportError as exc:  # an unimportable engine must not break the idle poll
        logger.debug("memory-curator idle task skipped: %s", exc)
        return None
    if not _on_default_profile():
        return None
    result = maybe_run_memory_curator(
        idle_for_seconds=run.idle_for_seconds,
        on_digest=lambda msg: logger.info("memory-curator: %s", msg),
        background=False,
    )
    if isinstance(result, dict) and isinstance(result.get("summary"), str):
        return result["summary"]
    return None


def _setup_cli(parser) -> None:
    """Attach the subcommands; the CLI shell imports argparse handlers lazily itself."""
    from hermes_cli.memory_curator import register_cli
    register_cli(parser)


def register(ctx) -> None:
    """Register the CLI command and the idle digest. Called once by the plugin loader."""
    ctx.register_cli_command(
        "memory-curator",
        help="Read-only memory lesson digest — run, status, show",
        setup_fn=_setup_cli,
        description=_DESCRIPTION,
    )
    # 1h interval / no idle wait: the curator's own config is the real gate inside
    # maybe_run_memory_curator; a larger interval here would only delay the check.
    ctx.register_idle_task("digest", _idle_digest, interval_hours=1, min_idle_hours=0,
                           first_run="immediate")
