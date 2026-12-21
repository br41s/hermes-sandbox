"""Approvals for irreversible steps are read from the gateway's own message
store, never from the agent's word: an agent that would publish without
approval would also claim it had approval. Only a user message counts; the
Telegram adapter only admits allowlisted senders (TELEGRAM_ALLOWED_USERS /
group allowlists), which is what makes a user message the owner's.

Built for the Flow shorts; meant for the Prospector send gate too.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


def find(pattern: str, *, chat_id: str, after: float, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """The first owner message matching ``pattern`` in the chat, after ``after``; None when unheard.

    Reads the profile's session store read-only, through the storage layer
    (``persistence_assembly``); a missing or unreadable store is "no approval",
    never an exception.
    """
    if db_path is None:
        from hermes_constants import get_hermes_home

        db_path = get_hermes_home() / "state.db"
    if not db_path.exists():
        return None
    try:
        return _first_match(db_path, re.compile(pattern, re.IGNORECASE), str(chat_id), after)
    except Exception:  # an unreadable store is "no approval"; the traceback says why
        logger.warning("approval check on %s failed", db_path, exc_info=True)
        return None


_PAGE = 200


def _first_match(db_path: Path, rx: re.Pattern, chat_id: str, after: float) -> Optional[dict[str, Any]]:
    from persistence.conversation.messages import TranscriptRead, TranscriptView
    from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow
    from persistence import SessionId
    from persistence_assembly import open_persistence_reader

    query = SessionQuery(sources=("telegram",), include_children=True, include_hidden=True,
                         include_subagents=True, include_archived=True, project_compression_tips=False,
                         order=SessionOrder.LAST_ACTIVE)
    best: Optional[dict[str, Any]] = None
    with open_persistence_reader(db_path) as store:
        offset = 0
        while True:
            entries = store.sessions.list_sessions(query, SessionWindow(limit=_PAGE, offset=offset))
            older = False
            for entry in entries:
                row = entry.as_list_row()
                last_active = row.get("last_active")
                if isinstance(last_active, (int, float)) and last_active <= after:
                    older = True  # newest first: nothing below this one was active after the mark
                    break
                if str(row.get("chat_id") or "") != chat_id:
                    continue
                session_id = SessionId(str(row.get("id")))
                for message in store.messages.read_transcript(session_id, TranscriptRead(view=TranscriptView.ALL)):
                    wire = message.as_wire_row()
                    content, timestamp = wire.get("content"), wire.get("timestamp")
                    if (wire.get("role") != "user" or not isinstance(content, str)
                            or not isinstance(timestamp, (int, float)) or timestamp <= after):
                        continue
                    if rx.search(content):
                        # Rows are chronological, so this is the session's first match.
                        if best is None or timestamp < best["at"]:
                            best = {"text": content[:300], "at": timestamp, "session_id": session_id}
                        break
            if older or len(entries) < _PAGE:
                return best
            offset += _PAGE


def phrase(verb: str, target: str) -> str:
    """The regex for "<verb> <target>" as a whole phrase.

    Neither side may continue into another word or hyphenated piece, so
    "publica 2026-11-14_es-seo" does NOT match target "2026-11-14_es-seo-local".
    """
    return rf"(?<![\w-]){re.escape(verb)}\s+{re.escape(target)}(?![\w-])"
