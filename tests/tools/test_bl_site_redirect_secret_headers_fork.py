"""A redirect never carries a client-site secret to another host (fork-owned).

urllib's ``HTTPRedirectHandler`` copies a request's headers onto the redirected request,
whatever host it points at. Every request Hermes makes to a bl-site-package site with the
panel JWT (``Authorization: Bearer``) or the pool's ``X-Automation-Key`` must lose them at a
redirect: a client site that answers 3xx (a moved domain, a compromised site) would
otherwise hand our service-wide key to whatever host it names.

Two real local servers: ``site`` answers every request with a 302 to ``elsewhere`` (another
origin: same address, another port), which records what reached it.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scripts import bl_site_liderpapel_sync as liderpapel
from scripts import bl_site_setup
from tools import bl_site_client
from tools import product_enrich_tool as enrich
from tools.site_adapters import public_net

SECRETS = {"authorization", "x-automation-key"}
TOKEN = "jwt-not-for-elsewhere"
KEY = "pool-key-not-for-elsewhere"


def _server(handler_body):
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            seen.append({"method": self.command, "path": self.path,
                         "headers": {k.lower(): v for k, v in self.headers.items()}})
            handler_body(self)

        do_GET = do_POST = do_PUT = do_HEAD = _answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


@pytest.fixture
def hosts():
    def land(handler):
        body = json.dumps({"token": "t", "feed": {}, "path": "", "success": True}).encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    elsewhere, landed = _server(land)
    target = f"http://127.0.0.1:{elsewhere.server_address[1]}/landed"

    def bounce(handler):
        handler.send_response(302)
        handler.send_header("Location", target)
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    site, asked = _server(bounce)
    try:
        yield f"http://127.0.0.1:{site.server_address[1]}", asked, landed
    finally:
        site.shutdown()
        elsewhere.shutdown()


def _assert_secret_stayed(asked, landed, expected):
    """The site got the secrets; the redirect was followed; the other host got none."""
    assert expected <= set(asked[0]["headers"])
    assert landed, "the redirect was not followed: the test proves nothing"
    assert not SECRETS & set(landed[0]["headers"])


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_request_json_keeps_the_token_and_the_key_off_a_redirect(hosts, method):
    site, asked, landed = hosts
    bl_site_client.request_json(method, f"{site}/api/site/status", token=TOKEN,
                                headers={"X-Automation-Key": KEY}, body={} if method == "POST" else None)
    _assert_secret_stayed(asked, landed, SECRETS)


def test_site_setup_keeps_the_key_and_the_token_off_a_redirect(hosts):
    site, asked, landed = hosts
    bl_site_setup._http_json("POST", f"{site}/api/auth/login", {"password": "pw"}, token=TOKEN,
                             headers={"X-Automation-Key": KEY})
    _assert_secret_stayed(asked, landed, SECRETS)


def test_logo_upload_keeps_the_token_off_a_redirect(hosts, monkeypatch):
    site, asked, landed = hosts
    monkeypatch.setattr(bl_site_setup, "_download_logo", lambda _url: (b"\x89PNG", "image/png", "logo.png"))
    bl_site_setup._upload_logo(site, TOKEN, "https://logo.example/x.png")
    _assert_secret_stayed(asked, landed, {"authorization"})


def test_product_enrich_keeps_the_token_off_a_redirect(hosts, monkeypatch):
    site, asked, landed = hosts
    monkeypatch.setattr(enrich, "platform_refusal", lambda _tool: None)
    monkeypatch.setattr(enrich, "_get_site_credentials", lambda: (site, "pw"))
    monkeypatch.setattr(enrich, "_get_jwt", lambda _url, _pw: TOKEN)
    enrich._our_product("SKU-1")
    _assert_secret_stayed(asked, landed, {"authorization"})


def test_liderpapel_sync_keeps_the_token_off_a_redirect(hosts):
    site, asked, landed = hosts
    liderpapel._request("GET", f"{site}/api/sync/liderpapel/status", TOKEN, 5)
    _assert_secret_stayed(asked, landed, {"authorization"})


def test_public_net_keeps_the_key_off_a_followed_redirect(hosts):
    site, asked, landed = hosts
    status, _h, _b = public_net.request(
        "GET", f"{site}/api/site/status", {"X-Automation-Key": KEY, "Authorization": f"Bearer {TOKEN}"},
        None, timeout=5, max_bytes=65536, allow_local=True)
    assert status == 200
    _assert_secret_stayed(asked, landed, SECRETS)
