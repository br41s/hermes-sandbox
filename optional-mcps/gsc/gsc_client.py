"""Read-only Search Console access with BigLobster's service account.

Shared by the MCP server beside it (``server.py``) and the weekly no-agent watch
(``maintenance/search_console_watch.py``). The key comes from the environment
(``GSC_SERVICE_ACCOUNT_B64`` or ``GSC_SERVICE_ACCOUNT_JSON``) and is never printed.
"""
import base64
import binascii
import json
import os
import time

import jwt
import requests

# Read-only scope — all the SEO/GEO agent needs and the smallest grant that
# works. The service account is added to the GSC property as a *Restricted*
# (read) user, so even a wider scope here would not grant write access.
_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
_DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
_GSC_BASE = "https://searchconsole.googleapis.com/webmasters/v3"
# Process-lifetime access-token cache. Tokens are valid ~1h; we refresh a
# minute early. The server is a long-lived stdio subprocess, so caching here
# avoids a token exchange on every tool call.
_token_cache = {"access_token": None, "exp": 0}


def _load_service_account() -> dict:
    """Parse the service-account JSON from the environment.

    Prefers the base64 form; falls back to raw JSON. Raises a clear,
    secret-free error so a misconfiguration is obvious in the agent's view.
    """
    b64 = os.environ.get("GSC_SERVICE_ACCOUNT_B64")
    raw = os.environ.get("GSC_SERVICE_ACCOUNT_JSON")
    if b64:
        try:
            raw = base64.b64decode(b64).decode("utf-8")
        except (binascii.Error, ValueError) as exc:
            raise RuntimeError(
                "GSC_SERVICE_ACCOUNT_B64 is not valid base64 — re-generate with "
                "`base64 -w0 key.json` (no line wrapping)."
            ) from exc
    if not raw:
        raise RuntimeError(
            "No service-account credential found. Set GSC_SERVICE_ACCOUNT_B64 "
            "(preferred) or GSC_SERVICE_ACCOUNT_JSON in the environment."
        )
    try:
        sa = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Service-account credential is not valid JSON: {exc}") from exc
    for field in ("client_email", "private_key"):
        if not sa.get(field):
            raise RuntimeError(f"Service-account JSON is missing required field '{field}'.")
    return sa


def _get_access_token() -> str:
    now = int(time.time())
    if _token_cache["access_token"] and _token_cache["exp"] - 60 > now:
        return _token_cache["access_token"]

    sa = _load_service_account()
    token_uri = sa.get("token_uri", _DEFAULT_TOKEN_URI)
    claims = {
        "iss": sa["client_email"],
        "scope": _SCOPE,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }
    headers = {}
    if sa.get("private_key_id"):
        headers["kid"] = sa["private_key_id"]
    assertion = jwt.encode(claims, sa["private_key"], algorithm="RS256", headers=headers)

    resp = requests.post(
        token_uri,
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(
            f"Token exchange failed ({resp.status_code}). Check the service account "
            f"key is valid and the system clock is correct. Body: {resp.text[:300]}"
        )
    tok = resp.json()
    _token_cache["access_token"] = tok["access_token"]
    _token_cache["exp"] = now + int(tok.get("expires_in", 3600))
    return _token_cache["access_token"]


def _request(method: str, path: str, json_body: dict | None = None) -> dict:
    return _request_url(method, f"{_GSC_BASE}{path}", json_body)


def _request_url(method: str, url: str, json_body: dict | None = None) -> dict:
    """Same auth/error handling as `_request`, but against a full URL — needed
    because URL Inspection lives on a different API base than Search Analytics."""
    token = _get_access_token()
    resp = requests.request(
        method,
        url,
        json=json_body,
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    if resp.status_code == 403:
        raise RuntimeError(
            "403 from GSC. The service account almost certainly lacks access to "
            "this property — add its client_email as a user in Search Console "
            "(Settings → Users and permissions). Body: " + resp.text[:300]
        )
    if resp.status_code == 429:
        raise RuntimeError(
            "429 from GSC — URL Inspection daily quota likely exhausted for this "
            "property. Skip inspection for the rest of this run; it is a "
            "confidence booster, not a required signal. Body: " + resp.text[:300]
        )
    if resp.status_code != 200:
        raise RuntimeError(f"GSC API error ({resp.status_code}): {resp.text[:300]}")
    return resp.json()
