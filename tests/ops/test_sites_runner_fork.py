"""The host runner's create_instance follows the hand recipe and never deletes anything.

Coolify and the new site are faked: the test pins the calls (app from the GitHub App, auto-deploy
off, /app/data, the two env vars, deploy) and the report Hermes receives in each outcome.
"""
import importlib.util
import re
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
    monkeypatch.setattr(runner, "automation_key", lambda: "k" * 32)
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
                       ("POST", "/applications/app123/envs"), ("GET", "/deploy?uuid=app123&force=false")]
    app = fake[0][2]
    assert app["git_repository"] == "br41s/bl-site-package" and app["domains"] == report["site_url"]
    assert fake[1][2] == {"is_auto_deploy_enabled": False} and fake[2][2]["mount_path"] == "/app/data"
    assert {fake[3][2]["key"], fake[4][2]["key"]} == {"TRUST_PROXY_HOPS", "RENTAL_AUTOMATION_KEY"}
    assert not any(m == "DELETE" for m, _ in methods)


def test_a_site_that_never_comes_up_is_reported_with_its_app_and_left_in_place(fake, monkeypatch):
    monkeypatch.setattr(runner, "site_json", lambda url: None)
    monkeypatch.setattr(runner, "READY_TIMEOUT", 0)
    report = runner.create_instance("token")
    assert not report["ok"] and report["coolify_uuid"] == "app123" and "setup/status" in report["error"]
    assert not any(m == "DELETE" for m, _, _ in fake)


def test_no_automation_key_creates_nothing(fake, monkeypatch):
    def missing():
        raise RuntimeError("the Hermes container has no BL_SITE_AUTOMATION_KEY")
    monkeypatch.setattr(runner, "automation_key", missing)
    report = runner.create_instance("token")
    assert not report["ok"] and report["coolify_uuid"] == "" and fake == []


def test_an_error_never_carries_the_automation_key(fake, monkeypatch):
    def echo_body(method, path, token, body=None):
        fake.append((method, path, body))
        if path.endswith("/envs") and body["key"] == "RENTAL_AUTOMATION_KEY":
            raise ValueError(f"rejected value {body['value']}")
        return {"uuid": "app123"} if path == "/applications/private-github-app" else {}
    monkeypatch.setattr(runner, "coolify", echo_body)
    report = runner.create_instance("token")
    assert not report["ok"] and report["error"] == "Coolify refused RENTAL_AUTOMATION_KEY (detail withheld)"
    assert report["coolify_uuid"] == "app123"
