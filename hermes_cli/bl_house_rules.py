"""The rules texts of ``/reglas``, served to the lead bot (fork-owned).

BigLobster's and Shoroban's, for the chat and for Ali. Every other customer writes theirs in the
connect flow or in their site's panel. The original is ``scripts/whatsapp-lead-bot/negocio/<name>.md``,
from the checkout at ``private_files`` when it has one; what is saved here wins over it. The text in
force travels in the registry the bot fetches every minute (``bl_chat_registry.py``, key ``rules``).
A customer's own rules, once their site publishes them, win over both. One state file per name.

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
from hermes_cli.fork_ext.private_files import source_path

_log = logging.getLogger(__name__)

NAME = "biglobster"
# The stem the bot's own registry entry names in ``businessRules``, and who it is.
NAMES = {NAME: "BigLobster", "shoroban": "Shoroban"}
SOURCES = Path(project_root_str()) / "scripts" / "whatsapp-lead-bot" / "negocio"
# What every assistant shares, BigLobster's included. It is only shown here. Ali's lives in the private prompts.
CHAT_SOURCE = SOURCES.parent / "src" / "assistant.js"
VOICE_SOURCE = "voz/agents/base.md"
_CHAT_PARTS = ("SYSTEM_PROMPT_PREAMBLE", "SYSTEM_PROMPT_HEADER", "ORDER_RULES", "SYSTEM_PROMPT_CLOSING", "FOLLOWUP_PROMPT")
# The whole text goes into every chat turn and every call. The lead bot refuses more
# (MAX_PANEL_RULES in scripts/whatsapp-lead-bot/src/business.js): keep them equal.
MAX_CHARS = 20_000
MAX_VERSIONS = 20
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
CHANGED = "El texto ha cambiado desde que abriste la página. Copia lo tuyo, recarga y vuelve a guardar."


class Refused(ValueError):
    """Not saved; the message is for the owner."""


def filename(name: str) -> str:
    return "bl_house_rules.json" if name == NAME else f"bl_house_rules_{name}.json"


def load(name: str = NAME) -> dict:
    """``{"text", "updated_at", "source", "history"}`` or ``{}``. RuntimeError when the file is there
    but unreadable, so a corrupt file never sends the bot back to old prices nor is overwritten."""
    state = rental._load_state(filename(name))
    if not state and (rental._hermes_home() / filename(name)).exists():
        raise RuntimeError(f"{filename(name)} exists but could not be read")
    return state


def served() -> dict[str, str]:
    """What the lead bot gets: ``{name: text}``, the edited text or else the original. RuntimeError
    when one cannot be read: the bot then keeps the last ones it got."""
    try:
        return {name: current(load(name), name) for name in NAMES}
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"a rules text could not be read ({type(exc).__name__})") from exc


def original(name: str = NAME) -> str:
    root = Path(project_root_str())
    path = source_path(str(SOURCES.relative_to(root) / f"{name}.md"), root) if SOURCES.is_relative_to(root) else SOURCES / f"{name}.md"
    return path.read_text(encoding="utf-8-sig").strip()


def common_chat() -> str:
    """The chat's common rules, read from the bot's own source so there is no second copy to keep."""
    source = CHAT_SOURCE.read_text(encoding="utf-8-sig")
    parts = [re.search(rf"^(?:export )?const {name} = `(.*?)`;$", source, re.DOTALL | re.MULTILINE) for name in _CHAT_PARTS]
    if not all(parts):
        raise ValueError(f"{CHAT_SOURCE.name} no longer holds every one of {', '.join(_CHAT_PARTS)}")
    return "\n\n".join(part.group(1) for part in parts if part)


def common_voice() -> str:
    """Ali's common script, without the notes for whoever edits the file."""
    script = source_path(VOICE_SOURCE, Path(project_root_str())).read_text(encoding="utf-8-sig").partition("\n## Prompt\n")[2]
    return re.sub(r"^<!-- .*? -->\n", "", script, flags=re.MULTILINE).strip()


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


def current(state: dict, name: str = NAME) -> str:
    return state.get("text") or original(name)


async def store(text: Optional[str], base: str, name: str = NAME) -> None:
    """Replace the text (None: back to the original), keeping the old one. ``base`` is the hash of
    the text the owner was looking at: a save over someone else's change is refused."""
    async with rental._state_lock:
        state = load(name)
        now = current(state, name)
        if digest(now) != base:
            raise Refused(CHANGED)
        source = original(name)
        if text is not None and text == now:
            return
        history = [{"text": now, "until": int(time.time())}, *(state.get("history") or [])][:MAX_VERSIONS]
        rental._save_state(filename(name), {"text": text, "updated_at": int(time.time()), "source": digest(source), "history": history})
    _log.info("house rules of %s: %s", name, "saved" if text is not None else "back to the original")
