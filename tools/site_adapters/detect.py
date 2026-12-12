"""Which website platform a URL runs on (fork-owned).

For the self-serve connect page (docs/platform-agnostic-agents.md §4.3 step 2): the
customer types their URL and is shown the matching "authorize" button. Nothing here writes
or logs in; it reads three public URLs at most, in order, and stops at the first answer:

1. ``/api/site/config`` answering JSON with bl-site-package's public keys → ``bl-site``;
2. ``/wp-json/`` answering JSON whose ``namespaces`` include ``wp/v2`` → ``wordpress``
   (``wc/v3`` there as well → ``woocommerce: true``);
3. the home page's HTML, matched against fixed fingerprints (generator tags, CDN hosts).

A detection is a suggestion for the customer to confirm, never a decision: the platform
written to the profile is the one the customer authorized against.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Callable, Optional
from urllib.parse import urlparse

from tools.bl_site_client import USER_AGENT
from tools.site_adapters.base import SUPPORTED_PLATFORMS

# (status, body text) for a GET, or None when the request failed.
Fetch = Callable[[str], Optional[tuple[int, str]]]

_MAX_BYTES = 1_500_000
_TIMEOUT = 10

# Keys every bl-site-package release has served from its public config.
_BL_SITE_KEYS = ("company_name", "page_index_title")

# Home-page fingerprints, checked in order; the first match wins. Each is a fixed string or
# pattern a platform writes into every page it serves, not a guess from the design.
_HTML_FINGERPRINTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shopify", re.compile(r"cdn\.shopify\.com|Shopify\.theme", re.IGNORECASE)),
    ("wix", re.compile(r'static\.wixstatic\.com|<meta[^>]+name="generator"[^>]+content="Wix\.com', re.IGNORECASE)),
    ("squarespace", re.compile(r"static1\.squarespace\.com|<!-- This is Squarespace\. -->", re.IGNORECASE)),
    ("webflow", re.compile(r"\bdata-wf-site=|assets\.website-files\.com|cdn\.prod\.website-files\.com", re.IGNORECASE)),
    ("ghost", re.compile(r'<meta[^>]+name="generator"[^>]+content="Ghost', re.IGNORECASE)),
    ("wordpress", re.compile(r'/wp-content/|/wp-includes/|<meta[^>]+name="generator"[^>]+content="WordPress', re.IGNORECASE)),
)


def normalize_url(url: str) -> Optional[str]:
    """``https://host[/path]`` without a trailing slash, or None when it is not a web URL.

    A bare host ("example.com") gets https://. Only http and https are accepted: this URL
    is fetched by the server.
    """
    raw = (url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    try:
        port_number = parsed.port  # raises on "javascript:alert(1)" read as host:port
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    path = parsed.path.rstrip("/")
    port = f":{port_number}" if port_number else ""
    return f"{parsed.scheme}://{parsed.hostname.lower()}{port}{path}"


def http_fetch(url: str) -> Optional[tuple[int, str]]:
    """GET ``url`` and return (status, text); None on a network failure."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return resp.status, resp.read(_MAX_BYTES).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        try:
            body = error.read(_MAX_BYTES).decode("utf-8", errors="replace")
        except Exception:  # health: allow BLE001 -- an unreadable error body is still a status
            body = ""
        return error.code, body
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _json(answer: Optional[tuple[int, str]]) -> Optional[dict]:
    if not answer or answer[0] != 200:
        return None
    try:
        data = json.loads(answer[1])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def detect_platform(url: str, fetch: Fetch = http_fetch) -> dict:
    """``{"url", "platform", "supported", "woocommerce", "signal"}`` for ``url``.

    ``platform`` is None when nothing matched (a custom site, or one that did not answer);
    ``signal`` names what decided it, for the connect page's log and its support messages.
    """
    site = normalize_url(url)
    result = {"url": site, "platform": None, "supported": False, "woocommerce": False, "signal": None}
    if site is None:
        result["signal"] = "invalid_url"
        return result

    def found(platform: str, signal: str, **extra) -> dict:
        result.update(platform=platform, signal=signal, supported=platform in SUPPORTED_PLATFORMS, **extra)
        return result

    config = _json(fetch(f"{site}/api/site/config"))
    if config is not None and all(key in config for key in _BL_SITE_KEYS):
        return found("bl-site", "api_site_config")

    wp = _json(fetch(f"{site}/wp-json/"))
    namespaces = wp.get("namespaces") if wp else None
    if isinstance(namespaces, list) and "wp/v2" in namespaces:
        return found("wordpress", "wp_json", woocommerce="wc/v3" in namespaces)

    home = fetch(f"{site}/")
    if home is None:
        result["signal"] = "unreachable"
        return result
    for platform, pattern in _HTML_FINGERPRINTS:
        if pattern.search(home[1]):
            return found(platform, "html")
    result["signal"] = "no_match"
    return result
