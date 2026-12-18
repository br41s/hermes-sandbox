"""WordPress customers' business rules for their AI assistant, stored by Hermes (fork-owned).

The connect flow's rules questionnaire writes each rental profile's rules here with
:func:`save`, and the served knowledge (:mod:`hermes_cli.bl_knowledge.service`) reads them with
:func:`load` and adds them to every payload as ``business_rules``. One record per profile in the
state file ``bl_business_rules.json`` under HERMES_HOME, written through the rental webhook's
lock and atomic 0600 save. Nothing here logs rule text.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any, Mapping, Optional

from hermes_cli import bl_rental_webhook as rental

FILENAME = "bl_business_rules.json"
LIMITS = {
    "sells": 500,
    "orders_how": 500,
    "payment": 300,
    "handoff": 500,
    "never_promise": 300,
    "notes": 1500,
}
TEXT_FIELDS = tuple(LIMITS)
FIELDS = ("sells", "takes_orders", "orders_how", "payment", "handoff", "never_promise", "notes")

_PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
_TRUE_STRINGS = frozenset({"1", "on", "true", "yes"})

_log = logging.getLogger(__name__)


def normalize(raw: Mapping[str, Any]) -> dict:
    """A clean copy of ``raw`` with all seven fields, each text cut to its limit."""
    out: dict[str, Any] = {}
    for field in FIELDS:
        value = raw.get(field)
        if field == "takes_orders":
            if value is True:
                out[field] = True
            elif isinstance(value, str):
                out[field] = value.strip().lower() in _TRUE_STRINGS
            else:
                out[field] = False
            continue
        if not isinstance(value, str):
            out[field] = ""
            continue
        text = value.replace("\r\n", "\n").replace("\r", "\n")
        text = _CONTROL_RE.sub("", text).strip()
        out[field] = text[:LIMITS[field]].strip()
    return out


def is_empty(rules: Mapping) -> bool:
    """True when every text field is blank and ``takes_orders`` is False."""
    return not rules.get("takes_orders") and all(not rules.get(field) for field in TEXT_FIELDS)


def load(profile: str) -> Optional[dict]:
    """The profile's stored rules, normalized, or None when there is no record."""
    state = rental._load_state(FILENAME)
    profiles = state.get("profiles")
    record = profiles.get(profile) if isinstance(profiles, dict) else None
    if not isinstance(record, Mapping):
        return None
    rules = normalize(record)
    return None if is_empty(rules) else rules


async def save(profile: str, raw: Mapping[str, Any], now: Optional[float] = None) -> Optional[dict]:
    """Store or clear one profile's rules. Returns the stored rules, or None when cleared."""
    if not isinstance(profile, str) or profile == "default" or not _PROFILE_RE.match(profile):
        raise ValueError("profile must be a named lower-case profile")
    rules = normalize(raw)
    empty = is_empty(rules)
    async with rental._state_lock:
        state = rental._load_state(FILENAME)
        profiles = state.get("profiles")
        if not isinstance(profiles, dict):
            profiles = {}
            state["profiles"] = profiles
        if empty:
            profiles.pop(profile, None)
        else:
            profiles[profile] = {**rules, "updated_at": int(now or time.time())}
        rental._save_state(FILENAME, state)
    _log.info("business rules: %s for %s", "cleared" if empty else "saved", profile)
    return None if empty else rules
