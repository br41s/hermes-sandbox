"""JSON-over-HTTP client shared by the bl_site_* tools (fork-owned).

Every rented agent reaches a client's bl-site-package site through one of these tools,
with that profile's own panel password. They used to carry three copies of the request
helper and one login cache with no eviction: a JWT that expired or was invalidated by a
password rotation stayed cached in the long-lived gateway process, so every later write
to that site failed with a 401 until the next restart.

``request_json`` is the one request path. On a 401 to an authenticated request it drops
the cached token and logs in again through the newest login function for that site, so a
rotated panel password is picked up. An idempotent request (GET, PUT, DELETE) is then
retried once. A POST is not: it raises, and the next call gets the fresh token, so a
create or publish is never sent twice even if a site handler, not its auth middleware,
answered the 401.

Each tool keeps its own error wording: the 422 ``blockers`` text is passed through as
instructions for the agent, with a tool-specific prefix, exactly as before.

The bearer token and the caller's ``headers`` are sent unredirected: urllib copies a
request's headers onto every redirect, to any host, and a client site that answers 3xx
(a moved domain, a compromised site) would get the profile's JWT or the service-wide
automation key.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

# site_url -> JWT. Module-level so every tool shares one login per site and process.
_jwt_cache: dict[str, str] = {}
# site_url -> the newest login for that site (current credentials), for a re-login.
_relogin: dict[str, Callable[[], str]] = {}
# Python's default "Python-urllib/3.x" is refused by Cloudflare's Browser Integrity
# Check (HTTP 403, error 1010), on by default, so a client site behind Cloudflare
# rejected every call, the login included (cliente.biglobster.top, 2026-12-09).
USER_AGENT = "hermes-bl-site/1"
# Retried once after a re-login; anything else is only re-authenticated for the next call.
_IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})


# A cached token with less life than this is replaced before it is handed out. A tool run
# holds the token it got at the start for every call it makes (bl_site_health sends POSTs
# and the backup download with it, and a POST is never retried), so the token has to
# outlive the run: cron runs are capped at HERMES_CRON_MAX_RUNTIME, 1800s by default.
# The site signs 24h tokens, and a daily job at a fixed time got one ~24h old: on
# 2026-12-19 the canary's maintenance run started 40s before its token expired and its
# form test, failure alert and backup all got 401.
MIN_TOKEN_LIFE = 3600


def _expires_soon(token: str) -> bool:
    """True when the JWT's ``exp`` is less than MIN_TOKEN_LIFE away. Unreadable: False,
    so a token in another format keeps the old behaviour (replaced on its first 401)."""
    try:
        payload = token.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"]
        return float(exp) - time.time() < MIN_TOKEN_LIFE
    except (IndexError, ValueError, KeyError, TypeError):
        return False


def cached_token(site_url: str, login: Callable[[], str]) -> str:
    """The cached JWT for ``site_url``, logging in through ``login`` when there is none,
    or when the cached one would expire within MIN_TOKEN_LIFE.

    ``login`` is remembered on every call, cache hit included: it closes over the
    caller's current password, and a re-login after a rotation must use that one.
    """
    _relogin[site_url] = login
    token = _jwt_cache.get(site_url)
    if token and not _expires_soon(token):
        return token
    token = login()
    _jwt_cache[site_url] = token
    return token


def _site_of(url: str) -> Optional[str]:
    return next((site for site in _jwt_cache if url == site or url.startswith(site + "/")), None)


def _fresh_token(url: str, stale: str) -> Optional[str]:
    """A token to retry ``url`` with after ``stale`` got a 401, or None when there is none."""
    site = _site_of(url)
    if site is None:
        return None
    current = _jwt_cache.get(site)
    if current and current != stale:
        return current  # another call already re-logged in
    _jwt_cache.pop(site, None)
    login = _relogin.get(site)
    if login is None:
        return None
    token = login()
    _jwt_cache[site] = token
    return token


def request_json(
    method: str,
    url: str,
    *,
    token: Optional[str] = None,
    body: Optional[dict] = None,
    headers: Optional[dict] = None,
    timeout: float = 15,
    refusal_prefix: Optional[str] = None,
    unreachable_prefix: Optional[str] = None,
    raw_errors: bool = False,
    _retried: bool = False,
) -> dict:
    """``method url`` with a JSON body, returning the parsed JSON response.

    Errors raise ``RuntimeError`` with ``HTTP <code> from <url>: <detail>``, where
    ``detail`` is the body's ``error`` field unless ``raw_errors`` (then the raw body).
    ``refusal_prefix``: a 422 listing ``blockers`` raises that prefix plus the blockers.
    ``unreachable_prefix``: a connection failure raises ``<prefix> <url>: <reason>``
    instead of propagating ``URLError``.
    """
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    # The token and the caller's headers (the automation key) are secrets: unredirected, so
    # urllib never copies them onto a redirect, wherever it points.
    if token:
        req.add_unredirected_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        req.add_unredirected_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        if e.code == 401 and token and not _retried:
            fresh = _fresh_token(url, token)
            if fresh and method.upper() in _IDEMPOTENT:
                return request_json(
                    method, url, token=fresh, body=body, headers=headers, timeout=timeout,
                    refusal_prefix=refusal_prefix, unreachable_prefix=unreachable_prefix,
                    raw_errors=raw_errors, _retried=True)
        if raw_errors:
            raise RuntimeError(f"HTTP {e.code} from {url}: {detail}") from e
        try:
            payload = json.loads(detail)
        except ValueError:
            raise RuntimeError(f"HTTP {e.code} from {url}: {detail}") from e
        if refusal_prefix and e.code == 422 and payload.get("blockers"):
            raise RuntimeError(refusal_prefix + "; ".join(payload["blockers"])) from e
        raise RuntimeError(f"HTTP {e.code} from {url}: {payload.get('error', detail)}") from e
    except urllib.error.URLError as e:
        if unreachable_prefix is None:
            raise
        raise RuntimeError(f"{unreachable_prefix} {url}: {e.reason}") from e
