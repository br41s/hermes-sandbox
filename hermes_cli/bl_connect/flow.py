"""What the connect page does, without the HTTP around it (fork-owned).

docs/platform-agnostic-agents.md §4.3 in bl-site-package. Every call here is blocking
network I/O; the routes run them in a thread.

The URL a customer types is fetched by this server, so it is treated as hostile: only
https, only hosts that resolve to public addresses, a redirect followed only to a host that
passes the same check, and no response body ever shown back on the page (errors become
fixed codes that ``pages`` words in the order's language). Otherwise the page would be a way to read this
server's internal network.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import urllib.error
import urllib.request
from typing import Any, Optional
from urllib.parse import urlencode, urlparse

from tools.bl_site_client import USER_AGENT
from tools.maintenance_mail import valid_address
from tools.site_adapters import detect, public_net, wordpress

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


def base_url() -> str:
    """This engine's public origin, from config, never from the request's Host header."""
    return (os.environ.get(BASE_URL_ENV, "").strip() or DEFAULT_BASE_URL).rstrip("/")


# ── public hosts only (tools/site_adapters/public_net.py) ───────────────────

def host_is_public(url: str) -> bool:
    """True when ``url`` is https, resolves, and every address it resolves to is public."""
    return urlparse(url or "").scheme == "https" and public_net.block_reason(url, must_resolve=True) is None


def _open(method: str, url: str, headers: dict, body: Optional[bytes]) -> tuple[int, dict, bytes]:
    """One request to a public host, following up to three checked redirects; status 0 when
    it could not be made (unreachable, or an address that is not public)."""
    try:
        return public_net.request(method, url, headers, body, timeout=_TIMEOUT, max_bytes=_MAX_BYTES)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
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


# ── step 1b: a bl-site-package site (its panel password) ────────────────────

def check_bl_site(site_url: str, password: str) -> Optional[str]:
    """None when the site's own panel accepts ``password``, else a fixed code.

    The same sign-in the agents make (``POST /api/auth/login``, ``tools/bl_site_publish_tool``),
    through ``_open``: public https hosts only, and a write never follows a redirect. It sends
    ``BL_SITE_AUTOMATION_KEY`` only to a site in our registry (``registry_automation_key``), so a
    Turnstile-protected site of ours can be checked; the password is checked all the same. A
    site that refuses without saying the password is wrong (Turnstile on a host outside the
    registry, an error) answers ``panel_check_failed`` and the order comes to us.
    """
    if not password or len(password) > 200:
        return "panel_login_refused"
    body = json.dumps({"password": password}).encode()
    headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"}
    key = registry_automation_key(site_url)
    if key:
        headers["X-Automation-Key"] = key
    status, _headers, data = _open("POST", f"{site_url}/api/auth/login", headers, body)
    if status in (401, 403):
        return "panel_login_refused"
    if status == 429:
        return "panel_rate_limited"
    token = (_json((status, data.decode("utf-8", errors="replace"))) or {}).get("token") if status == 200 else None
    if not token:
        _log.info("connect: bl-site panel check answered %s", status)
        return "panel_check_failed"
    return None


def profile_for_site(site_url: str) -> Optional[str]:
    """The existing profile whose ``BL_SITE_URL`` names the same host as ``site_url``, or None.

    Every rental, WordPress or bl-site, keeps its site there. A customer who already has
    agents on a site and buys another must not get a second profile on it (two sets of jobs
    and two ledgers writing one blog): the page hands that order to us instead.
    """
    from hermes_cli.profiles import _get_profiles_root  # health: allow PLC0415 -- profile code only when a site is checked, as the provisioner

    root = _get_profiles_root()
    if not site_url or not root.is_dir():
        return None
    for home in sorted(root.iterdir()):
        try:
            lines = (home / ".env").read_text(encoding="utf-8-sig").splitlines()
        except OSError:
            continue
        for line in lines:
            key, _, value = line.partition("=")
            if key.strip() == "BL_SITE_URL" and same_site(value.strip().strip("'\""), site_url):
                return home.name
    return None


def registry_automation_key(site_url: str) -> Optional[str]:
    """``BL_SITE_AUTOMATION_KEY`` when ``site_url`` names a site we run, else None.

    The key passes Turnstile on every client site, so it goes only to a host in our own
    registry: an instance of the Site Launch pool (``bl_site_instances.json``, any status) or
    a site a profile already works on (its ``BL_SITE_URL``). Any other host the customer typed
    gets the plain sign-in. The key skips Turnstile only, never the panel password.

    The service's own fleet-wide key, read from the process env: the page and the sweeps run in
    no profile's secret scope, where ``get_env_value`` refuses under multiplex.
    """
    from hermes_cli import bl_rental_webhook as rental  # health: allow PLC0415 -- the webhook loads FastAPI; only when a panel is checked

    pool = rental._load_state(rental.INSTANCES_FILENAME).get("instances")
    in_pool = any(isinstance(entry, dict) and same_site(str(entry.get("site_url") or ""), site_url)
                  for entry in (pool if isinstance(pool, list) else []))
    if not in_pool and profile_for_site(site_url) is None:
        return None
    return os.environ.get("BL_SITE_AUTOMATION_KEY", "").strip() or None


def add_site_agents(order: dict, session: dict, runs_per_week: int,
                    fal_key: Optional[str]) -> tuple[Optional[str], str, Optional[dict]]:
    """``provision_site``'s shape for a site that already has a profile: ``add_agents``.

    The customer proved the site is theirs the usual way (panel password, or WordPress's
    authorize screen); the profile's credentials, OpenRouter key and publish mode stay. A
    refusal (``AddRefused``) comes back as its own code, for the page to hand the order to us.
    """
    from scripts.provision_bl_client import AddRefused, KeyValidationError, add_agents  # health: allow PLC0415 -- see unsupported_agents

    site = session["site"]
    try:
        result = add_agents(
            profile=site["add_to"], agents=list(order["agents"]), client_name=order["client_name"],
            wp_user=(session.get("wp") or {}).get("user"), fal_key=fal_key or None,
            pexels_key=session.get("pexels_key") or None, runs_per_week=runs_per_week,
            first_article_now=True, report_email=_report_email(order), customer_lang=_customer_lang(order),
        )
    except AddRefused as exc:
        return exc.code, str(exc), None
    except KeyValidationError as exc:
        return "invalid_api_key", str(exc), None
    except ValueError as exc:
        return "invalid_order", str(exc), None
    except Exception as exc:  # health: allow BLE001 -- a paid order must end in a page and an alert, never a 500
        _log.exception("connect: adding agents crashed for order %s", order.get("order_id"))
        return "internal", f"{type(exc).__name__}: {exc}", None
    return None, "", result


def profile_has_key(profile: str, key: str) -> bool:
    """Whether ``profile``'s ``.env`` sets ``key`` (a name only; the value is never read out)."""
    from hermes_cli.profiles import get_profile_dir  # health: allow PLC0415 -- profile code only when a site is checked

    try:
        lines = (get_profile_dir(profile) / ".env").read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return False
    return any(line.partition("=")[0].strip() == key and line.partition("=")[2].strip() for line in lines)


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

# The platforms this page provisions on, by ``detect``'s name.
CONNECTABLE = ("wordpress", "bl-site")


def unsupported_agents(agents: list[str], platform: Optional[str] = None) -> list[str]:
    """The ordered agents this page cannot set up: on ``platform`` when it is known, else on
    any platform it connects (the link is checked before the site is). They would only fail
    after the customer had approved everything."""
    from scripts.provision_bl_client import AGENT_SOURCES, WORDPRESS_AGENT_SOURCES  # health: allow PLC0415 -- the provisioner loads cron and profile code; only when a link is used, as in the rental webhook

    by_platform = {"wordpress": WORDPRESS_AGENT_SOURCES, "bl-site": AGENT_SOURCES}
    known = by_platform[platform] if platform in by_platform else {**AGENT_SOURCES, **WORDPRESS_AGENT_SOURCES}
    return [a for a in agents if a not in known]


def needs_pexels(agents: list[str]) -> bool:
    """Whether the order has an agent that needs the customer's own Pexels key (Social Shorts):
    the page then asks for it, between OpenRouter and the settings."""
    from scripts.provision_bl_client import AGENTS_REQUIRING_PEXELS  # health: allow PLC0415 -- see unsupported_agents

    return bool(AGENTS_REQUIRING_PEXELS & set(agents))


# ── step 2b: Pexels (Social Shorts only) ────────────────────────────────────

PEXELS_CHECK_URL = "https://api.pexels.com/v1/search?query=test&per_page=1"
_PEXELS_KEY_RE = re.compile(r"[A-Za-z0-9]{20,100}")


def check_pexels_key(key: str) -> Optional[str]:
    """None when Pexels accepts ``key``, else ``pexels_invalid`` or ``pexels_limited``.

    The provisioner's own check (``_validate_pexels_key``), made before the customer reaches the
    last step: the cheapest real query, one result. A key that is not a plain token is refused
    without a request; when Pexels cannot be reached the key passes, as it does there, and
    provisioning checks it again.
    """
    if not _PEXELS_KEY_RE.fullmatch(key or ""):
        return "pexels_invalid"
    req = urllib.request.Request(PEXELS_CHECK_URL, headers={"Authorization": key, "User-Agent": USER_AGENT})
    try:
        urllib.request.urlopen(req, timeout=_TIMEOUT).close()
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            return "pexels_invalid"
        if error.code == 429:
            return "pexels_limited"
        _log.info("connect: Pexels key check answered %s; accepted", error.code)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        _log.info("connect: Pexels key check could not run (%s); accepted", type(error).__name__)
    return None


def _report_email(order: dict) -> Optional[str]:
    """The order's ``email`` when it is one plain address; a malformed one is left out rather than
    failing a paid order (the operator sets it later, AGENT_RENTAL_SETUP.md)."""
    email = order.get("email")
    return email.strip() if isinstance(email, str) and valid_address(email) else None


def _customer_lang(order: dict) -> str:
    """The GEO Scout's e-mail language: the order's ``lang`` (the checkout's), Spanish otherwise."""
    return "en" if order.get("lang") == "en" else "es"


def provision_site(order: dict, session: dict, publish_mode: str, runs_per_week: int,
                   fal_key: Optional[str]) -> tuple[Optional[str], str, Optional[dict]]:
    """``(error code, detail, result)``, the rental webhook's shape, through ``provision()``.

    The site the customer connected: WordPress with the approved Application Password, or
    bl-site-package with the panel password the page checked (``site["platform"]``). The
    Pexels key, when the order needed one, is the one the Pexels step checked; the provisioner
    writes it to the profile's ``.env`` as ``PEXELS_API_KEY``.
    """
    from scripts.provision_bl_client import KeyValidationError, provision  # health: allow PLC0415 -- see unsupported_agents

    site = session["site"]
    bl_site = site.get("platform") == "bl-site"
    wp = {} if bl_site else session["wp"]
    try:
        result = provision(
            slug=order["slug"], client_name=order["client_name"], site_url=site["url"],
            platform="bl-site" if bl_site else "wordpress",
            panel_password=session["panel_password"] if bl_site else "",
            wp_user=wp.get("user"), wp_app_password=wp.get("password"),
            openrouter_key=session["openrouter_key"], agents=list(order["agents"]),
            deliver="local", fal_key=fal_key or None, runs_per_week=runs_per_week,
            publish_mode=publish_mode, pexels_key=session.get("pexels_key") or None,
            first_article_now=True,
            # The buyer's e-mail from the signed link: Website Maintenance's daily and monthly
            # reports and the GEO Scout's weekly brief go there (MAINT_REPORT_EMAIL). Not an
            # address the site or the page typed.
            report_email=_report_email(order),
            customer_lang=_customer_lang(order),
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

