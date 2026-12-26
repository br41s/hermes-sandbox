"""Tests for the daily biglobster.top maintenance check.

Network is never touched: every call goes through an ``httpx.MockTransport``
built from a path → response table, and ``main`` accepts an injected client.
"""

import importlib.util
import json
import sys
from pathlib import Path

import httpx

_MODULE_PATH = (
    Path(__file__).resolve().parents[2] / "maintenance" / "biglobster_daily_check.py"
)
_spec = importlib.util.spec_from_file_location("biglobster_daily_check", _MODULE_PATH)
mod = importlib.util.module_from_spec(_spec)
sys.modules["biglobster_daily_check"] = mod
_spec.loader.exec_module(mod)

BASE = "https://example.test"
DIGITS = "15755735553"
PAGE_PATHS = (
    "/index.html",
    "/es/index.html",
    "/agents-for-rent.html",
    "/es/agentes-en-alquiler.html",
    "/pricing.html",
    "/es/precios.html",
    "/contact.html",
    "/es/contact.html",
)


def link_page(phone=True):
    body = f'<a href="https://wa.me/{DIGITS}">WhatsApp</a>'
    if phone:
        body += f'<a href="tel:+{DIGITS}">{DIGITS}</a>'
    return f"<html><body>{body}</body></html>"


def health(**overrides):
    data = {
        "status": "ok",
        "contact": "enabled",
        "payments": "enabled",
        "bankTransfer": "disabled",
        "turnstile": "enforced",
        "voicemail": "on",
        "maintTest": "on",
        "sha": "abcdef1234",
    }
    data.update(overrides)
    return data


def contact(body=None):
    """The site's /api/contact, gating on the bearer token and the test flag."""

    def handler(request):
        if request.headers.get("Authorization") != "Bearer tok":
            return httpx.Response(401, json={"ok": False})
        if json.loads(request.content).get("test") is not True:
            return httpx.Response(400, json={"ok": False})
        if body is not None:
            return httpx.Response(200, json=body)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "test": True,
                "owner_email": {"sent": True, "error": None},
            },
        )

    return handler


class Site:
    """Healthy live site, overridable per path, recording every POST."""

    def __init__(self, overrides=None):
        self.posts = []
        self.table = {
            path: httpx.Response(200, text=link_page()) for path in PAGE_PATHS
        }
        self.table["/health"] = httpx.Response(200, json=health())
        self.table["/api/contact"] = contact()
        self.table.update(overrides or {})

    def handler(self, request):
        if request.method == "POST":
            self.posts.append(request)
        entry = self.table.get(request.url.path)
        if entry is None:
            return httpx.Response(404)
        if callable(entry):
            return entry(request)
        return entry

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def run(site, token="tok"):
    with site.client() as client:
        return mod.run_checks(client, BASE, token, DIGITS)


def named(checks, name):
    return next(check for check in checks if check.name == name)


def test_all_checks_pass():
    checks, sha = run(Site())
    assert all(check.ok for check in checks)
    assert [check.name for check in checks] == [
        "web",
        "estado",
        "enlaces",
        "formulario",
    ]
    text = mod.render(checks, sha)
    assert text.startswith("✅")
    assert "abcdef1" in text


def test_broken_page_fails_web_only():
    site = Site({"/pricing.html": httpx.Response(500)})
    checks, sha = run(site)
    web = named(checks, "web")
    assert not web.ok
    assert "/pricing.html respondió 500" in web.detail
    assert all(named(checks, name).ok for name in ("estado", "enlaces", "formulario"))
    text = mod.render(checks, sha)
    assert text.startswith("❌ TEST FALLIDO")
    assert "Bien: estado, enlaces, formulario" in text


def test_health_flag_mismatch_fails_estado():
    site = Site({"/health": httpx.Response(200, json=health(payments="disabled"))})
    checks, _sha = run(site)
    estado = named(checks, "estado")
    assert not estado.ok
    assert "payments=disabled" in estado.detail


def test_missing_phone_link_fails_enlaces():
    site = Site({"/contact.html": httpx.Response(200, text=link_page(phone=False))})
    checks, _sha = run(site)
    enlaces = named(checks, "enlaces")
    assert not enlaces.ok
    assert "falta teléfono en /contact.html" in enlaces.detail


def test_wrong_token_fails_formulario():
    checks, _sha = run(Site(), token="malo")
    formulario = named(checks, "formulario")
    assert not formulario.ok
    assert formulario.detail == "token rechazado (401)"


def test_owner_mail_not_sent_fails_formulario():
    body = {
        "ok": True,
        "test": True,
        "owner_email": {"sent": False, "error": "smtp_error"},
    }
    site = Site({"/api/contact": contact(body=body)})
    checks, _sha = run(site)
    formulario = named(checks, "formulario")
    assert not formulario.ok
    assert "smtp_error" in formulario.detail


def test_missing_token_skips_the_request():
    site = Site()
    checks, _sha = run(site, token=None)
    formulario = named(checks, "formulario")
    assert not formulario.ok
    assert formulario.detail == "MAINT_TEST_TOKEN no configurado"
    assert site.posts == []


def test_site_without_test_mode_fails_formulario():
    site = Site({"/api/contact": contact(body={"ok": True})})
    checks, _sha = run(site)
    formulario = named(checks, "formulario")
    assert not formulario.ok
    assert "falta desplegar" in formulario.detail


def test_bank_transfer_turned_back_on_is_reported():
    site = Site({"/health": httpx.Response(200, json=health(bankTransfer="enabled"))})
    checks, _sha = run(site)
    assert any("bankTransfer=enabled" in c.detail for c in checks if not c.ok)


def test_health_unreachable_fails_estado_without_raising():
    def broken(request):
        raise httpx.ConnectError("boom", request=request)

    checks, _sha = run(Site({"/health": broken}))
    estado = named(checks, "estado")
    assert not estado.ok
    assert estado.detail == "sin respuesta (ConnectError)"


def test_main_returns_zero_on_a_failed_check(monkeypatch):
    monkeypatch.setenv("MAINT_TEST_TOKEN", "tok")
    site = Site({"/pricing.html": httpx.Response(500)})
    with site.client() as client:
        assert mod.main(client=client) == 0
