"""What the connect page does, without the HTTP around it (fork-owned).

docs/platform-agnostic-agents.md §4.3 in bl-site-package. Every call here is blocking
network I/O; the routes run them in a thread.

The URL a customer types is fetched by this server, so it is treated as hostile: only
https, only hosts that resolve to public addresses, a redirect followed only to a host that
passes the same check, and no response body ever shown back on the page (errors become
fixed codes that ``pages`` words in Spanish). Otherwise the page would be a way to read this
server's internal network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import socket
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import urlencode, urljoin, urlparse

from tools.bl_site_client import USER_AGENT
from tools.site_adapters import detect, wordpress
from utils import url_safety

_log = logging.getLogger(__name__)

BASE_URL_ENV = "BL_CONNECT_BASE_URL"
DEFAULT_BASE_URL = "https://hermes.biglobster.top"

# What the customer sees on WordPress's "authorize application" screen, and the id that
# groups every Application Password we are given (WordPress lists them by app_id).
APP_NAME = "BigLobster"
APP_ID = "5b0f3c8e-2d4a-4c71-9e6b-8a1f7d2c4e90"

OPENROUTER_AUTH_URL = "https://openrouter.ai/auth"
OPENROUTER_KEYS_URL = "https://openrouter.ai/api/v1/auth/keys"

_TIMEOUT = 15
_MAX_BYTES = 1_500_000
_MAX_REDIRECTS = 3
_BLOCKED_SUFFIXES = (".internal", ".local", ".localhost", ".nip.io", ".sslip.io", ".xip.io",
                     ".localtest.me", ".lvh.me")


def base_url() -> str:
    """This engine's public origin, from config, never from the request's Host header."""
    return (os.environ.get(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL).rstrip("/")


# ── public hosts only ───────────────────────────────────────────────────────

def host_is_public(url: str) -> bool:
    """True when ``url`` is https and every address its host resolves to is public."""
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        return False
    if host == "localhost" or host in url_safety._BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        return False
    try:
        answers = list(url_safety._iter_resolved_ips(url_safety._getaddrinfo(host)))
    except (OSError, UnicodeError, socket.gaierror):
        return False
    return bool(answers) and not any(
        ip is None or url_safety._resolved_ip_block_reason(ip, allow_private=False) for _r, _s, ip in answers)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # every 3xx surfaces as an HTTPError, and is followed by hand below


_opener = urllib.request.build_opener(_NoRedirect)


def _open(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple[int, dict, bytes]:
    """One request to a public host, following up to three redirects to public hosts."""
    for _hop in range(_MAX_REDIRECTS + 1):
        if not host_is_public(url):
            return 0, {}, b""
        req = urllib.request.Request(url, data=body, method=method)
        for key, value in headers.items():
            req.add_unredirected_header(key, value) if key.lower() == "authorization" else req.add_header(key, value)
        try:
            with _opener.open(req, timeout=_TIMEOUT) as resp:
                return resp.status, dict(resp.headers.items()), resp.read(_MAX_BYTES)
        except urllib.error.HTTPError as error:
            location = error.headers.get("Location") if 300 <= error.code < 400 else None
            if not location or method != "GET":
                return error.code, dict(error.headers.items()), error.read(_MAX_BYTES)
            url = urljoin(url, location)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return 0, {}, b""
    return 0, {}, b""


def public_fetch(url: str) -> Optional[tuple[int, str]]:
    """``detect``'s fetch: a GET through ``_open``; None when it could not be made."""
    status, _headers, data = _open("GET", url, {"User-Agent": USER_AGENT, "Accept": "*/*"}, None)
    return (status, data.decode("utf-8", errors="replace")) if status else None


def transport(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple[int, dict, bytes]:
    """The WordPress adapter's transport during the connect flow. A write never follows a
    redirect, and an unreachable host answers as a 502 the adapter turns into an error."""
    status, resp_headers, data = _open(method, url, headers, body)
    return (status, resp_headers, data) if status else (502, {}, b"")


# ── step 1: the site ────────────────────────────────────────────────────────

def detect_site(typed_url: str) -> dict[str, Any]:
    """``{"platform", "site_url", "authorize", "problem"}`` for what the customer typed.

    ``problem`` is a fixed code (``invalid_url``, ``unreachable``, ``unknown``,
    ``app_passwords_off``) or None. For WordPress, ``site_url`` is the site's own home URL
    from its REST index (``www.`` and all), and ``authorize`` the screen to send them to.
    """
    found = detect.detect_platform(typed_url, fetch=public_fetch)
    result: dict[str, Any] = {"platform": found["platform"], "site_url": found["url"],
                              "authorize": None, "problem": None}
    if found["url"] is None or not host_is_public(found["url"]):
        result["problem"] = "invalid_url" if found["url"] is None else "unreachable"
        return result
    if found["platform"] is None:
        result["problem"] = "unreachable" if found["signal"] == "unreachable" else "unknown"
        return result
    if found["platform"] != "wordpress":
        return result
    index = _json(public_fetch(f"{found['url']}/wp-json/"))
    home = detect.normalize_url(str((index or {}).get("home") or found["url"]))
    result["site_url"] = home if home and home.startswith("https://") and host_is_public(home) else found["url"]
    result["authorize"] = wordpress.authorize_url(index or {})
    if not result["authorize"]:
        result["problem"] = "app_passwords_off"
    return result


def _json(answer: Optional[tuple[int, str]]) -> Optional[dict]:
    if not answer or answer[0] != 200:
        return None
    try:
        data = json.loads(answer[1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def wordpress_authorize_link(authorize: str, state: str) -> str:
    """The "approve BigLobster" link on the customer's own WordPress.

    WordPress sends them back to ``success_url`` with ``site_url``, ``user_login`` and
    ``password`` added, or to ``reject_url`` with ``success=false``.
    """
    back = f"{base_url()}/conectar/wp?{urlencode({'s': state})}"
    params = {"app_name": APP_NAME, "app_id": APP_ID, "success_url": back, "reject_url": back}
    return f"{authorize}{'&' if '?' in authorize else '?'}{urlencode(params)}"


def same_site(a: str, b: str) -> bool:
    """True when two URLs name the same host (``www.`` aside), which is all the WordPress
    callback's ``site_url`` is compared on."""
    def host(url: str) -> str:
        return (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    return bool(host(a)) and host(a) == host(b)


def check_wordpress(site_url: str, user: str, password: str) -> tuple[list[str], list[str]]:
    """``(problems, publish modes)`` for the approved Application Password.

    ``problems`` are fixed codes, empty when the agents can work; the modes are those the
    user's role allows (``draft`` only when it may not publish).
    """
    try:
        site = wordpress.WordPressSite(site_url, user, password, transport)
        problems = wordpress.verify_write_access(site)
        can_publish = bool((site.me().get("capabilities") or {}).get("publish_posts"))
    except wordpress.WordPressError as error:
        if error.status == 401:
            return ["login_refused"], []
        _log.info("connect: WordPress check failed with %s (%s)", error.status, error.code)
        return ["site_error"], []
    except ValueError:
        return ["invalid_url"], []
    return problems, (["live", "draft"] if can_publish else ["draft"])


# ── step 2: OpenRouter (OAuth PKCE) ─────────────────────────────────────────

def pkce_pair() -> tuple[str, str]:
    """``(verifier, S256 challenge)``."""
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def openrouter_link(challenge: str) -> str:
    """OpenRouter's own sign-in, which creates a key in the customer's account for us.

    The callback carries no state: the code is useless without the verifier, which only
    this session holds, so a code from someone else's sign-in cannot be redeemed here.
    """
    return f"{OPENROUTER_AUTH_URL}?{urlencode({'callback_url': f'{base_url()}/conectar/openrouter', 'code_challenge': challenge, 'code_challenge_method': 'S256'})}"


def redeem_openrouter_code(code: str, verifier: str) -> Optional[str]:
    """The key for a callback ``code``, or None when OpenRouter refuses it."""
    body = json.dumps({"code": code, "code_verifier": verifier, "code_challenge_method": "S256"}).encode()
    req = urllib.request.Request(OPENROUTER_KEYS_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            key = json.loads(resp.read(_MAX_BYTES).decode("utf-8")).get("key")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        _log.info("connect: OpenRouter code exchange failed: %s", type(error).__name__)
        return None
    return key if isinstance(key, str) and key.startswith("sk-or-") else None


# ── step 3: provisioning ────────────────────────────────────────────────────

def unsupported_agents(agents: list[str]) -> list[str]:
    """The ordered agents a WordPress site cannot run (yet)."""
    from scripts.provision_bl_client import WORDPRESS_AGENT_SOURCES  # health: allow PLC0415 -- the provisioner loads cron and profile code; only when a link is used, as in the rental webhook

    return [a for a in agents if a not in WORDPRESS_AGENT_SOURCES]


def provision_wordpress(order: dict, session: dict, publish_mode: str, runs_per_week: int,
                        fal_key: Optional[str]) -> tuple[Optional[str], str, Optional[dict]]:
    """``(error code, detail, result)``, the rental webhook's shape, through ``provision()``."""
    from scripts.provision_bl_client import KeyValidationError, provision  # health: allow PLC0415 -- see unsupported_agents

    try:
        result = provision(
            slug=order["slug"], client_name=order["client_name"], site_url=session["site"]["url"],
            panel_password="", openrouter_key=session["openrouter_key"], agents=list(order["agents"]),
            deliver="local", fal_key=fal_key or None, runs_per_week=runs_per_week,
            publish_mode=publish_mode, platform="wordpress",
            wp_user=session["wp"]["user"], wp_app_password=session["wp"]["password"],
        )
    except FileExistsError as exc:
        return "slug_collision", str(exc), None
    except KeyValidationError as exc:
        return "invalid_api_key", str(exc), None
    except ValueError as exc:
        return "invalid_order", str(exc), None
    except Exception as exc:  # health: allow BLE001 -- a paid order must end in a page and an alert, never a 500
        _log.exception("connect: provisioning crashed for order %s", order.get("order_id"))
        return "internal", f"{type(exc).__name__}: {exc}", None
    return None, "", result
