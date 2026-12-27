"""The limits the owner changes on ``/control/ajustes`` (fork-owned).

They used to live only in Coolify, where a change needs a stop and a start of Hermes. What is saved
here wins over the environment and counts from the next read, so the running agents see it. Only a
name of ``SETTINGS``, with a value it allows, is ever saved or used: never a key, and nothing here
publishes or writes to a customer by itself.

``owner_settings.json`` sits in the home of the profile it rules. The only one with a page is the main
profile's; a customer's agents read their own home and so never see it.

    {"values": {"FLOW_MAX_PER_DAY": "3"}, "history": [{"name", "before", "after", "at"}]}
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import NamedTuple, Optional

from hermes_constants import get_hermes_home
from utils import atomic_json_write

_log = logging.getLogger(__name__)

FILENAME = "owner_settings.json"
MAX_HISTORY = 100


class Choice(NamedTuple):
    value: str
    words: str


def _numbers(first: int, last: int) -> tuple[Choice, ...]:
    return tuple(Choice(str(n), str(n)) for n in range(first, last + 1))


# YouTube's daily quota is 10,000 units and an upload costs 1,600, shared with the studio's shorts.
SETTINGS: dict[str, tuple[Choice, ...]] = {
    "FLOW_MAX_PER_DAY": _numbers(0, 4),
    "FLOW_PACK_LANGS": (Choice("es,en", "Español e inglés"), Choice("es", "Solo español"), Choice("en", "Solo inglés")),
    "SHORTS_YOUTUBE_PRIVACY": (Choice("public", "Público"), Choice("unlisted", "Oculto, solo con el enlace"), Choice("private", "Privado")),
    "SHORTS_CRITIC": (Choice("on", "Encendido"), Choice("off", "Apagado")),
    "SHORTS_CRITIC_MIN": _numbers(1, 9),
    "SOCIAL_REPLIES_MAX_PER_DAY": _numbers(0, 40),
    "SOCIAL_DMS_MAX_PER_DAY": _numbers(0, 40),
}


class Refused(ValueError):
    """Not saved; the message is for the owner."""


def words(name: str, value: str) -> str:
    return next((c.words for c in SETTINGS.get(name, ()) if c.value == value), value)


def load(home: Optional[Path] = None) -> dict:
    """The file, or ``{}``. RuntimeError when it is there but unreadable, so it is never overwritten."""
    path = (home or get_hermes_home()) / FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("values"), dict) and isinstance(data.get("history"), list):
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        pass
    raise RuntimeError(f"{path} exists but could not be read")


def _allowed(name: str, value: object) -> bool:
    return any(c.value == value for c in SETTINGS.get(name, ()))


def value(name: str, home: Optional[Path] = None) -> Optional[str]:
    """What the owner chose, or None: then the environment rules, as it always did."""
    if name not in SETTINGS:
        return None
    try:
        found = load(home).get("values", {}).get(name)
    except RuntimeError:
        _log.warning("The owner's settings could not be read; %s comes from the environment", name)
        return None
    return found if _allowed(name, found) else None


def save(name: str, new: Optional[str], base: str, before: str, home: Optional[Path] = None) -> None:
    """Set ``name``, or with None give it back to the environment. ``base`` is what the owner saw
    chosen here when the page was made ("" for nothing); ``before`` is the value that was in force."""
    if name not in SETTINGS or (new is not None and not _allowed(name, new)):
        raise Refused("Ese valor no es de los que se pueden elegir, así que no he cambiado nada.")
    try:
        state = load(home)
    except RuntimeError as exc:
        raise Refused("No he podido leer los ajustes guardados, así que no he cambiado nada.") from exc
    values = dict(state.get("values", {}))
    if (values.get(name) or "") != base:
        raise Refused("Ese ajuste ha cambiado desde que abriste la página. Míralo otra vez antes de cambiarlo.")
    if (new or "") == base:
        return
    if new is None:
        values.pop(name)
    else:
        values[name] = new
    entry = {"name": name, "before": before, "after": new, "at": int(time.time())}
    atomic_json_write((home or get_hermes_home()) / FILENAME,
                      {"values": values, "history": [entry, *state.get("history", [])][:MAX_HISTORY]}, mode=0o600)
    _log.info("owner setting %s: %s", name, "saved" if new is not None else "back to the environment")
