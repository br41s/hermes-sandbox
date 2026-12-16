"""Requests to a customer's site that can only ever reach the public internet (fork-owned).

A customer controls their own site's DNS and redirects. Followed blindly, a redirect or a
re-pointed hostname would have Hermes fetch 127.0.0.1, the container host's private
network or a metadata address from inside our infrastructure, and hand the answer to an
agent. Every request here, and every redirect hop, is checked first:

* ``http`` or ``https`` only, no ``user:password@`` in the address;
* not a reserved name (``localhost``, ``*.internal``, ``*.local``, wildcard-DNS services);
* every address the host resolves to is public (``utils.url_safety``).

Redirects are followed by hand, at most three, and only for GET and HEAD; an
``Authorization`` or ``X-Automation-Key`` header is never sent past the first request. A
hop that fails the check is never requested: it raises ``BlockedAddress``, an ``OSError``,
as an unreachable host does. Rebinding between the check and the connection is narrowed, not closed: the address
is not pinned.

``allow_local`` exists for a developer's own WordPress on ``localhost``: it lets that exact
host through, never anything it redirects to elsewhere.
"""

from __future__ import annotations

import socket
import urllib.error
import urllib.request
from typing import Optional
from urllib.parse import urljoin, urlparse

from utils import url_safety

MAX_REDIRECTS = 3
LOCAL_HOSTS = ("localhost", "127.0.0.1")
BLOCKED_SUFFIXES = (".internal", ".local", ".localhost", ".nip.io", ".sslip.io", ".xip.io",
                    ".localtest.me", ".lvh.me")
_FOLLOWED = ("GET", "HEAD")
# Never sent past the first request: the WordPress or panel credential, and the service-wide
# key that skips Turnstile on every site of our pool.
_SECRET_HEADERS = ("authorization", "x-automation-key")


class BlockedAddress(urllib.error.URLError):
    """The address is not on the public internet, so no request was made."""


def block_reason(url: str, allow_local: bool = False, must_resolve: bool = False) -> Optional[str]:
    """Why ``url`` may not be requested, or None when it may.

    A host that does not resolve passes (the request then fails as unreachable, reaching
    nothing) unless ``must_resolve``, for a check that stands on its own.
    """
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        return "not a web address"
    if "@" in parsed.netloc:
        return "credentials in the address"
    if allow_local and host in LOCAL_HOSTS:
        return None
    if host == "localhost" or host in url_safety._BLOCKED_HOSTNAMES or host.endswith(BLOCKED_SUFFIXES):
        return "reserved name"
    try:
        answers = list(url_safety._iter_resolved_ips(url_safety._getaddrinfo(host)))
    except (OSError, UnicodeError, socket.gaierror):
        return "does not resolve" if must_resolve else None
    if not answers or any(ip is None or url_safety._resolved_ip_block_reason(ip, allow_private=False)
                          for _r, _s, ip in answers):
        return "private address"
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # every 3xx surfaces as an HTTPError and is followed by hand below


_opener = urllib.request.build_opener(_NoRedirect)


def _hop(method: str, url: str, headers: dict, body: Optional[bytes], timeout: float,
         max_bytes: int) -> tuple[int, dict, bytes, Optional[str]]:
    """One request: ``(status, headers, body, redirect target or None)``."""
    req = urllib.request.Request(url, data=body, method=method)
    for key, value in headers.items():
        req.add_header(key, value)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read(max_bytes), None
    except urllib.error.HTTPError as error:
        location = error.headers.get("Location") if 300 <= error.code < 400 else None
        return error.code, dict(error.headers.items()), error.read(max_bytes), location


def request(method: str, url: str, headers: dict, body: Optional[bytes], *, timeout: float,
            max_bytes: int, allow_local: bool = False, max_redirects: int = MAX_REDIRECTS) -> tuple[int, dict, bytes]:
    """``(status, headers, body)`` from a public host, following up to ``max_redirects`` (three)
    checked redirects; ``max_redirects=0`` returns the first answer as it came.

    Raises ``BlockedAddress`` for a hop that is not public, and ``urllib.error.URLError`` /
    ``OSError`` when the host cannot be reached. A 3xx it will not follow (a write, or past
    the limit) is returned as it came.
    """
    local_host = (urlparse(url).hostname or "").lower() if allow_local else None
    for hop in range(max_redirects + 1):
        reason = block_reason(url, allow_local=(urlparse(url).hostname or "").lower() == local_host)
        if reason:
            raise BlockedAddress(f"blocked: {reason}")
        status, resp_headers, data, location = _hop(method, url, headers, body, timeout, max_bytes)
        if not location or method.upper() not in _FOLLOWED or hop == max_redirects:
            return status, resp_headers, data
        url = urljoin(url, location)
        headers = {k: v for k, v in headers.items() if k.lower() not in _SECRET_HEADERS}
    return status, resp_headers, data
