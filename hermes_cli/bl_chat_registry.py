"""The lead bot's per-customer registry, served by Hermes (fork-owned).

The Chat Assistant's bot (``scripts/whatsapp-lead-bot``, wa.biglobster.top) used to read every
customer from one env blob, so each new customer meant a hand edit and a restart. Now the connect
flow records each customer here with :func:`upsert`, and the bot fetches
``GET /api/bl/chat/registry`` every minute and merges it under its own local registry, which wins
(``tasks/site-launch-step8-chat-design.md``, Contract 1).

The entries hold each customer's OpenRouter key and bot tokens, so:

- The route is public (the bot has no dashboard login) and its signature is the boundary:
  ``X-BL-Chat-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>`` over ``"<t>.GET.<path>"``, keyed on
  ``BL_CHAT_REGISTRY_SECRET``. Missing or malformed header, |now - t| > 300 s, a wrong HMAC, or a
  secret unset or shorter than 32 characters: 401, the same body for every reason.
- The state file is 0600 under HERMES_HOME, written through the rental webhook's lock and atomic
  save. A file that exists but cannot be read is never treated as empty: the route answers 503
  (the bot keeps its last good copy) and :func:`upsert` refuses instead of overwriting it.
- Nothing here logs an entry or a key. Validation errors name keys, never values.
- ``telegram`` is refused: it is BigLobster's own account only, kept in the bot's local registry.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
from typing import Any, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from hermes_cli import bl_house_rules
from hermes_cli import bl_rental_webhook as rental

SECRET_ENV_VAR = "BL_CHAT_REGISTRY_SECRET"
MIN_SECRET_LENGTH = 32
SIGNATURE_HEADER = "X-BL-Chat-Signature"
REGISTRY_PATH = "/api/bl/chat/registry"
MAX_SKEW_SECONDS = 300
REGISTRY_FILENAME = "bl_chat_registry.json"

# Exactly the shape scripts/whatsapp-lead-bot/src/registry.js documents for a customer. The
# account id is the map key, never a field: the bot fills chatwootAccountId in from the key.
_STRING_KEYS = frozenset({
    "siteUrl", "knowledgeUrl", "knowledgeToken", "openrouterApiKey", "alertEmail", "companyName",
    "webhookSecret", "agentBotToken", "businessRules", "voiceWebhookSecret",
})
_BOOL_KEYS = frozenset({"enabled", "answersPricing", "voiceLive", "voiceMemory"})
# The receptionist's keys belong to ``bl_connect/voice.py``: the chat's ``upsert`` keeps them.
VOICE_KEYS = ("voiceWebhookSecret", "voiceLive", "voiceMemory")
MIN_VOICE_SECRET_LENGTH = 32  # registry.js refuses a shorter one
ALLOWED_KEYS = _STRING_KEYS | _BOOL_KEYS
_HTTPS_KEYS = ("siteUrl", "knowledgeUrl")

_SIGNATURE_RE = re.compile(r"^t=(\d{1,12}),v1=([0-9a-fA-F]{64})$")
_ACCOUNT_ID_RE = re.compile(r"^[1-9][0-9]{0,11}$")
_NO_STORE = {"Cache-Control": "no-store"}

_log = logging.getLogger(__name__)
router = APIRouter()


# ---------------------------------------------------------------------------
# Write API (the connect flow's provisioning)
# ---------------------------------------------------------------------------

def _account_key(account_id: Any) -> str:
    valid_type = isinstance(account_id, (int, str)) and not isinstance(account_id, bool)
    key = str(account_id).strip() if valid_type else ""
    if not _ACCOUNT_ID_RE.match(key):
        raise ValueError("account_id must be a positive Chatwoot account id")
    return key


def _is_https_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme == "https" and bool(parts.hostname)


def validate_entry(entry: Any) -> dict:
    """A copy of ``entry`` when it is a valid registry entry, else ValueError naming the key."""
    if not isinstance(entry, dict):
        raise ValueError("entry must be an object")
    if "telegram" in entry:
        raise ValueError("telegram is BigLobster's own account only; never set it for a customer")
    unknown = sorted(str(k) for k in entry if k not in ALLOWED_KEYS)
    if unknown:
        raise ValueError(f"unknown keys: {', '.join(unknown)}")
    for key, value in entry.items():
        if key in _STRING_KEYS and not isinstance(value, str):
            raise ValueError(f"{key} must be a string")
        if key in _BOOL_KEYS and not isinstance(value, bool):
            raise ValueError(f"{key} must be true or false")
    if "siteUrl" not in entry:
        raise ValueError("siteUrl is required")
    for key in _HTTPS_KEYS:
        if key in entry and not _is_https_url(entry[key]):
            raise ValueError(f"{key} must be an https URL")
    if not entry.get("openrouterApiKey", "").strip():
        raise ValueError("openrouterApiKey is required")
    if "voiceWebhookSecret" in entry and len(entry["voiceWebhookSecret"]) < MIN_VOICE_SECRET_LENGTH:
        raise ValueError(f"voiceWebhookSecret must be at least {MIN_VOICE_SECRET_LENGTH} characters")
    return dict(entry)


def _load_registry() -> dict:
    """The state file's content; RuntimeError when the file exists but could not be read, so a
    corrupt file is never served as empty nor overwritten with one entry. Caller holds the lock."""
    state = rental._load_state(REGISTRY_FILENAME)
    if not isinstance(state.get("entries"), dict):
        if (rental._hermes_home() / REGISTRY_FILENAME).exists():
            raise RuntimeError(f"{REGISTRY_FILENAME} exists but could not be read")
        state = {"entries": {}}
    return state


async def upsert(profile: str, account_id: Any, entry: dict) -> None:
    """Record or replace the bot's entry for one Chatwoot account. Await it; never call it while
    already holding ``rental._state_lock`` (asyncio locks are not reentrant). The receptionist's
    keys (``VOICE_KEYS``) already on the entry stay unless ``entry`` sets them itself."""
    if not isinstance(profile, str) or not profile.strip():
        raise ValueError("profile is required")
    key = _account_key(account_id)
    clean = validate_entry(entry)
    async with rental._state_lock:
        state = _load_registry()
        old = (state["entries"].get(key) or {}).get("entry")
        if isinstance(old, dict):
            clean = {**{k: old[k] for k in VOICE_KEYS if k in old}, **clean}
        state["entries"][key] = {"profile": profile.strip(), "entry": clean, "updated_at": int(time.time())}
        rental._save_state(REGISTRY_FILENAME, state)


async def set_voice(profile: str, account_id: Any, fields: dict) -> None:
    """Set the receptionist's keys (``VOICE_KEYS`` only) on the existing entry of ``profile``'s
    account. ``voiceLive: True`` removes the key (the bot reads a missing one as live). ValueError
    when there is no such entry, or it belongs to another profile."""
    if set(fields) - set(VOICE_KEYS):
        raise ValueError(f"only {', '.join(VOICE_KEYS)} can be set here")
    key = _account_key(account_id)
    async with rental._state_lock:
        state = _load_registry()
        item = state["entries"].get(key)
        if not isinstance(item, dict) or not isinstance(item.get("entry"), dict) or item.get("profile") != profile:
            raise ValueError(f"no registry entry of {profile} for account {key}")
        entry = {**item["entry"], **fields}
        if entry.get("voiceLive") is True:
            entry.pop("voiceLive")
        item.update(entry=validate_entry(entry), updated_at=int(time.time()))
        rental._save_state(REGISTRY_FILENAME, state)


async def set_site_url(profile: str, site_url: str) -> int:
    """Point every entry of ``profile`` at ``site_url``: the customer-domain step, once the site
    answers on its own domain. How many entries changed (0 when the chat is not set up yet: its
    entry is written later from the profile's ``BL_SITE_URL``, already the new one)."""
    if not _is_https_url(site_url):
        raise ValueError("site_url must be an https URL")
    async with rental._state_lock:
        state = _load_registry()
        changed = 0
        for item in state["entries"].values():
            if not isinstance(item, dict):  # skipped, as the read route skips it
                continue
            entry = item.get("entry")
            if item.get("profile") == profile and isinstance(entry, dict) and entry.get("siteUrl") != site_url:
                entry["siteUrl"] = site_url
                item["updated_at"] = int(time.time())
                changed += 1
        if changed:
            rental._save_state(REGISTRY_FILENAME, state)
    return changed


async def without_knowledge() -> list[tuple[str, str, str]]:
    """``(account id, profile, siteUrl)`` of every enabled entry the bot cannot read the site for:
    no ``knowledgeToken``. ``bl_connect/knowledge.py`` gives each one."""
    async with rental._state_lock:
        entries = _load_registry()["entries"]
    return [(key, item["profile"], item["entry"]["siteUrl"]) for key, item in entries.items()
            if isinstance(item, dict) and item.get("profile") and isinstance(item.get("entry"), dict)
            and item["entry"].get("siteUrl") and item["entry"].get("enabled", True)
            and not item["entry"].get("knowledgeToken")]


async def assistants() -> list[dict]:
    """Who has an assistant here, by name: ``{"account", "profile", "name", "site_url", "platform"}``
    of every enabled entry. No key. RuntimeError when the registry cannot be read."""
    async with rental._state_lock:
        entries = _load_registry()["entries"]
    found = []
    for key, item in entries.items():
        entry = item.get("entry") if isinstance(item, dict) else None
        if not isinstance(entry, dict) or not item.get("profile") or not entry.get("enabled", True):
            continue
        # Hermes serves a WordPress customer's knowledge, and keeps their rules; a bl-site keeps its own.
        ours = entry.get("knowledgeUrl", "").partition("?")[0].endswith("/api/bl/knowledge")
        found.append({"account": key, "profile": item["profile"], "name": entry.get("companyName") or item["profile"],
                      "site_url": entry.get("siteUrl", ""), "platform": "wordpress" if ours else "bl-site"})
    return sorted(found, key=lambda a: a["name"].lower())


async def set_knowledge(account_id: Any, profile: str, token: Optional[str]) -> int:
    """Write ``token`` on ``profile``'s entry, unless it got one meanwhile; ``None`` records a failed
    round instead. How many rounds have failed in a row (kept beside the entry, never served)."""
    key = _account_key(account_id)
    async with rental._state_lock:
        state = _load_registry()
        item = state["entries"].get(key)
        if not isinstance(item, dict) or not isinstance(item.get("entry"), dict) or item.get("profile") != profile:
            return 0  # removed while the site was being asked
        if token is None:
            item["knowledge_failures"] = item.get("knowledge_failures", 0) + 1
        else:
            item.pop("knowledge_failures", None)
            if not item["entry"].get("knowledgeToken"):
                item.update(entry=validate_entry({**item["entry"], "knowledgeToken": token}),
                            updated_at=int(time.time()))
        rental._save_state(REGISTRY_FILENAME, state)
        return item.get("knowledge_failures", 0)


async def set_enabled(profile: str, enabled: bool) -> int:
    """Switch every entry of ``profile`` on or off: the bot answers nothing for a disabled one. A
    customer who cancelled (``bl_offboarding.py``). How many entries the profile has."""
    async with rental._state_lock:
        state = _load_registry()
        mine = [i for i in state["entries"].values()
                if isinstance(i, dict) and i.get("profile") == profile and isinstance(i.get("entry"), dict)]
        for item in mine:
            item["entry"]["enabled"] = enabled
            item["updated_at"] = int(time.time())
        if mine:
            rental._save_state(REGISTRY_FILENAME, state)
    return len(mine)


async def remove(account_id: Any) -> None:
    """Drop one account's entry; nothing happens when there is none."""
    key = _account_key(account_id)
    async with rental._state_lock:
        state = _load_registry()
        if state["entries"].pop(key, None) is not None:
            rental._save_state(REGISTRY_FILENAME, state)


# ---------------------------------------------------------------------------
# Read route (the lead bot)
# ---------------------------------------------------------------------------

def _secret() -> Optional[str]:
    # The service's own secret, from the web process's env like BL_OPS_RUNNER_SECRET: a request
    # from the bot runs in no profile's secret scope, and under multiplex get_env_value refuses that.
    secret = os.environ.get(SECRET_ENV_VAR, "").strip()
    return secret if len(secret) >= MIN_SECRET_LENGTH else None


def _signature_ok(header: str, secret: Optional[str], now: float, signed: str = f"GET.{REGISTRY_PATH}") -> bool:
    if not secret:
        return False
    match = _SIGNATURE_RE.match(header or "")
    if not match:
        return False
    stamp, provided = match.group(1), match.group(2).lower()
    if abs(now - int(stamp)) > MAX_SKEW_SECONDS:
        return False
    message = f"{stamp}.{signed}".encode()
    expected = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided.encode(), expected.encode())


def served_entries(state: dict) -> dict:
    """``{accountId: entry}`` as the bot gets it: only the entry, only the documented keys."""
    out = {}
    for key, record in (state.get("entries") or {}).items():
        entry = record.get("entry") if isinstance(record, dict) else None
        if isinstance(entry, dict):
            # A customer's bot quotes the prices their own site publishes; the bot still hands a price
            # question over when the site carries none. Only an explicit false keeps them quiet.
            out[key] = {"answersPricing": True, **{k: v for k, v in entry.items() if k in ALLOWED_KEYS}}
    return out


def registry_version(entries: dict, rules: Optional[dict] = None) -> str:
    """Changes with anything the bot must pick up: it ignores a body whose version it already has."""
    canonical = json.dumps({"entries": entries, "rules": rules} if rules else entries, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@router.get(REGISTRY_PATH)
async def chat_registry(request: Request):
    if not _signature_ok(request.headers.get(SIGNATURE_HEADER, ""), _secret(), time.time()):
        return JSONResponse(status_code=401, content={"status": "refused"}, headers=_NO_STORE)
    try:
        async with rental._state_lock:
            state = _load_registry()
            rules = bl_house_rules.served()
    except RuntimeError as exc:
        # The bot keeps its last good registry; the file needs a person, not an empty answer.
        _log.error("chat registry: %s; serving 503", exc)
        return JSONResponse(status_code=503, content={"status": "unavailable"}, headers=_NO_STORE)
    entries = served_entries(state)
    body = {"version": registry_version(entries, rules), "entries": entries, **({"rules": rules} if rules else {})}
    return JSONResponse(content=body, headers=_NO_STORE)
