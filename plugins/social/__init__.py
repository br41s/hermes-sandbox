"""Facebook Page and Instagram community inbox — bundled, auto-loaded.

Registers one tool, ``social_inbox``, into the ``social`` toolset. It replaces
the third-party service another bot used to read and answer comments: the
Graph API is spoken directly from ``plugins/shorts/social/meta.py``.

Three safety rails (see ``plugins/social/inbox.py``): replies stay in shadow
mode until ``SOCIAL_REPLY_MODE=live``, a comment is never answered twice (the
ledger remembers every id it touched), and a daily cap bounds how many live
replies a run can make.
"""

from __future__ import annotations

from plugins.social.inbox import (
    SOCIAL_INBOX_SCHEMA,
    check_social_available,
    handle_social_inbox,
)


# Off on every platform unless a job names the toolset: only BigLobster's Community cron job asks
# for it. Upstream has no "default off" flag for plugin toolsets yet (ops/upstream-decoupling.md,
# wave 3), so it defaults on only for a platform no surface has, like plugins/bl_site. This used to
# be a ``social`` entry in upstream's ``tools/toolsets.py`` ``_DEFAULT_OFF_TOOLSETS``.
EXPLICIT_ONLY = ("explicit-only",)


def register(ctx) -> None:
    """Register the social inbox tool. Called once by the plugin loader."""
    ctx.register_tool(
        name="social_inbox",
        toolset="social",
        default_platforms=EXPLICIT_ONLY,
        schema=SOCIAL_INBOX_SCHEMA,
        handler=handle_social_inbox,
        check_fn=check_social_available,
        emoji="💬",
    )
