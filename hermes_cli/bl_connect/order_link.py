"""The signed link that opens the connect page for one paid order (fork-owned).

``/conectar?o=<token>``. BigLobster mints it after payment (its success page and the
confirmation e-mail) with the secret it already shares with this engine for the rental
webhook, ``BL_RENTAL_WEBHOOK_SECRET``; ``scripts/bl_connect_link.py`` mints one by hand.

    token   = b64url(payload JSON) "." b64url(HMAC-SHA256(secret, "bl-connect.v1." + b64url(payload)))
    payload = {"order_id", "slug", "client_name", "agents": [...], "exp": unix time,
               optional "email", "runs_per_week" (1-7), "lang" ("es" | "en"),
               "manual": [...], "site_launch": true}

``lang`` is the language every page of the flow renders in (Spanish without it). ``manual``
lists the order's agents this page does not set up, as BigLobster's SKU without ``agent-`` and
``-anual`` (``chat-assistant``): the last page tells the customer we activate those ourselves.
``site_launch`` (the free website of BigLobster's pack offer) replaces the site step with the
Site Launch questionnaire and provisions a blank pool instance (``site_launch.py``); its
``agents`` are bl-site agents. A link without these fields works exactly as before.

The prefix in the signed text keeps a connect token from ever verifying as a webhook body,
or the other way round. The page trusts nothing in the link it cannot check: the agents are
re-checked against what the platform offers, and the slug against existing profiles.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any, Optional

SECRET_ENV_VAR = "BL_RENTAL_WEBHOOK_SECRET"
_SIGNED_PREFIX = b"bl-connect.v1."
_REQUIRED = ("order_id", "slug", "client_name", "agents", "exp")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _secret() -> Optional[bytes]:
    value = os.environ.get(SECRET_ENV_VAR, "").strip()
    return value.encode() if value else None


def _signature(secret: bytes, body: str) -> str:
    return _b64(hmac.new(secret, _SIGNED_PREFIX + body.encode("ascii"), hashlib.sha256).digest())


def mint(payload: dict[str, Any], secret: Optional[bytes] = None) -> str:
    """A token for ``payload``. Raises when the secret is unset or a required key is missing."""
    secret = secret or _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    missing = [key for key in _REQUIRED if key not in payload]
    if missing:
        raise ValueError(f"order link payload is missing {', '.join(missing)}")
    body = _b64(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return f"{body}.{_signature(secret, body)}"


def peek_lang(token: Optional[str]) -> str:
    """The ``lang`` a token asks for, read WITHOUT checking it: only to word the page that says
    the link is no good. ``"en"`` or ``"es"``, never anything taken further from the token."""
    try:
        payload = json.loads(_unb64(str(token or "").split(".")[0][:4096]).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return "es"
    return "en" if isinstance(payload, dict) and payload.get("lang") == "en" else "es"


def verify(token: str, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """The payload of a genuine, unexpired token; None for anything else, without saying why.

    With no secret configured every token is refused, as the webhook refuses every request.
    """
    secret = _secret()
    if not secret or not isinstance(token, str) or token.count(".") != 1 or len(token) > 4096:
        return None
    body, signature = token.split(".")
    if not hmac.compare_digest(signature.encode("ascii", "replace"), _signature(secret, body).encode("ascii")):
        return None
    try:
        payload = json.loads(_unb64(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or any(key not in payload for key in _REQUIRED):
        return None
    if not isinstance(payload["agents"], list) or not isinstance(payload["exp"], (int, float)):
        return None
    if payload["exp"] < (time.time() if now is None else now):
        return None
    return payload
