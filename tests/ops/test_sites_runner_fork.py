"""The host runner's create_instance follows the hand recipe and never deletes anything.

Coolify and the new site are faked: the test pins the calls (app from the GitHub App, auto-deploy
off, /app/data, the two env vars, deploy) and the report Hermes receives in each outcome.
"""
import importlib.util
import io
import re
import urllib.error
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("sites_runner", Path(__file__).parents[2] / "ops" / "sites-runner.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


@pytest.fixture
def fake(monkeypatch):
    calls = []

    def coolify(method, path, token, body=None):
        calls.append((method, path, body))
        return {"uuid": "app123"} if path == "/applications/private-github-app" else {}
    monkeypatch.setattr(runner, "coolify", coolify)
    monkeypatch.setattr(runner, "hermes_secrets", lambda: {"RENTAL_AUTOMATION_KEY": "k" * 32,
                                                        "TURNSTILE_SECRET_KEY": "t" * 32})
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    return calls


def test_a_new_instance_follows_the_recipe_and_reports_its_address(fake, monkeypatch):
    answers = iter([None, {"configured": False}])
    monkeypatch.setattr(runner, "site_json", lambda url: next(answers))
    report = runner.create_instance("token")
    assert report["ok"] and report["coolify_uuid"] == "app123"
    assert re.fullmatch(r"https://s-[a-z0-9]{6}\.sites\.biglobster\.top", report["site_url"])
    methods = [(m, p) for m, p, _ in fake]
    assert methods == [("POST", "/applications/private-github-app"), ("PATCH", "/applications/app123"),
                       ("POST", "/applications/app123/storages"), ("POST", "/applications/app123/envs"),
                       ("POST", "/applications/app123/envs"), ("POST", "/applications/app123/envs"),
                       ("POST", "/applications/app123/envs"), ("POST", "/deploy?uuid=app123&force=false")]
    app = fake[0][2]
    assert app["git_repository"] == "br41s/bl-site-package" and app["domains"] == report["site_url"]
    assert fake[1][2] == {"is_auto_deploy_enabled": False} and fake[2][2]["mount_path"] == "/app/data"
    envs = {body["key"]: body["value"] for _m, path, body in fake if path.endswith("/envs")}
    assert envs == {"TRUST_PROXY_HOPS": "1", "TURNSTILE_SITE_KEY": runner.TURNSTILE_SITE_KEY,
                    "RENTAL_AUTOMATION_KEY": "k" * 32, "TURNSTILE_SECRET_KEY": "t" * 32}
    assert not any(m == "DELETE" for m, _ in methods)


def test_a_site_that_never_comes_up_is_reported_with_its_app_and_left_in_place(fake, monkeypatch):
    monkeypatch.setattr(runner, "site_json", lambda url: None)
    monkeypatch.setattr(runner, "READY_TIMEOUT", 0)
    report = runner.create_instance("token")
    assert not report["ok"] and report["coolify_uuid"] == "app123" and "setup/status" in report["error"]
    assert not any(m == "DELETE" for m, _, _ in fake)


def test_a_missing_secret_creates_nothing(fake, monkeypatch):
    def missing():
        raise RuntimeError("the Hermes container has no BL_SITES_TURNSTILE_SECRET")
    monkeypatch.setattr(runner, "hermes_secrets", missing)
    report = runner.create_instance("token")
    assert not report["ok"] and report["coolify_uuid"] == "" and fake == []


def test_an_error_never_carries_the_automation_key(fake, monkeypatch):
    def echo_body(method, path, token, body=None):
        fake.append((method, path, body))
        if path.endswith("/envs") and body["key"] == "TURNSTILE_SECRET_KEY":
            raise ValueError(f"rejected value {body['value']}")
        return {"uuid": "app123"} if path == "/applications/private-github-app" else {}
    monkeypatch.setattr(runner, "coolify", echo_body)
    report = runner.create_instance("token")
    assert not report["ok"] and report["error"] == "Coolify refused TURNSTILE_SECRET_KEY (detail withheld)"
    assert report["coolify_uuid"] == "app123"


POOL = "https://s-ab12cd.sites.biglobster.top"


@pytest.fixture
def apps(monkeypatch):
    calls, listed = [], [{"uuid": "app1", "fqdn": POOL}, {"uuid": "hermes", "fqdn": "https://hermes.biglobster.top"}]
    services = [{"uuid": "svc1", "applications": [{"fqdn": "https://n8n.example.org"}]}, {"uuid": "svc2"}]

    def coolify(method, path, token, body=None):
        calls.append((method, path, body))
        if path == "/services/svc2":
            return {"uuid": "svc2", "applications": [{"fqdn": "https://umami.example.org"}]}
        return {"/applications": listed, "/services": services}.get(path, {})
    monkeypatch.setattr(runner, "coolify", coolify)
    return calls, listed


def test_add_domain_only_adds_redirects_www_and_restarts_with_post(apps):
    calls, _listed = apps
    report = runner.add_domain("token", {"site_url": POOL, "domain": "tienda.es", "www": True})
    assert report == {"ok": True, "coolify_uuid": "app1", "fqdn": [POOL, "https://tienda.es", "https://www.tienda.es"]}
    assert calls[3] == ("PATCH", "/applications/app1", {"domains": f"{POOL},https://tienda.es,https://www.tienda.es",
                                                         "redirect": "non-www"})
    assert calls[4] == ("POST", "/applications/app1/restart", {})
    assert not any(m == "DELETE" for m, _p, _b in calls)


def test_add_domain_again_changes_nothing_but_still_restarts(apps):
    calls, listed = apps
    listed[0]["fqdn"] = f"{POOL},https://web.tienda.es"
    report = runner.add_domain("token", {"site_url": POOL, "domain": "web.tienda.es", "www": False})
    assert report["ok"] and [m for m, _p, _b in calls] == ["GET", "GET", "GET", "POST"]


@pytest.mark.parametrize("task", [
    {"site_url": "https://hermes.biglobster.top", "domain": "tienda.es"},
    {"site_url": POOL, "domain": "hermes.biglobster.top"},
    {"site_url": POOL, "domain": "not a domain"}])
def test_add_domain_reaches_only_a_pool_app_and_a_customer_domain(apps, task):
    calls, _listed = apps
    assert not runner.add_domain("token", task)["ok"]
    assert all(m == "GET" for m, _p, _b in calls)


def test_a_site_served_by_two_apps_is_touched_by_neither(apps):
    calls, listed = apps
    listed.append({"uuid": "app2", "fqdn": POOL})
    report = runner.add_domain("token", {"site_url": POOL, "domain": "tienda.es"})
    assert not report["ok"] and "found 2" in report["error"] and [m for m, _p, _b in calls] == ["GET"]


def test_set_turnstile_withholds_coolifys_answer_since_it_carried_the_secret(apps, monkeypatch):
    calls, _listed = apps
    secret = "0x4AAAAAAsecret-" + "s" * 20

    def refuse(method, path, token, body=None):
        calls.append((method, path, body))
        if path == "/applications":
            return [{"uuid": "app1", "fqdn": POOL}]
        raise urllib.error.HTTPError(path, 422, f"bad value {secret}", None, io.BytesIO(secret.encode()))
    monkeypatch.setattr(runner, "coolify", refuse)
    report = runner.set_turnstile("token", {"site_url": POOL, "site_key": "0x4AAAAAAnew0001", "secret": secret})
    assert not report["ok"] and secret not in str(report) and "withheld" in report["error"]
    assert not runner.set_turnstile("token", {"site_url": POOL, "site_key": "nope", "secret": secret})["ok"]


def test_add_domain_refuses_a_domain_another_app_serves(apps):
    calls, listed = apps
    listed.append({"uuid": "other", "fqdn": "https://s-zz99yy.sites.biglobster.top,https://www.tienda.es"})
    report = runner.add_domain("token", {"site_url": POOL, "domain": "tienda.es", "www": True})
    assert not report["ok"] and "www.tienda.es is another app's" in report["error"]
    assert all(m == "GET" for m, _p, _b in calls)


@pytest.mark.parametrize("domain", ["n8n.example.org", "umami.example.org"])
def test_add_domain_refuses_a_domain_a_coolify_service_serves(apps, domain):
    calls, _listed = apps
    report = runner.add_domain("token", {"site_url": POOL, "domain": domain})
    assert not report["ok"] and "another app's" in report["error"] and all(m == "GET" for m, _p, _b in calls)


def test_add_domain_refuses_when_the_services_cannot_be_listed(apps, monkeypatch):
    _calls, listed = apps
    monkeypatch.setattr(runner, "coolify", lambda m, path, t, b=None: listed if path == "/applications" else {"error": 1})
    report = runner.add_domain("token", {"site_url": POOL, "domain": "tienda.es"})
    assert not report["ok"] and "services" in report["error"]
