"""End-to-end test of the deterministic template application.

Runs apply_site_template against a real HTTP server that mimics
bl-site-package's contract (``/api/setup/status``, ``/api/setup/complete``,
``/api/auth/login``, ``/api/site/texts``, ``/api/site/logo``). Mocks would hide
exactly the bugs that matter here — the multipart logo encoding, the
already-configured branch, and the order of the calls.
"""

import json
import struct
import threading
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from scripts.bl_site_setup import SiteSetupError, apply_site_template, validate_answers

ANSWERS = {
    "company_name": "Fontanería García",
    "sector": "Instalaciones",
    "notify_email": "hola@garcia.example",
    "legal_name": "García e Hijos SL",
    "biz_city": "Vigo",
}


def _tiny_png() -> bytes:
    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        + chunk(b"IEND", b"")
    )


class _FakeSite(BaseHTTPRequestHandler):
    state: dict = {}

    def log_message(self, *args):  # silence the test output
        pass

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/setup/status":
            self._json(200, {"configured": self.state.get("configured", False)})
        elif self.path == "/logo.png":
            data = _tiny_png()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        self.state.setdefault("calls", []).append(self.path)

        if self.path == "/api/setup/complete":
            if self.state.get("configured"):
                self._json(409, {"error": "already configured"})
                return
            # bl-site-package 1.38.0: an instance with RENTAL_AUTOMATION_KEY wants it here.
            self.state["setup_key_sent"] = self.headers.get("X-Automation-Key")
            required = self.state.get("required_key")
            if required and self.headers.get("X-Automation-Key") != required:
                self._json(403, {"error": "automation key required"})
                return
            self.state["setup"] = json.loads(raw)
            self.state["configured"] = True
            self._json(200, {"success": True})
        elif self.path == "/api/auth/login":
            # Turnstile on (every pool instance since 2026-12-15): without the automation key the
            # site wants a captcha token it never gets, and answers 400.
            self.state["login_key_sent"] = self.headers.get("X-Automation-Key")
            turnstile = self.state.get("turnstile_key")
            if turnstile and self.headers.get("X-Automation-Key") != turnstile:
                self._json(400, {"error": "Verificación anti-bots requerida"})
                return
            if json.loads(raw).get("password") != self.state.get("setup", {}).get("panelPassword"):
                self._json(401, {"error": "bad password"})
                return
            self._json(200, {"token": "jwt-token"})
        elif self.path == "/api/site/texts":
            assert self.headers.get("Authorization") == "Bearer jwt-token"
            self.state["texts"] = json.loads(raw)
            self._json(200, {"success": True})
        elif self.path == "/api/site/logo":
            assert self.headers.get("Authorization") == "Bearer jwt-token"
            assert b'name="logo"; filename="logo.png"' in raw
            assert _tiny_png() in raw
            self.state["logo"] = True
            self._json(200, {"success": True, "path": "/uploads/logo.png"})
        else:
            self._json(404, {"error": "not found"})


@pytest.fixture
def site():
    _FakeSite.state = {}
    server = HTTPServer(("127.0.0.1", 0), _FakeSite)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}", _FakeSite.state
    server.shutdown()
    server.server_close()


def test_applies_the_whole_template_on_a_blank_instance(site):
    url, state = site
    report = apply_site_template(
        url, "panel-pw-123", {**ANSWERS, "logo_url": f"{url}/logo.png"},
        "sk-or-v1-test", image_model="fal-ai/flux-2/klein/9b",
    )

    assert report["setup_completed"] is True
    assert state["setup"] == {
        "companyName": "Fontanería García",
        "sector": "Instalaciones",
        "panelPassword": "panel-pw-123",
        "openrouterApiKey": "sk-or-v1-test",
    }
    # Verbatim copy — the buyer's own words, no model in the path.
    assert state["texts"]["legal_name"] == "García e Hijos SL"
    assert state["texts"]["biz_city"] == "Vigo"
    assert state["texts"]["image_model"] == "fal-ai/flux-2/klein/9b"
    assert report["logo"] == "/uploads/logo.png"
    # The copywriting fields are NOT touched here — that's the agent's job.
    assert not any(k.startswith("page_") for k in state["texts"])


def test_reapplying_on_an_already_configured_instance_converges(site):
    url, state = site
    apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")
    report = apply_site_template(url, "panel-pw-123", {**ANSWERS, "biz_city": "Pontevedra"}, "sk-or-v1-test")

    # A retried provision must not fail on the self-sealing setup endpoint.
    assert report["setup_completed"] is False
    assert state["texts"]["biz_city"] == "Pontevedra"


def test_instance_claimed_under_another_password_is_reported_not_overwritten(site):
    url, _ = site
    apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")
    with pytest.raises(SiteSetupError) as exc:
        apply_site_template(url, "a-different-password", ANSWERS, "sk-or-v1-test")
    assert exc.value.code == "site_already_claimed"


def test_a_broken_logo_never_fails_a_paid_order(site):
    url, state = site
    report = apply_site_template(
        url, "panel-pw-123", {**ANSWERS, "logo_url": f"{url}/does-not-exist.png"}, "sk-or-v1-test"
    )
    assert report["logo"].startswith("skipped:")
    assert state["texts"]["legal_name"] == "García e Hijos SL"


def test_unreachable_instance_is_a_distinct_code():
    with pytest.raises(SiteSetupError) as exc:
        apply_site_template("http://127.0.0.1:1", "pw", ANSWERS, "sk-or-v1-test")
    assert exc.value.code == "site_unreachable"


POOL_KEY = "pool-automation-secret"


def _pool_file(home, *urls):
    (home / "bl_site_instances.json").write_text(
        json.dumps({"instances": [{"site_url": u, "status": "claimed"} for u in urls]}), encoding="utf-8")


def test_a_pool_instance_gets_the_automation_key_on_setup(site, tmp_path, monkeypatch):
    url, state = site
    state["required_key"] = POOL_KEY
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", POOL_KEY)
    _pool_file(tmp_path, url + "/")

    report = apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")

    assert report["setup_completed"] is True
    assert state["setup_key_sent"] == POOL_KEY


def test_a_host_outside_the_pool_never_gets_the_key(site, tmp_path, monkeypatch):
    url, state = site
    state["required_key"] = POOL_KEY
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", POOL_KEY)
    _pool_file(tmp_path, "https://s-other.sites.biglobster.top")

    with pytest.raises(SiteSetupError):
        apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")

    assert state["setup_key_sent"] is None


def test_no_pool_file_means_no_key(site, tmp_path, monkeypatch):
    url, state = site
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", POOL_KEY)

    report = apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")

    assert report["setup_completed"] is True
    assert state["setup_key_sent"] is None


def _scoped_read_refused(monkeypatch):
    """What multiplex does to ``get_env_value`` outside a profile scope (a web request)."""
    from hermes_cli import config

    def refuse(key):
        raise AssertionError(f"get_env_value({key!r}) from a web request raises UnscopedSecretError under multiplex")

    monkeypatch.setattr(config, "get_env_value", refuse)


def test_a_turnstile_pool_instance_is_set_up_and_signed_in_from_a_web_request(site, tmp_path, monkeypatch):
    """Canary 2026-12-16: the key read raised in the web process, then the login went out
    without the key and a Turnstile instance answered 400 after its setup had completed."""
    url, state = site
    state["required_key"] = state["turnstile_key"] = POOL_KEY
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", POOL_KEY)
    _scoped_read_refused(monkeypatch)
    _pool_file(tmp_path, url)

    report = apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")

    assert report["setup_completed"] is True and "site_url" in report["fields_written"]
    assert state["setup_key_sent"] == POOL_KEY and state["login_key_sent"] == POOL_KEY


def test_a_retry_on_a_configured_pool_instance_signs_in_with_the_key(site, tmp_path, monkeypatch):
    url, state = site
    state["turnstile_key"] = POOL_KEY
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("BL_SITE_AUTOMATION_KEY", POOL_KEY)
    _pool_file(tmp_path, url)
    state.update(configured=True, setup={"panelPassword": "panel-pw-123"})

    report = apply_site_template(url, "panel-pw-123", ANSWERS, "sk-or-v1-test")

    assert report["setup_completed"] is False and state["login_key_sent"] == POOL_KEY


def test_the_chosen_languages_go_to_the_first_setup(site):
    """Only /setup may write the default language, so they travel with it, default first."""
    url, state = site
    report = apply_site_template(
        url, "panel-pw-123", {**ANSWERS, "default_language": "de", "site_languages": "es,en"}, "sk-or-v1-test")
    assert state["setup"]["defaultLanguage"] == "de" and state["setup"]["languages"] == ["de", "es", "en"]
    assert report["languages"] == ["de", "es", "en"]
    assert "default_language" not in state["texts"] and "site_languages" not in state["texts"]


def test_spanish_alone_sends_no_languages_as_before(site):
    url, state = site
    apply_site_template(url, "panel-pw-123", {**ANSWERS, "default_language": "es"}, "sk-or-v1-test")
    assert "languages" not in state["setup"] and "defaultLanguage" not in state["setup"]
    assert "siteStyle" not in state["setup"]


def test_the_chosen_look_goes_to_the_first_setup(site):
    url, state = site
    apply_site_template(url, "panel-pw-123", {**ANSWERS, "site_style": "despacho"}, "sk-or-v1-test")
    assert state["setup"]["siteStyle"] == "despacho" and "site_style" not in state["texts"]


@pytest.mark.parametrize("answers", [{"default_language": "fr"}, {"site_languages": "es,es"},
                                     {"site_languages": "it"}, {"site_style": "brutalist"}])
def test_an_unknown_language_is_refused(answers):
    with pytest.raises(SiteSetupError):
        validate_answers({**ANSWERS, **answers})
