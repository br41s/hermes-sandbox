"""Give the assistant its reading key for a bl-site website (fork-owned).

The lead bot answers only from the site's own ``GET /api/knowledge``, which is off (404) until the
site holds a token. Nothing gave a bl-site site one, so on 2026-12-25 the first automatic chat
handed «qué vendes» to a person: it had nothing to read. WordPress never had the gap: Hermes serves
its knowledge and ``chat.entry_for`` writes the token.

``sweep`` works on the bot's registry, not on orders, so it covers the chat, a receptionist with no
chat, and entries written before this existed. For each enabled entry without a token: the profile's
own token (``chat.knowledge_token``) is saved on the site through its panel, proved with one read,
and only then written to the entry. An entry that already has a token is never touched.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from hermes_cli import bl_chat_registry
from hermes_cli.bl_connect import chat, domain

_log = logging.getLogger(__name__)

SITE_KEY = "knowledge_api_token"
ERRORS_TO_ALERT = 2


def _read_status(url: str, token: str) -> int:
    """What the site answers the assistant. The search, not the whole payload, which can be large."""
    return domain._json_call("GET", f"{url}/api/knowledge/search?q=a&limit=1",
                             headers={"Authorization": f"Bearer {token}"})[0]


def give(profile: str, site_url: str) -> tuple[Optional[str], str]:
    """``(token, "")`` once the site answers to it, else ``(None, what went wrong)``. Blocking."""
    url = site_url.rstrip("/")
    token = chat.knowledge_token(profile)
    if _read_status(url, token) == 200:  # saved on an earlier round
        return token, ""
    panel, problem = chat._panel_token({"profile": profile}, url, "")
    if panel is None:
        return None, problem
    status, saved = domain._json_call("POST", f"{url}/api/site/texts", {SITE_KEY: token},
                                      {"Authorization": f"Bearer {panel}"})
    if status != 200 or not (isinstance(saved, dict) and saved.get("success")):
        return None, f"saving the assistant's reading key at {url} answered {status}"
    status = _read_status(url, token)
    if status == 200:
        return token, ""
    if status == 404:  # an older site accepts the call and ignores the key
        return None, f"{url} needs bl-site-package 1.53.2 for its assistant to read it"
    if status == 401:
        return None, f"{url} has a KNOWLEDGE_API_TOKEN of its own; put that one in the registry by hand"
    return None, f"{url}/api/knowledge answered {status}"


async def sweep() -> list[str]:
    """One round over the entries without a token; the CEO's alerts, once per entry."""
    alerts = []
    for account, profile, site_url in await bl_chat_registry.without_knowledge():
        try:
            token, problem = await asyncio.to_thread(give, profile, site_url)
        except (OSError, ValueError) as exc:  # the profile's .env could not be written
            token, problem = None, f"{type(exc).__name__}: {str(exc)[:200]}"
        failures = await bl_chat_registry.set_knowledge(account, profile, token)
        if token is None:
            _log.warning("knowledge for account %s (%s): %s", account, profile, problem)
            if failures == ERRORS_TO_ALERT:
                alerts.append(f"⚠️ The assistant of {profile} (Chatwoot account {account}) cannot read its website "
                              f"and hands every question to a person: {problem}. Retried every round.")
    return alerts
