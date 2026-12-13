"""Requests to a customer's site reach the public internet only (tools/site_adapters/public_net.py).

The customer controls their site's DNS and redirects, so every hop is checked before it is
requested, the WordPress password never leaves the first request, and a write is never
redirected. Never the network: ``_hop`` and the resolver are faked.
"""

import pytest

from tools.site_adapters import public_net
from tools.site_adapters import wordpress as wp

PUBLIC_IP = "93.184.216.34"
RESOLVES = {"tienda.example": PUBLIC_IP, "cdn.example": PUBLIC_IP, "inside.example": "10.0.0.5",
            "loop.example": "127.0.0.1", "meta.example": "169.254.169.254", "v6.example": "::1"}


@pytest.fixture(autouse=True)
def resolver(monkeypatch):
    def getaddrinfo(host, *args, **kwargs):
        ip = RESOLVES.get(host, host)
        family = 10 if ":" in ip else 2
        return [(family, 1, 6, "", (ip, 443))]
    monkeypatch.setattr(public_net.url_safety, "_getaddrinfo", getaddrinfo)


def _hops(monkeypatch, *answers):
    """Fake hops answering in order; each is (status, location or None). Records what was sent."""
    sent, queue = [], list(answers)

    def hop(method, url, headers, body, timeout, max_bytes):
        sent.append({"method": method, "url": url, "headers": dict(headers)})
        status, location = queue.pop(0)
        return status, {"Location": location} if location else {}, b"{}", location
    monkeypatch.setattr(public_net, "_hop", hop)
    return sent


def _request(url, method="GET", headers=None, allow_local=False):
    return public_net.request(method, url, headers or {}, None, timeout=1, max_bytes=1000,
                              allow_local=allow_local)


@pytest.mark.parametrize("url", [
    "https://inside.example/", "https://loop.example/", "https://meta.example/latest/",
    "https://v6.example/", "https://127.0.0.1/", "https://[::1]/", "http://169.254.169.254/",
    "https://localhost/", "https://router.local/", "https://x.internal/", "https://10.0.0.1.nip.io/",
    "https://user:pw@tienda.example/", "ftp://tienda.example/", "file:///etc/passwd",
])
def test_an_address_that_is_not_public_is_never_requested(monkeypatch, url):
    sent = _hops(monkeypatch)
    with pytest.raises(public_net.BlockedAddress):
        _request(url)
    assert sent == []


@pytest.mark.parametrize("target", [
    "https://inside.example/x", "http://127.0.0.1:8080/", "https://meta.example/", "https://[::1]/",
    "https://localhost/", "//loop.example/x",
])
def test_a_redirect_to_a_private_address_is_never_followed(monkeypatch, target):
    sent = _hops(monkeypatch, (302, target))
    with pytest.raises(public_net.BlockedAddress):
        _request("https://tienda.example/wp-json/")
    assert [s["url"] for s in sent] == ["https://tienda.example/wp-json/"]


def test_a_public_redirect_is_followed_without_the_password(monkeypatch):
    sent = _hops(monkeypatch, (301, "https://cdn.example/a"), (302, "/b"), (200, None))
    status, _h, _b = _request("https://tienda.example/", headers={"Authorization": "Basic x", "Accept": "a"})
    assert status == 200
    assert [s["url"] for s in sent] == ["https://tienda.example/", "https://cdn.example/a", "https://cdn.example/b"]
    assert sent[0]["headers"]["Authorization"] == "Basic x"
    assert all("Authorization" not in s["headers"] and s["headers"]["Accept"] == "a" for s in sent[1:])


def test_redirects_stop_after_three(monkeypatch):
    sent = _hops(monkeypatch, *[(302, f"https://tienda.example/{n}") for n in range(5)])
    status, _h, _b = _request("https://tienda.example/")
    assert status == 302 and len(sent) == public_net.MAX_REDIRECTS + 1


def test_a_write_is_never_redirected(monkeypatch):
    sent = _hops(monkeypatch, (307, "https://cdn.example/posts"))
    status, _h, _b = _request("https://tienda.example/wp-json/wp/v2/posts", method="POST")
    assert status == 307 and len(sent) == 1


def test_a_developer_localhost_site_works_but_cannot_be_left(monkeypatch):
    sent = _hops(monkeypatch, (200, None))
    assert _request("http://localhost:8080/wp-json/", allow_local=True)[0] == 200
    _hops(monkeypatch, (302, "http://127.0.0.1:9000/admin"))
    with pytest.raises(public_net.BlockedAddress):
        _request("http://localhost:8080/wp-json/", allow_local=True)
    assert len(sent) == 1


def test_the_wordpress_client_reports_a_blocked_site_as_unreachable(monkeypatch):
    RESOLVES["evil.example"] = "10.1.2.3"
    try:
        sent = _hops(monkeypatch)
        site = wp.WordPressSite("https://evil.example", "ana", "pw")
        with pytest.raises(OSError):
            site.index()
        assert sent == []
    finally:
        del RESOLVES["evil.example"]


def test_block_reason_can_require_resolution(monkeypatch):
    def fail(host, *a, **k):
        raise OSError("nxdomain")
    monkeypatch.setattr(public_net.url_safety, "_getaddrinfo", fail)
    assert public_net.block_reason("https://nope.example/") is None
    assert public_net.block_reason("https://nope.example/", must_resolve=True) == "does not resolve"
