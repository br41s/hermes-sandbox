"""Server-side state of a customer going through the connect page (fork-owned).

One entry per browser session, keyed by a random id that lives only in an HttpOnly cookie,
in ``bl_connect_sessions.json`` under HERMES_HOME, 0600 and written atomically, like the
rental webhook's own state files: it holds the customer's Application Password and
OpenRouter key between steps. A session ends 24 hours after it started; a finished one keeps
only what the done page shows.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any, Optional

from hermes_cli.bl_rental_webhook import _load_state, _save_state

FILENAME = "bl_connect_sessions.json"
COOKIE = "bl_connect"
MAX_AGE_SECONDS = 24 * 3600

# Read-decide-write on the file, within this process (FastAPI runs the handlers on one loop).
lock = asyncio.Lock()


def _live(sessions: dict, now: float) -> dict:
    return {sid: s for sid, s in sessions.items()
            if isinstance(s, dict) and now - s.get("created", 0) < MAX_AGE_SECONDS}


def load(session_id: Optional[str]) -> Optional[dict[str, Any]]:
    """The session for a cookie value, or None (unknown, expired, or no cookie)."""
    if not session_id:
        return None
    return _live(_load_state(FILENAME), time.time()).get(session_id)


def save(session_id: str, session: dict[str, Any]) -> None:
    """Store ``session``, dropping expired ones on the way."""
    sessions = _live(_load_state(FILENAME), time.time())
    sessions[session_id] = session
    _save_state(FILENAME, sessions)


def start(order: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """A new session for a verified order link: ``(cookie value, session)``."""
    session = {
        "created": int(time.time()),
        "order": order,
        "csrf": secrets.token_urlsafe(24),
        "step": "site",
        "attempts": 0,
    }
    return secrets.token_urlsafe(32), session
