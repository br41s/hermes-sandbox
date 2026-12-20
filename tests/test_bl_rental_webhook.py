"""Tests for the payment-confirmed rental provisioning webhook.

Covers the two things that make this endpoint safe to expose to a paid
checkout flow: it authenticates every request itself, and a Stripe retry can
never provision the same order twice.
"""

import hashlib
import hmac
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as whook
from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS

SECRET = "test-shared-secret"

VALID_ANSWERS = {
    "company_name": "Fontanería García",
    "sector": "Instalaciones",
    "notify_email": "hola@garcia.example",
}


def _order(**overrides) -> dict:
    body = {
        "order_id": "ord_123",
        "slug": "bl-cliente-garcia",
        "client_name": "Fontanería García",
        "openrouter_key": "sk-or-v1-test",
        "agents": ["site-setup"],
        "questionnaire": VALID_ANSWERS,
    }
    body.update(overrides)
    return body


def _post(client: TestClient, body: dict, *, secret=SECRET, timestamp=None, tamper=False):
    raw = json.dumps(body).encode()
    ts = str(int(time.time())) if timestamp is None else str(timestamp)
    sig = hmac.new(secret.encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if tamper:
        sig = "0" * 64
    return client.post(
        "/api/bl/rental/provision",
        content=raw,
        headers={
            "content-type": "application/json",
            whook.SIGNATURE_HEADER: f"sha256={sig}",
            whook.TIMESTAMP_HEADER: ts,
        },
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(whook.SECRET_ENV_VAR, SECRET)
    monkeypatch.setattr(whook, "_notify_ceo", lambda text: None)
    # A claimed instance is probed before and after a failure; by default it stays blank (tests
    # that need otherwise use _site). The real probe would reach out to the example hosts.
    monkeypatch.setattr(whook, "_setup_status", lambda url: BLANK)
    app = FastAPI()
    app.include_router(whook.router)
    return TestClient(app)


@pytest.fixture
def pool(tmp_path):
    """A pool with one blank instance to claim."""
    (tmp_path / whook.INSTANCES_FILENAME).write_text(
        json.dumps({"instances": [{"site_url": "https://bl-blank-01.example", "status": "free"}]}),
        encoding="utf-8",
    )
    return tmp_path / whook.INSTANCES_FILENAME


BLANK = {"configured": False, "company_name": ""}
SET_UP = {"configured": True, "company_name": "Fontanería García"}


def _site(monkeypatch, **answers):
    """``_setup_status`` per host: a list of answers, one per probe, the last one sticky."""
    def status(url):
        seen = answers[url.split("//")[1]]
        return seen.pop(0) if len(seen) > 1 else seen[0]
    monkeypatch.setattr(whook, "_setup_status", status)


def _stub_provision(monkeypatch, calls: list, outcome=None):
    """Replace the blocking provisioning call. outcome=None means success."""

    def fake(order, site_url, panel_password):
        calls.append({"order_id": order.order_id, "site_url": site_url, "password": panel_password})
        if outcome is not None:
            return outcome
        return None, "", {"profile": order.slug, "jobs": [{"job_id": "job_1"}], "site_setup": {"ok": True}}

    monkeypatch.setattr(whook, "_run_provision", fake)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def test_route_is_on_the_dashboard_auth_allowlist():
    # The BigLobster server-to-server call has no OAuth cookie; if this drifts
    # out of the allowlist every paid order 401s at the gate before the HMAC
    # check ever runs.
    assert "/api/bl/rental/provision" in PUBLIC_API_PATHS


def test_unsigned_request_is_rejected(client):
    resp = client.post("/api/bl/rental/provision", json=_order())
    assert resp.status_code == 401


def test_bad_signature_is_rejected(client, pool):
    resp = _post(client, _order(), tamper=True)
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"


def test_wrong_secret_is_rejected(client, pool):
    resp = _post(client, _order(), secret="not-the-secret")
    assert resp.status_code == 401


def test_stale_timestamp_is_rejected(client, pool):
    stale = int(time.time()) - whook.MAX_TIMESTAMP_SKEW_SECONDS - 60
    resp = _post(client, _order(), timestamp=stale)
    assert resp.status_code == 401
    assert "replay window" in resp.json()["detail"]


def test_route_fails_closed_without_a_configured_secret(client, monkeypatch):
    monkeypatch.delenv(whook.SECRET_ENV_VAR)
    resp = _post(client, _order())
    assert resp.status_code == 503
    assert resp.json()["code"] == "not_configured"


# ---------------------------------------------------------------------------
# Happy path + idempotency
# ---------------------------------------------------------------------------

def test_provisions_and_returns_panel_credentials(client, pool, monkeypatch, tmp_path):
    calls: list = []
    _stub_provision(monkeypatch, calls)

    resp = _post(client, _order())
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "provisioned"
    assert body["profile"] == "bl-cliente-garcia"
    assert body["site_url"] == "https://bl-blank-01.example"
    assert body["panel_url"] == "https://bl-blank-01.example/panel"
    # Generated for the buyer when the order doesn't carry one.
    assert body["panel_password"]
    assert len(calls) == 1

    # The claimed instance is no longer free.
    instances = json.loads((tmp_path / whook.INSTANCES_FILENAME).read_text())["instances"]
    assert instances[0]["status"] == "claimed"
    assert instances[0]["order_id"] == "ord_123"


def test_retried_webhook_does_not_double_provision(client, pool, monkeypatch):
    calls: list = []
    _stub_provision(monkeypatch, calls)

    first = _post(client, _order())
    second = _post(client, _order())

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["idempotent_replay"] is True
    # Same profile and, crucially, the same panel password — a fresh one would
    # lock the buyer out of the panel they were already emailed.
    assert second.json()["panel_password"] == first.json()["panel_password"]
    assert len(calls) == 1, "a Stripe retry must not provision a second time"


def test_explicit_site_url_bypasses_the_pool(client, pool, monkeypatch, tmp_path):
    calls: list = []
    _stub_provision(monkeypatch, calls)

    resp = _post(client, _order(site_url="https://already-mine.example"))
    assert resp.status_code == 200
    assert calls[0]["site_url"] == "https://already-mine.example"
    instances = json.loads((tmp_path / whook.INSTANCES_FILENAME).read_text())["instances"]
    assert instances[0]["status"] == "free"


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------

def test_empty_pool_returns_503_and_provisions_nothing(client, monkeypatch):
    calls: list = []
    _stub_provision(monkeypatch, calls)

    resp = _post(client, _order())
    assert resp.status_code == 503
    assert resp.json()["code"] == "no_instance_available"
    assert calls == []


@pytest.mark.parametrize(
    "code,status",
    [
        ("invalid_api_key", 400),
        ("invalid_questionnaire", 400),
        ("slug_collision", 409),
        ("site_already_claimed", 409),
        ("site_unreachable", 502),
        ("internal", 500),
    ],
)
def test_failure_codes_map_to_retryability(client, pool, monkeypatch, code, status):
    _stub_provision(monkeypatch, [], outcome=(code, "boom", None))
    resp = _post(client, _order())
    assert resp.status_code == status
    assert resp.json()["code"] == code


def test_failed_order_releases_its_pooled_instance_and_can_retry(client, pool, monkeypatch, tmp_path):
    _stub_provision(monkeypatch, [], outcome=("site_unreachable", "down", None))
    assert _post(client, _order()).status_code == 502

    instances = json.loads((tmp_path / whook.INSTANCES_FILENAME).read_text())["instances"]
    assert instances[0]["status"] == "free", "a failed order must not burn a blank instance"

    calls: list = []
    _stub_provision(monkeypatch, calls)
    assert _post(client, _order()).status_code == 200
    assert len(calls) == 1


def test_a_failure_after_the_sites_setup_keeps_the_instance_and_its_password(client, pool, monkeypatch, tmp_path):
    """Canary 2026-12-16: s-b19yx7 went back to the pool as free, set up under a password nobody
    kept; every later order claiming it would fail the same way."""
    first: list = []
    _stub_provision(monkeypatch, first, outcome=("site_already_claimed", "login 400", None))
    _site(monkeypatch, **{"bl-blank-01.example": [BLANK, SET_UP]})
    assert _post(client, _order()).status_code == 409

    instances = json.loads((tmp_path / whook.INSTANCES_FILENAME).read_text())["instances"]
    assert instances[0]["status"] == "claimed" and instances[0]["order_id"] == "ord_123"
    record = json.loads((tmp_path / whook.ORDERS_FILENAME).read_text())["ord_123"]
    assert record["site_url"] == first[0]["site_url"] and record["panel_password"] == first[0]["password"]

    again: list = []
    _stub_provision(monkeypatch, again)
    # A password on the retried order cannot sign in to an instance set up with the kept one.
    assert _post(client, _order(panel_password="otra-contrasena-12")).status_code == 200
    assert again == [{"order_id": "ord_123", "site_url": first[0]["site_url"], "password": first[0]["password"]}]


def test_an_instance_kept_for_one_order_is_never_reused_by_another(client, pool, monkeypatch, tmp_path):
    _stub_provision(monkeypatch, [], outcome=("internal", "boom", None))
    _site(monkeypatch, **{"bl-blank-01.example": [BLANK, SET_UP]})
    assert _post(client, _order()).status_code == 500

    _stub_provision(monkeypatch, [])
    resp = _post(client, _order(order_id="ord_456", slug="bl-otro"))
    assert resp.status_code == 503 and resp.json()["code"] == "no_instance_available"


def test_an_instance_set_up_before_the_claim_leaves_the_pool_and_the_next_one_is_used(
        client, monkeypatch, tmp_path):
    """The canary's own case: s-b19yx7 carries its company name under a password nobody kept, so
    only "blank when claimed" tells this order's setup apart."""
    (tmp_path / whook.INSTANCES_FILENAME).write_text(json.dumps({"instances": [
        {"site_url": "https://bl-blank-01.example", "status": "free"},
        {"site_url": "https://bl-blank-02.example", "status": "free"}]}), encoding="utf-8")
    notices: list = []
    monkeypatch.setattr(whook, "_notify_ceo", notices.append)
    _site(monkeypatch, **{"bl-blank-01.example": [SET_UP], "bl-blank-02.example": [BLANK]})
    calls: list = []
    _stub_provision(monkeypatch, calls)

    assert _post(client, _order()).status_code == 200
    assert [c["site_url"] for c in calls] == ["https://bl-blank-02.example"]
    poisoned, used = json.loads((tmp_path / whook.INSTANCES_FILENAME).read_text())["instances"]
    assert poisoned["status"] == "broken" and poisoned["broken_order_id"] == "ord_123"
    assert used["status"] == "claimed" and used["order_id"] == "ord_123"
    assert any("bl-blank-01.example was already set up" in n for n in notices)


def test_a_pool_of_set_up_instances_fails_as_empty(client, pool, monkeypatch, tmp_path):
    _site(monkeypatch, **{"bl-blank-01.example": [SET_UP]})
    calls: list = []
    _stub_provision(monkeypatch, calls)
    resp = _post(client, _order())
    assert resp.status_code == 503 and resp.json()["code"] == "no_instance_available" and calls == []
    record = json.loads((tmp_path / whook.ORDERS_FILENAME).read_text())["ord_123"]
    assert record["status"] == "failed" and record["code"] == "no_instance_available"


@pytest.mark.parametrize(("before", "after"), [(BLANK, None), (None, SET_UP)])
def test_an_instance_nobody_can_vouch_for_leaves_the_pool(client, pool, monkeypatch, tmp_path, before, after):
    """Unreadable after the failure, or set up although unreadable when claimed: kept for the order
    it could fail every retry the same way, and freed it could fail the next order."""
    notices: list = []
    monkeypatch.setattr(whook, "_notify_ceo", notices.append)
    first: list = []
    _stub_provision(monkeypatch, first, outcome=("site_unreachable", "down", None))
    _site(monkeypatch, **{"bl-blank-01.example": [before, after]})
    assert _post(client, _order()).status_code == 502

    [entry] = json.loads((tmp_path / whook.INSTANCES_FILENAME).read_text())["instances"]
    assert entry["status"] == "broken" and "order_id" not in entry
    record = json.loads((tmp_path / whook.ORDERS_FILENAME).read_text())["ord_123"]
    assert record["panel_password"] == first[0]["password"]  # for whoever resets it
    assert "out of the pool" in notices[-1] and first[0]["password"] not in notices[-1]

    _stub_provision(monkeypatch, [])
    assert _post(client, _order()).json()["code"] == "no_instance_available"  # never the broken one again


@pytest.mark.parametrize(("status", "ours", "fate"), [
    (None, True, "retire"), (BLANK, False, "release"), (SET_UP, True, "keep"), (SET_UP, False, "retire")])
def test_what_a_failed_order_does_with_its_instance(monkeypatch, status, ours, fate):
    monkeypatch.setattr(whook, "_setup_status", lambda url: status)
    assert whook._after_failure("https://s-abc123.sites.biglobster.top", ours) == fate


def test_an_unreadable_instance_reads_as_unknown(monkeypatch):
    def unreachable(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(whook.urllib.request, "urlopen", unreachable)
    assert whook._setup_status("https://s-abc123.sites.biglobster.top") is None


def test_the_setup_status_is_read_with_our_user_agent(monkeypatch):
    """Cloudflare answers 403 to urllib's default User-Agent (cliente.biglobster.top, 2026-12-20)."""
    seen = {}

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit):
            return b'{"configured": true, "company_name": "Demo"}'

    def urlopen(request, timeout):
        seen["url"], seen["ua"] = request.full_url, request.get_header("User-agent")
        return Answer()

    monkeypatch.setattr(whook.urllib.request, "urlopen", urlopen)
    assert whook._setup_status("https://cliente.biglobster.top/") == {"configured": True, "company_name": "Demo"}
    assert seen == {"url": "https://cliente.biglobster.top/api/setup/status", "ua": whook.USER_AGENT}


def test_order_stuck_in_progress_by_a_crash_can_be_retaken(client, pool, monkeypatch, tmp_path):
    (tmp_path / whook.ORDERS_FILENAME).write_text(
        json.dumps({"ord_123": {"status": "in_progress",
                                "started_at": int(time.time()) - whook.STALE_IN_PROGRESS_SECONDS - 1}}),
        encoding="utf-8",
    )
    calls: list = []
    _stub_provision(monkeypatch, calls)
    assert _post(client, _order()).status_code == 200
    assert len(calls) == 1


def test_concurrent_duplicate_is_held_off_with_409(client, pool, tmp_path):
    (tmp_path / whook.ORDERS_FILENAME).write_text(
        json.dumps({"ord_123": {"status": "in_progress", "started_at": int(time.time())}}),
        encoding="utf-8",
    )
    resp = _post(client, _order())
    assert resp.status_code == 409
    assert resp.json()["status"] == "in_progress"


def test_malformed_payload_is_a_400_not_a_crash(client, pool):
    resp = _post(client, {"order_id": "ord_9"})  # missing required fields
    assert resp.status_code == 400
    assert resp.json()["code"] == "invalid_order"


def test_the_connect_pages_choices_reach_provision_and_default_as_before(monkeypatch):
    """runs_per_week, publish_mode and customer_lang are optional: a webhook body without them
    provisions exactly as before (provision()'s own defaults)."""
    import scripts.provision_bl_client as mod

    seen = []
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.append(kw) or {"profile": "p", "jobs": []})
    base = {"order_id": "o", "slug": "bl-x", "client_name": "X", "openrouter_key": "k", "agents": ["gap-hunter"]}
    assert whook._run_provision(whook.RentalOrder(**base), "https://s.example", "pw")[0] is None
    assert whook._run_provision(whook.RentalOrder(**base, runs_per_week=5, publish_mode="draft",
                                                  customer_lang="en"), "https://s.example", "pw")[0] is None
    assert (seen[0]["runs_per_week"], seen[0]["publish_mode"], seen[0]["customer_lang"]) == (
        mod.DEFAULT_RUNS_PER_WEEK, "live", "es")
    assert (seen[1]["runs_per_week"], seen[1]["publish_mode"], seen[1]["customer_lang"]) == (5, "draft", "en")


def test_a_new_rental_gets_the_fleet_model_not_the_undated_alias(monkeypatch):
    """provision() with no model takes HERMES_DEFAULT_MODEL, the one boot stamps on every profile;
    DEFAULT_MODEL only when the service env has none (canary, 2026-12-16)."""
    import scripts.provision_bl_client as mod

    monkeypatch.setenv("HERMES_DEFAULT_MODEL", " deepseek/deepseek-v4.1-flash-1017 ")
    assert mod.default_model() == "deepseek/deepseek-v4.1-flash-1017"
    monkeypatch.setenv("HERMES_DEFAULT_MODEL", "")
    assert mod.default_model() == mod.DEFAULT_MODEL
    monkeypatch.delenv("HERMES_DEFAULT_MODEL")
    assert mod.default_model() == mod.DEFAULT_MODEL


def test_an_order_carrying_a_fal_key_provisions_without_it(monkeypatch):
    """A rental pays its images on its own OpenRouter key only (Brais, 2026-12-16): a webhook
    body that still sends ``fal_key`` / ``image_model`` is accepted, and neither reaches provision()."""
    import scripts.provision_bl_client as mod

    seen = []
    monkeypatch.setattr(mod, "provision", lambda **kw: seen.append(kw) or {"profile": "p", "jobs": []})
    order = whook.RentalOrder(order_id="o", slug="bl-x", client_name="X", openrouter_key="k",
                              agents=["gap-hunter"], fal_key="fal-id:secret", image_model="fal-ai/flux-2-pro")
    assert whook._run_provision(order, "https://s.example", "pw")[0] is None
    assert not {"fal_key", "image_model"} & set(seen[0])
