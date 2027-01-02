"""Tests for the shared login helper every bl_site_* tool imports.

The Turnstile-bypass header is the point: a client site with Turnstile
enabled on /login (see bl-site-package src/api/auth.js) rejects a bare
password login from rental automation. BL_SITE_AUTOMATION_KEY, when a
profile has one, must ride along as a header so that login keeps working
without weakening the panel password check on the server side.
"""

import json

import pytest

from tools import bl_site_publish_tool as publish


@pytest.fixture(autouse=True)
def clear_jwt_cache():
    publish._jwt_cache.clear()
    yield
    publish._jwt_cache.clear()


class _FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture_request(monkeypatch):
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["headers"] = dict(req.header_items())
        captured["url"] = req.full_url
        return _FakeResponse({"token": "jwt-token"})

    monkeypatch.setattr(publish.urllib.request, "urlopen", fake_urlopen)
    return captured


def test_login_sends_automation_key_header_when_configured(monkeypatch):
    monkeypatch.setattr(publish, "_get_automation_key", lambda: "rental-shared-secret")
    captured = _capture_request(monkeypatch)

    token = publish._get_jwt("https://cliente.example", "panel-password")

    assert token == "jwt-token"
    assert captured["headers"].get("X-automation-key") == "rental-shared-secret"


def test_login_omits_automation_key_header_when_not_configured(monkeypatch):
    monkeypatch.setattr(publish, "_get_automation_key", lambda: None)
    captured = _capture_request(monkeypatch)

    publish._get_jwt("https://cliente.example", "panel-password")

    assert "X-automation-key" not in captured["headers"]


def test_automation_key_comes_from_the_service_env_never_the_profile(monkeypatch):
    """It passes Turnstile on every client site, so no rental's .env may hold it."""
    from agent.secret_scope import reset_secret_scope, set_secret_scope

    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", "the-secret")
    token = set_secret_scope({"BL_SITE_URL": "https://cliente.example"})
    try:
        assert publish._get_automation_key() == "the-secret"
        monkeypatch.delenv("BL_SITE_AUTOMATION_KEY")
        assert publish._get_automation_key() is None
    finally:
        reset_secret_scope(token)


def test_download_bytes_fetches_a_url(monkeypatch):
    captured = {}

    class _FakeBinaryResponse:
        def read(self, n=-1):
            return b"http-image-bytes"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        return _FakeBinaryResponse()

    monkeypatch.setattr(publish.urllib.request, "urlopen", fake_urlopen)

    data = publish._download_bytes("https://cdn.example/cover.png")

    assert data == b"http-image-bytes"
    assert captured["url"] == "https://cdn.example/cover.png"


def test_download_bytes_reads_a_local_path(tmp_path):
    local_file = tmp_path / "openrouter_gen_20260901_a11dc223.png"
    local_file.write_bytes(b"local-image-bytes")

    data = publish._download_bytes(str(local_file))

    assert data == b"local-image-bytes"


def test_download_bytes_raises_for_a_missing_local_path():
    with pytest.raises(RuntimeError, match="Could not read local image file"):
        publish._download_bytes("/no/such/file.png")


def test_site_context_on_a_bl_site_reads_the_public_config_without_the_token(monkeypatch):
    # The Site Launch job has no terminal: this is how it reads the site it fills (2026-12-21).
    calls = []

    def fake_http(method, url, body=None, token=None, headers=None, timeout=None):
        calls.append((method, url, token))
        return {"company_name": "Smart", "default_language": "de", "page_index_title": ""}

    monkeypatch.setattr(publish, "_http_json", fake_http)
    out = json.loads(publish._READ_ACTIONS["site_context"]("https://cliente.example", "jwt-token", None))

    assert out["default_language"] == "de" and out["old_site_url"] == ""
    monkeypatch.setattr("hermes_cli.config.get_env_value", {"OLD_SITE_URL": "https://antes.example"}.get)
    again = json.loads(publish._READ_ACTIONS["site_context"]("https://cliente.example", "jwt-token", None))
    assert again["old_site_url"] == "https://antes.example"  # an agent with no shell cannot read the variable
    assert calls[:1] == [("GET", "https://cliente.example/api/site/config", None)]
