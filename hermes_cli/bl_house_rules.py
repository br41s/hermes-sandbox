"""BigLobster's own rules for its chat and for Ali, as edited by the owner on ``/reglas`` (fork-owned).

A customer edits theirs in their site's panel; biglobster.top has none, so its text lived only in
``scripts/whatsapp-lead-bot/negocio/biglobster.md`` and every change was a deploy of the lead bot.
What is saved here travels in the registry the bot already fetches every minute
(``bl_chat_registry.py``, key ``rules``) and wins over that file, which stays as the fallback.

The page is ``bl_house_rules_page.py``. Rule text is never logged.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from pathlib import Path
from typing import Optional

from hermes_cli import bl_rental_webhook as rental
from hermes_cli._startup_fast import project_root_str

_log = logging.getLogger(__name__)

FILENAME = "bl_house_rules.json"
NAME = "biglobster"  # the stem the bot's own registry entry names in ``businessRules``
SOURCE = Path(project_root_str()) / "scripts" / "whatsapp-lead-bot" / "negocio" / f"{NAME}.md"
# The whole text goes into every chat turn and every call. The lead bot refuses more
# (MAX_PANEL_RULES in scripts/whatsapp-lead-bot/src/business.js): keep them equal.
MAX_CHARS = 20_000
MAX_VERSIONS = 20
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class Refused(ValueError):
    """Not saved; the message is for the owner."""


def load() -> dict:
    """``{"text", "updated_at", "source", "history"}`` or ``{}``. RuntimeError when the file is there
    but unreadable, so a corrupt file never sends the bot back to old prices nor is overwritten."""
    state = rental._load_state(FILENAME)
    if not state and (rental._hermes_home() / FILENAME).exists():
        raise RuntimeError(f"{FILENAME} exists but could not be read")
    return state


def served() -> dict[str, str]:
    """What the lead bot gets: ``{"biglobster": text}``, or nothing while the file rules."""
    text = load().get("text")
    return {NAME: text} if isinstance(text, str) and text.strip() else {}


def original() -> str:
    return SOURCE.read_text(encoding="utf-8-sig").strip()


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def clean(raw: str) -> str:
    """The text as it is stored, or Refused saying what to change."""
    text = _CONTROL_RE.sub("", raw.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not text:
        raise Refused("El texto está vacío. Sin reglas, el chat y Ali no sabrían qué ofrecer.")
    if len(text) > MAX_CHARS:
        raise Refused(f"El texto tiene {len(text)} caracteres y el máximo es {MAX_CHARS}.")
    # The marks that delimit the prompt this text is put into (voz/agents/build_prompt.py and
    # buildKnowledgeBlock in the lead bot).
    for line in text.split("\n"):
        if re.match(r"#{1,2}\s", line):
            raise Refused(f"Usa «###» o «####» en los títulos, no «#» ni «##»: «{line[:60]}».")
        if line.startswith("==="):
            raise Refused(f"Una línea no puede empezar por «===»: «{line[:60]}».")
    if "{{" in text or "}}" in text:
        raise Refused("El texto no puede llevar «{{» ni «}}».")
    return text


def current(state: dict) -> str:
    return state.get("text") or original()


async def store(text: Optional[str], base: str) -> None:
    """Replace the text (None: back to the original), keeping the old one. ``base`` is the hash of
    the text the owner was looking at: a save over someone else's change is refused."""
    async with rental._state_lock:
        state = load()
        now = current(state)
        if digest(now) != base:
            raise Refused("El texto ha cambiado desde que abriste la página. Copia lo tuyo, recarga y vuelve a guardar.")
        source = original()
        if text is not None and text == now:
            return
        history = [{"text": now, "until": int(time.time())}, *(state.get("history") or [])][:MAX_VERSIONS]
        rental._save_state(FILENAME, {"text": text, "updated_at": int(time.time()), "source": digest(source), "history": history})
    _log.info("house rules: %s", "saved" if text is not None else "back to the original")
