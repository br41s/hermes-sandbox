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
``-anual`` (``product-sheet-writer``): the last page tells the customer we activate those ourselves.
``chat-assistant`` is the exception: in ``agents`` or in ``manual``, this page sets it up (``chat.py``);
``ai-receptionist`` is the other exception (set up by ``voice.py``).
``site_launch`` (the free website of BigLobster's pack offer) replaces the site step with the
Site Launch questionnaire and provisions a blank pool instance (``site_launch.py``); its
``agents`` are bl-site agents. A link without these fields works exactly as before.

The prefix in the signed text keeps a connect token from ever verifying as a webhook body,
or the other way round. The domain page's link (``/conectar/dominio?o=``, ``mint_domain``) is
signed the same way under its own prefix, ``bl-domain.v1.``, and carries only the order id, the
language and its expiry: it can never open ``/conectar``, nor a connect link the domain page. The
rules page's link (``/conectar/reglas?o=``, ``mint_rules``) is signed the same way under
``bl-rules.v1.`` and carries the same three fields: it opens neither ``/conectar`` nor
``/conectar/dominio``. The password page has two links of its own (``password.py``): the one in
the welcome e-mail (``mint_password``, ``bl-password.v1.``, same three fields), which can only
e-mail the second to the order's own address, and that second one (``mint_password_set``,
``bl-password-set.v1.``, an hour, plus ``iat``), which sets a new panel password once. The page trusts nothing in the link it cannot check: the agents are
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
_DOMAIN_PREFIX = b"bl-domain.v1."
_RULES_PREFIX = b"bl-rules.v1."
_PASSWORD_PREFIX = b"bl-password.v1."
_PASSWORD_SET_PREFIX = b"bl-password-set.v1."
_GOOGLE_PREFIX = b"bl-google.v1."
_GOOGLE_STATE_PREFIX = b"bl-google-state.v1."
_REQUIRED = ("order_id", "slug", "client_name", "agents", "exp")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _secret() -> Optional[bytes]:
    value = os.environ.get(SECRET_ENV_VAR, "").strip()
    return value.encode() if value else None


def _signature(secret: bytes, body: str, prefix: bytes = _SIGNED_PREFIX) -> str:
    return _b64(hmac.new(secret, prefix + body.encode("ascii"), hashlib.sha256).digest())


def mint(payload: dict[str, Any], secret: Optional[bytes] = None) -> str:
    """A token for ``payload``. Raises when the secret is unset or a required key is missing."""
    secret = secret or _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    missing = [key for key in _REQUIRED if key not in payload]
    if missing:
        raise ValueError(f"order link payload is missing {', '.join(missing)}")
    return _sign(payload, secret, _SIGNED_PREFIX)


def _sign(payload: dict[str, Any], secret: bytes, prefix: bytes) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    return f"{body}.{_signature(secret, body, prefix)}"


def _payload(token: Any, prefix: bytes, now: Optional[float]) -> Optional[dict[str, Any]]:
    """The payload of a token signed under ``prefix`` and not expired, else None."""
    secret = _secret()
    if not secret or not isinstance(token, str) or token.count(".") != 1 or len(token) > 4096:
        return None
    body, signature = token.split(".")
    if not hmac.compare_digest(signature.encode("ascii", "replace"), _signature(secret, body, prefix).encode("ascii")):
        return None
    try:
        payload = json.loads(_unb64(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("exp"), (int, float)):
        return None
    if payload["exp"] < (time.time() if now is None else now):
        return None
    return payload


def mint_domain(order_id: str, lang: str, exp: int, secret: Optional[bytes] = None) -> str:
    """The domain page's token for one provisioned order (``domain.link_for``)."""
    secret = secret or _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    return _sign({"order_id": order_id, "lang": "en" if lang == "en" else "es", "exp": int(exp)}, secret,
                 _DOMAIN_PREFIX)


def verify_domain(token: Any, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """``{"order_id", "lang", "exp"}`` of a genuine, unexpired domain token; None for anything else."""
    payload = _payload(token, _DOMAIN_PREFIX, now)
    if payload is None or not isinstance(payload.get("order_id"), str) or not payload["order_id"]:
        return None
    return payload


def mint_rules(order_id: str, lang: str, exp: int, secret: Optional[bytes] = None) -> str:
    """The rules page's token for one provisioned order (``rules.link_for``)."""
    secret = secret or _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    return _sign({"order_id": order_id, "lang": "en" if lang == "en" else "es", "exp": int(exp)}, secret,
                 _RULES_PREFIX)


def verify_rules(token: Any, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """``{"order_id", "lang", "exp"}`` of a genuine, unexpired rules token; None for anything else."""
    payload = _payload(token, _RULES_PREFIX, now)
    if payload is None or not isinstance(payload.get("order_id"), str) or not payload["order_id"]:
        return None
    return payload


def mint_password(order_id: str, lang: str, exp: int, secret: Optional[bytes] = None) -> str:
    """The welcome e-mail's password link for one order (``password.link_for``): it can only ask
    for the second link, e-mailed to the order's own address."""
    secret = secret or _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    return _sign({"order_id": order_id, "lang": "en" if lang == "en" else "es", "exp": int(exp)}, secret,
                 _PASSWORD_PREFIX)


def verify_password(token: Any, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """``{"order_id", "lang", "exp"}`` of a genuine, unexpired password-request token; else None."""
    payload = _payload(token, _PASSWORD_PREFIX, now)
    if payload is None or not isinstance(payload.get("order_id"), str) or not payload["order_id"]:
        return None
    return payload


def mint_password_set(order_id: str, lang: str, iat: float, exp: int, secret: Optional[bytes] = None) -> str:
    """The e-mailed link that sets a new panel password. ``iat`` (when it was minted) is what makes
    it single-use: ``password.py`` refuses it once a password was set after that moment."""
    secret = secret or _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    return _sign({"order_id": order_id, "lang": "en" if lang == "en" else "es", "iat": float(iat),
                  "exp": int(exp)}, secret, _PASSWORD_SET_PREFIX)


def verify_password_set(token: Any, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """``{"order_id", "lang", "iat", "exp"}`` of a genuine, unexpired password-set token; else None."""
    payload = _payload(token, _PASSWORD_SET_PREFIX, now)
    if payload is None or not isinstance(payload.get("order_id"), str) or not payload["order_id"] \
            or not isinstance(payload.get("iat"), (int, float)):
        return None
    return payload


def _mint_google(payload: dict[str, Any], prefix: bytes) -> str:
    secret = _secret()
    if not secret:
        raise RuntimeError(f"{SECRET_ENV_VAR} is not set.")
    return _sign(payload, secret, prefix)


def _verify_google(token: Any, prefix: bytes) -> Optional[dict[str, Any]]:
    """The payload when it names who signs in: ``owner`` or an ``order_id``, never both."""
    payload = _payload(token, prefix, None)
    if payload is None or (payload.get("owner") is True) == bool(payload.get("order_id")):
        return None
    return payload


def mint_google(payload: dict[str, Any]) -> str:
    """The link that starts a Search Console sign-in (``google_access.py``)."""
    return _mint_google(payload, _GOOGLE_PREFIX)


def verify_google(token: Any) -> Optional[dict[str, Any]]:
    return _verify_google(token, _GOOGLE_PREFIX)


def mint_google_state(payload: dict[str, Any]) -> str:
    """The ``state`` Google hands back; ``bind`` ties it to the browser that started."""
    return _mint_google(payload, _GOOGLE_STATE_PREFIX)


def verify_google_state(token: Any) -> Optional[dict[str, Any]]:
    return _verify_google(token, _GOOGLE_STATE_PREFIX)


def renew(token: Any, exp: int) -> Optional[str]:
    """The same signed order link with a new ``exp``: for a link this server signed, expired or
    not (a mail the order sweep sends the customer, e.g. ``voice.py`` when the number is due).
    None for anything it did not sign."""
    payload = _payload(token, _SIGNED_PREFIX, 0)  # 0: an expired link is still ours
    if payload is None or any(key not in payload for key in _REQUIRED):
        return None
    return mint({**payload, "exp": int(exp)})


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
    payload = _payload(token, _SIGNED_PREFIX, now)
    if payload is None or any(key not in payload for key in _REQUIRED) or not isinstance(payload["agents"], list):
        return None
    return payload
