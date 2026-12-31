"""The host runner's create_instance follows the hand recipe, and only the delete tasks delete.

Coolify and the new site are faked: the test pins the calls (app from the GitHub App, auto-deploy
off, /app/data, the two env vars, deploy) and the report Hermes receives in each outcome.
"""
import base64
import importlib.util
import io
import json
import re
import subprocess
import urllib.error
from pathlib import Path
from types import SimpleNamespace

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


# ── create_chat_inbox against a fake Chatwoot that keeps state ───────────────

CW = "https://chat.example.com"
BOT_URL = "https://wa.biglobster.top/webhook?secret=" + "s" * 43
CHAT_TASK = {"order_id": "cs_test_1", "company_name": "Tienda", "customer_email": "Ana@Tienda.es",
             "site_url": "https://tienda.es", "bot_webhook_url": BOT_URL}
CONFIG = {"CHATWOOT_URL": CW, "CHATWOOT_PLATFORM_TOKEN": "platform-token-123",
          "CHATWOOT_READER_USER_ID": "2"}
BOT_TOKEN = "botTokenSecretValue1234"


class FakeChatwoot:
    """Accounts, users, bots, inboxes and agents in memory; refuses the Account API to the platform token."""

    def __init__(self):
        self.accounts, self.bots, self.inboxes, self.agents, self.calls = [], [], [], [], []
        self.users, self.admins, self.readers = {}, set(), set()

    def __call__(self, base, method, path, token, body=None):
        assert base == CW
        self.calls.append((method, re.sub(r"/[0-9]+", "/:id", path)))
        if path.startswith("/platform/"):
            assert token == CONFIG["CHATWOOT_PLATFORM_TOKEN"]
            return self.platform(method, path, body)
        assert token == "admin-token", "the Account API refuses a platform-app token"
        account = int(path.split("/")[4])
        assert account in self.admins, "only an administrator of the account"
        return self.account_api(method, path, account, body)

    def platform(self, method, path, body):
        if (method, path) == ("GET", "/platform/api/v1/accounts"):
            return list(self.accounts)
        if (method, path) == ("POST", "/platform/api/v1/accounts"):
            self.accounts.append({"id": len(self.accounts) + 1, "name": body["name"],
                                  "custom_attributes": body["custom_attributes"]})
            return self.accounts[-1]
        if method == "GET" and (one := re.fullmatch(r"/platform/api/v1/accounts/(\d+)", path)):
            found = next((a for a in self.accounts if a["id"] == int(one[1])), None)
            if found is None:
                raise runner.ChatwootError("Chatwoot GET /platform/api/v1/accounts/:id answered 404", 404)
            return found
        if (method, path) == ("POST", "/platform/api/v1/users"):
            return self.users.setdefault(body["email"], {"id": 7, "email": body["email"]})
        if path.endswith("/account_users"):
            assert body["role"] == "administrator", "an agent sees only the inboxes it is a member of"
            (self.readers if body["user_id"] == 2 else self.admins).add(int(path.split("/")[5]))
            return {}
        if path.endswith("/token"):
            return {"access_token": "admin-token"}
        raise AssertionError(path)

    def account_api(self, method, path, account, body):
        tail = path.split("/", 5)[5]
        if tail == "agent_bots":
            if method == "GET":
                return [b for b in self.bots if b["account_id"] == account] + [{"id": 99, "name": "System", "account_id": None}]
            self.bots.append({"id": 10 + len(self.bots), "account_id": account, "name": body["name"],
                              "outgoing_url": body["outgoing_url"], "access_token": {"token": BOT_TOKEN}})
            return self.bots[-1]
        if tail.startswith("agent_bots/"):
            bot = next(b for b in self.bots if b["id"] == int(tail.split("/")[1]))
            bot.update(body)
            return bot
        if tail == "inboxes":
            if method == "GET":
                return {"payload": [i for i in self.inboxes if i["account"] == account]}
            self.inboxes.append({"id": 20 + len(self.inboxes), "account": account, "channel_type": "Channel::WebWidget",
                                 "website_url": body["channel"]["website_url"], "website_token": "WebTok1234567890",
                                 "bot": None})
            return self.inboxes[-1]
        if tail.endswith("/set_agent_bot"):
            assert body and body.get("agent_bot"), "without agent_bot Chatwoot removes the bot"
            next(i for i in self.inboxes if i["id"] == int(tail.split("/")[1]))["bot"] = body["agent_bot"]
            return {}
        if tail == "agents":
            if method == "GET":
                return list(self.agents)
            self.agents.append(body["agent"])
            return body["agent"]
        raise AssertionError(path)


@pytest.fixture
def cw(monkeypatch):
    fake = FakeChatwoot()
    monkeypatch.setattr(runner, "chatwoot", fake)
    return fake


def test_create_chat_inbox_makes_the_account_bot_inbox_and_invite(cw, capsys):
    report = runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    assert report == {"ok": True, "account_id": 1, "inbox_id": 20, "website_token": "WebTok1234567890",
                      "agent_bot_token": BOT_TOKEN, "base_url": CW}
    assert cw.accounts[0]["custom_attributes"]["bl_order_id"] == "cs_test_1"
    assert cw.bots[0]["outgoing_url"] == BOT_URL and cw.inboxes[0]["bot"] == cw.bots[0]["id"]
    assert cw.agents == [{"name": "Tienda", "email": "ana@tienda.es", "role": "administrator"}]
    assert BOT_TOKEN not in capsys.readouterr().out and "s" * 43 not in capsys.readouterr().out


def test_the_user_the_lead_bot_reads_messages_as_is_on_every_account(cw):
    """Without it the bot takes the visitor's message and says nothing (2026-12-26)."""
    runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    assert cw.readers == {1}
    cw.readers.clear()
    runner.create_phone_inbox(CONFIG, dict(CHAT_TASK))
    assert cw.readers == {1}


@pytest.mark.parametrize("reader", ["", "0", "2 or 1=1", "bot@example.com"])
def test_no_account_is_made_when_the_reading_user_is_not_configured(cw, reader):
    config = {**CONFIG, "CHATWOOT_READER_USER_ID": reader}
    for create in (runner.create_chat_inbox, runner.create_phone_inbox, runner.connect_whatsapp):
        report = create(config, dict(CHAT_TASK))
        assert not report["ok"] and "CHATWOOT_READER_USER_ID" in report["error"]
    assert cw.calls == []


def test_create_chat_inbox_again_finds_everything_and_creates_nothing(cw):
    first = runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    cw.calls.clear()
    again = runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    assert again == first and len(cw.accounts) == len(cw.bots) == len(cw.inboxes) == len(cw.agents) == 1
    created = [c for c in cw.calls if c[0] == "POST" and not c[1].endswith(("/users", "/account_users", "/token", "/set_agent_bot"))]
    assert created == [] and not any(m == "DELETE" for m, _p in cw.calls)


def test_a_new_webhook_secret_repoints_the_existing_bot(cw):
    runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    moved = BOT_URL.replace("s" * 43, "t" * 43)
    assert runner.create_chat_inbox(CONFIG, {**CHAT_TASK, "bot_webhook_url": moved})["ok"]
    assert len(cw.bots) == 1 and cw.bots[0]["outgoing_url"] == moved


@pytest.mark.parametrize("field, value", [
    ("bot_webhook_url", "https://evil.example/webhook?secret=" + "s" * 43), ("order_id", "x"),
    ("site_url", "http://tienda.es"), ("customer_email", "nobody"), ("company_name", "")])
def test_create_chat_inbox_refuses_a_task_it_does_not_recognise(cw, field, value):
    report = runner.create_chat_inbox(CONFIG, {**CHAT_TASK, field: value})
    assert not report["ok"] and cw.calls == [] and "s" * 43 not in report["error"]


def test_create_chat_inbox_without_its_config_does_nothing(cw):
    report = runner.create_chat_inbox({}, dict(CHAT_TASK))
    assert not report["ok"] and "CHATWOOT_URL" in report["error"] and cw.calls == []


def test_a_chatwoot_error_names_the_call_never_a_body_or_a_token(monkeypatch):
    def refuse(request, timeout):
        body = io.BytesIO(f'{{"error": "token {BOT_TOKEN} rejected"}}'.encode())
        raise urllib.error.HTTPError(request.full_url, 422, "Unprocessable", {}, body)
    monkeypatch.setattr(runner.urllib.request, "urlopen", refuse)
    report = runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    assert report == {"ok": False, "error": "Chatwoot GET /platform/api/v1/accounts answered 422"}


def test_a_failure_after_the_account_names_the_account_for_a_look(cw, monkeypatch):
    real = cw.account_api

    def no_inboxes(method, path, account, body):
        if path.endswith("/inboxes") and method == "POST":
            raise runner.ChatwootError("Chatwoot POST /api/v1/accounts/:id/inboxes answered 500")
        return real(method, path, account, body)
    monkeypatch.setattr(cw, "account_api", no_inboxes)
    report = runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    assert report == {"ok": False, "error": "Chatwoot POST /api/v1/accounts/:id/inboxes answered 500 (account 1)"}
    assert BOT_TOKEN not in str(report)


def test_hermes_and_chatwoot_calls_send_a_user_agent_cloudflare_accepts(monkeypatch):
    """Both hosts sit behind Cloudflare, which answers Python's default User-Agent with 403 (1010)."""
    seen = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def capture(request, timeout):
        seen.append(request.get_header("User-agent"))
        return Answer(b"[]")
    monkeypatch.setattr(runner.urllib.request, "urlopen", capture)
    runner.chatwoot("https://chat.example", "GET", "/platform/api/v1/accounts", "t")
    runner.hermes("/api/bl/ops/pending", {}, "s")
    assert seen == [runner.USER_AGENT] * 2 and not runner.USER_AGENT.startswith("Python")


@pytest.fixture
def redeploy(monkeypatch):
    """A free pool app on main at 1.39.0; Coolify deploys and the deployment finishes."""
    calls, listed = [], [{"uuid": "app1", "fqdn": POOL}, {"uuid": "hermes", "fqdn": "https://hermes.biglobster.top"}]
    states = {"steps": ["queued", "in_progress", "finished"]}

    def coolify(method, path, token, body=None):
        calls.append((method, path, body))
        if path == "/applications":
            return listed
        if path.startswith("/deploy?"):
            return {"deployments": [{"resource_uuid": "app1", "deployment_uuid": "dep1"}]}
        if path == "/deployments/dep1":
            return {"status": states["steps"].pop(0)}
        return {}
    pages = {runner.RELEASED_PACKAGE_JSON: {"version": "1.39.0"}, f"{POOL}/api/setup/status": {"configured": False}}
    monkeypatch.setattr(runner, "coolify", coolify)
    monkeypatch.setattr(runner, "site_json", lambda url: pages.get(url))
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    return calls, listed, states, pages


def test_redeploy_app_deploys_a_free_pool_app_and_waits_until_it_is_blank_again(redeploy):
    calls, _listed, _states, _pages = redeploy
    assert runner.redeploy_app("token", {"site_url": POOL, "version": "1.39.0"}) == {"ok": True, "coolify_uuid": "app1"}
    assert [(m, p) for m, p, _b in calls] == [("GET", "/applications"), ("POST", "/deploy?uuid=app1&force=false"),
                                             ("GET", "/deployments/dep1"), ("GET", "/deployments/dep1"),
                                             ("GET", "/deployments/dep1")]
    assert runner.TASKS["redeploy_app"] is runner.redeploy_app


@pytest.mark.parametrize("task,extra_domain,main_version,why", [
    ({"site_url": "https://hermes.biglobster.top", "version": "1.39.0"}, None, "1.39.0", "not a pool address"),
    ({"site_url": POOL, "version": "latest"}, None, "1.39.0", "no valid version"),
    ({"site_url": POOL, "version": "1.39.0"}, "https://cliente.biglobster.top", "1.39.0", "customer's site"),
    ({"site_url": POOL, "version": "1.39.0"}, None, "1.40.0", "main is no longer v1.39.0"),
    ({"site_url": POOL, "version": "1.39.0"}, None, None, "main is no longer v1.39.0"),
    ({"site_url": POOL, "version": "1.39.0"}, "set-up", "1.39.0", "does not answer as a blank site"),
    ({"site_url": POOL, "version": "1.39.0"}, "down", "1.39.0", "does not answer as a blank site")])
def test_redeploy_app_refuses_without_deploying_and_says_nothing_changed(redeploy, task, extra_domain, main_version, why):
    calls, listed, _states, pages = redeploy
    if extra_domain in ("set-up", "down"):  # a customer still on their pool address, or a site that is down
        pages[f"{POOL}/api/setup/status"] = {"configured": True} if extra_domain == "set-up" else None
    elif extra_domain:
        listed[0]["fqdn"] = f"{POOL},{extra_domain}"  # the reference, or a customer's site
    pages[runner.RELEASED_PACKAGE_JSON] = {"version": main_version} if main_version else None
    report = runner.redeploy_app("token", task)
    assert not report["ok"] and report["untouched"] is True and why in report["error"]
    assert all(m == "GET" for m, _p, _b in calls)


def test_a_failed_deployment_or_a_site_that_is_not_blank_after_it_is_reported_as_touched(redeploy, monkeypatch):
    _calls, _listed, states, pages = redeploy
    blank = f"{POOL}/api/setup/status"
    states["steps"] = ["in_progress", "failed"]
    report = runner.redeploy_app("token", {"site_url": POOL, "version": "1.39.0"})
    assert not report["ok"] and "untouched" not in report and "dep1: failed" in report["error"]
    states["steps"] = ["finished"]
    answers = iter([{"configured": False}] + [{"configured": True}] * 9)  # blank before, set up after
    monkeypatch.setattr(runner, "site_json", lambda url: next(answers) if url == blank else pages.get(url))
    report = runner.redeploy_app("token", {"site_url": POOL, "version": "1.39.0"})
    assert not report["ok"] and "untouched" not in report and "blank after the deploy" in report["error"]


def test_a_coolify_error_before_the_deploy_is_untouched_and_after_it_is_not(redeploy, monkeypatch):
    def down(method, path, token, body=None):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(runner, "coolify", down)
    report = runner.redeploy_app("token", {"site_url": POOL, "version": "1.39.0"})
    assert not report["ok"] and report["untouched"] is True

    def deploy_then_down(method, path, token, body=None):
        if path == "/applications":
            return [{"uuid": "app1", "fqdn": POOL}]
        if path.startswith("/deploy?"):
            return {"deployments": [{"deployment_uuid": "dep1"}]}
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(runner, "coolify", deploy_then_down)
    report = runner.redeploy_app("token", {"site_url": POOL, "version": "1.39.0"})
    assert not report["ok"] and "untouched" not in report and report["coolify_uuid"] == "app1"


RELAY = {"RELAY_SMTP_HOST": "smtp-relay.example.com", "RELAY_SMTP_PORT": "2525",
         "RELAY_SMTP_USER": "login@relay.example.com", "RELAY_SMTP_PASS": "p" * 40,
         "RELAY_SMTP_FROM": "web@pool.example.com"}


def test_relay_env_is_all_five_or_none_and_never_names_a_value():
    assert runner.relay_env({"COOLIFY_TOKEN": "x", **RELAY}) == RELAY
    assert runner.relay_env({"COOLIFY_TOKEN": "x"}) == {}
    partial = {k: v for k, v in RELAY.items() if k != "RELAY_SMTP_FROM"}
    with pytest.raises(RuntimeError) as exc:
        runner.relay_env(partial)
    assert "RELAY_SMTP_FROM" in str(exc.value) and RELAY["RELAY_SMTP_PASS"] not in str(exc.value)


def test_a_new_instance_gets_the_relay_with_the_other_secrets(fake, monkeypatch):
    monkeypatch.setattr(runner, "site_json", lambda url: {"configured": False})
    assert runner.create_instance("token", RELAY)["ok"]
    envs = {body["key"]: body["value"] for method, path, body in fake if path == "/applications/app123/envs"}
    assert {k: envs[k] for k in RELAY} == RELAY


def test_a_refused_relay_password_is_withheld(fake, monkeypatch):
    def refuse(method, path, token, body=None):
        if body and body.get("key") == "RELAY_SMTP_PASS":
            raise urllib.error.HTTPError(path, 422, f"bad {body['value']}", None, io.BytesIO(body["value"].encode()))
        return {"uuid": "app123"} if path == "/applications/private-github-app" else {}
    monkeypatch.setattr(runner, "coolify", refuse)
    report = runner.create_instance("token", RELAY)
    assert report["error"] == "Coolify refused RELAY_SMTP_PASS (detail withheld)"
    assert RELAY["RELAY_SMTP_PASS"] not in str(report)


@pytest.fixture
def sites(monkeypatch):
    calls = []
    listed = [{"uuid": "ref", "fqdn": "https://cliente.biglobster.top", "git_repository": "br41s/bl-site-package"},
              {"uuid": "hermes", "fqdn": "https://hermes.biglobster.top", "git_repository": "br41s/hermes-sandbox"}]

    def coolify(method, path, token, body=None):
        calls.append((method, path, body))
        if method == "POST" and path == "/applications/ref/envs" and body["key"] == "RELAY_SMTP_HOST":
            raise urllib.error.HTTPError(path, 409, "exists", None, io.BytesIO(b"exists"))
        return listed if path == "/applications" else {}
    monkeypatch.setattr(runner, "coolify", coolify)
    return calls


def test_add_relay_sets_the_five_updates_an_existing_one_and_restarts(sites):
    result = runner.add_relay("token", RELAY, "https://cliente.biglobster.top")
    assert result == "https://cliente.biglobster.top (ref): relay set, restarting"
    assert ("PATCH", "/applications/ref/envs") in [(m, p) for m, p, _ in sites]
    written = {b["key"] for m, p, b in sites if p == "/applications/ref/envs"}
    assert written == set(RELAY)
    assert sites[-1][:2] == ("POST", "/applications/ref/restart")


def test_add_relay_touches_only_a_bl_site_app(sites):
    assert "found 0" in runner.add_relay("token", RELAY, "https://hermes.biglobster.top")
    assert all(p == "/applications" for _m, p, _b in sites)


def test_add_relay_withholds_a_refusal(monkeypatch):
    def refuse(method, path, token, body=None):
        if path == "/applications":
            return [{"uuid": "ref", "fqdn": "https://cliente.biglobster.top", "git_repository": "br41s/bl-site-package"}]
        raise urllib.error.HTTPError(path, 422, f"bad {body['value']}", None, io.BytesIO(body["value"].encode()))
    monkeypatch.setattr(runner, "coolify", refuse)
    result = runner.add_relay("token", RELAY, "https://cliente.biglobster.top")
    assert "withheld" in result and RELAY["RELAY_SMTP_PASS"] not in result


# ── the phone receptionist: Dograh and the «Teléfono» inbox ─────────────────

VOICE_KEY = "sk-or-v1-customer-key-123"
VOICE_SECRET = "V" * 40


def _fake_run(monkeypatch, stdout="", stderr="", returncode=0):
    seen = {}

    def run(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)
    monkeypatch.setattr(runner.subprocess, "run", run)
    return seen


def test_dograh_sends_the_payload_on_stdin_only_and_keeps_the_last_result_line(monkeypatch):
    seen = _fake_run(monkeypatch, stdout='noise\nRESULT {"ok": false}\nmore\nRESULT {"ok": true, "workflow_id": 5}\n')
    payload = {"action": "create_flow", "openrouter_key": VOICE_KEY, "voice_webhook_secret": VOICE_SECRET}
    assert runner.dograh({}, payload) == {"ok": True, "workflow_id": 5}
    assert seen["argv"] == ["docker", "exec", "-i", "voz-api-1", "sh", "-c", "cd /app && python -"]
    assert VOICE_KEY not in " ".join(seen["argv"]) and VOICE_SECRET not in " ".join(seen["argv"])
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    assert f'b64decode("{encoded}")' in seen["kwargs"]["input"] and runner.PAYLOAD_MARKER not in seen["kwargs"]["input"]
    assert VOICE_KEY not in seen["kwargs"]["input"]  # base64, not plain text
    assert runner.dograh({"DOGRAH_CONTAINER": "other-api"}, payload) and seen["argv"][3] == "other-api"


def test_dograh_without_a_result_line_reports_failure_and_forwards_none_of_the_output(monkeypatch):
    _fake_run(monkeypatch, stdout=f"Traceback ... {VOICE_KEY}\n", stderr=f"boom {VOICE_SECRET}", returncode=1)
    report = runner.dograh({}, {"action": "check_test"})
    assert report["ok"] is False and "exit 1" in report["error"]
    assert VOICE_KEY not in repr(report) and VOICE_SECRET not in repr(report)
    _fake_run(monkeypatch, stdout="RESULT not json\n")
    assert runner.dograh({}, {})["ok"] is False
    _fake_run(monkeypatch, stdout='RESULT {"workflow_id": 5}\n')  # no boolean ok
    assert runner.dograh({}, {})["ok"] is False


def test_dograh_reports_a_docker_failure_by_class_only(monkeypatch):
    def run(argv, **kwargs):
        raise runner.subprocess.TimeoutExpired(argv, 180, output=VOICE_KEY)
    monkeypatch.setattr(runner.subprocess, "run", run)
    report = runner.dograh({}, {"openrouter_key": VOICE_KEY})
    assert report["ok"] is False and "TimeoutExpired" in report["error"] and VOICE_KEY not in repr(report)


def _voice_task(**overrides):
    return {"order_id": "ord_v1", "company_name": "Tienda Ejemplo", "lang": "en", "openrouter_key": VOICE_KEY,
            "voice_webhook_secret": VOICE_SECRET, **overrides}


def test_create_voice_flow_passes_a_checked_payload_to_dograh(monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: sent.append(payload) or {"ok": True, "workflow_id": 9})
    assert runner.create_voice_flow({"DOGRAH_TEMPLATE_WORKFLOW_ID": "6"}, _voice_task()) == {"ok": True, "workflow_id": 9}
    assert sent == [{"action": "create_flow", "template_id": 6, "order_id": "ord_v1", "company_name": "Tienda Ejemplo",
                     "lang": "en", "openrouter_key": VOICE_KEY, "voice_webhook_secret": VOICE_SECRET}]


def test_create_voice_flow_refuses_bad_input_without_calling_dograh_or_echoing_secrets(monkeypatch):
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    config = {"DOGRAH_TEMPLATE_WORKFLOW_ID": "6"}
    assert "DOGRAH_TEMPLATE_WORKFLOW_ID" in runner.create_voice_flow({}, _voice_task())["error"]
    assert runner.create_voice_flow({"DOGRAH_TEMPLATE_WORKFLOW_ID": "abc"}, _voice_task())["ok"] is False
    bad_key = "sk-ant-api03-supersecretvalue"
    report = runner.create_voice_flow(config, _voice_task(openrouter_key=bad_key))
    assert report["ok"] is False and "sk-or-" in report["error"] and bad_key not in repr(report)
    short = "short-secret"
    report = runner.create_voice_flow(config, _voice_task(voice_webhook_secret=short))
    assert report["ok"] is False and short not in repr(report) and VOICE_KEY not in repr(report)
    assert runner.create_voice_flow(config, _voice_task(order_id="a b"))["ok"] is False
    assert runner.create_voice_flow(config, _voice_task(company_name=" "))["ok"] is False


SIP_USER = "ali3fk29dm4x"
SIP_PASSWORD = "Pw" + "x9" * 15  # 32 alnum


def _alta_json(**overrides):
    return json.dumps({"usuario": SIP_USER, "password": SIP_PASSWORD, "dograh_direccion": SIP_USER,
                       "twiml": "<Response/>", "sip_uri": f"sip:{SIP_USER}@62.83.91.62", **overrides})


def _sip_script(monkeypatch, *replies):
    """subprocess.run answers each sip_clientes.py call from ``replies`` (returncode, stdout, stderr)."""
    argvs = []
    queue = list(replies)

    def run(argv, **kwargs):
        argvs.append(argv)
        code, out, err = queue.pop(0)
        return SimpleNamespace(stdout=out, stderr=err, returncode=code)
    monkeypatch.setattr(runner.subprocess, "run", run)
    return argvs


def _voice_number_task(**overrides):
    return {"workflow_id": "5", "number": "+34986123456", "profile": "tienda-ejemplo", "label": "Tienda", **overrides}


@pytest.mark.parametrize("number", ["34986123456", "+0123456789", "+34 986 123 456", "+1234567", "", "+34986123456789012"])
def test_set_voice_number_refuses_what_is_not_e164_and_says_nothing_changed(monkeypatch, number):
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    monkeypatch.setattr(runner, "sip_line", lambda *a: pytest.fail("sip_clientes must not be called"))
    report = runner.set_voice_number({}, _voice_number_task(number=number))
    assert report["ok"] is False and report["untouched"] is True


@pytest.mark.parametrize("profile", ["", "Tienda", "a", "-tienda", "tienda ejemplo", "t;rm", "a" * 50, None])
def test_set_voice_number_without_a_valid_profile_touches_nothing(monkeypatch, profile):
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    monkeypatch.setattr(runner, "sip_line", lambda *a: pytest.fail("sip_clientes must not be called"))
    report = runner.set_voice_number({}, _voice_number_task(profile=profile))
    assert report["ok"] is False and report["untouched"] is True
    task = _voice_number_task()
    del task["profile"]
    assert runner.set_voice_number({}, task)["untouched"] is True


def test_set_voice_number_gives_dograh_the_sip_user_and_reports_it_with_its_password(monkeypatch):
    argvs = _sip_script(monkeypatch, (0, f"noise\n{_alta_json()}\n", ""))
    sent = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: sent.append(payload) or {"ok": True, "phone_number_id": 3})
    report = runner.set_voice_number({}, _voice_number_task())
    assert report == {"ok": True, "phone_number_id": 3, "sip_user": SIP_USER, "sip_password": SIP_PASSWORD}
    assert argvs == [[runner.sys.executable, runner.SIP_CLIENTES, "alta", "tienda-ejemplo", "--proveedor", "twilio"]]
    assert sent == [{"action": "set_number", "workflow_id": 5, "address": SIP_USER, "telephony_config_id": 2,
                     "label": "Tienda +34986123456"}]
    assert SIP_PASSWORD not in repr(sent) and "number" not in sent[0]  # digits never route; the password never reaches Dograh


def test_set_voice_number_passes_the_telephony_config_and_the_script_path_from_the_config(monkeypatch):
    argvs = _sip_script(monkeypatch, (0, _alta_json(), ""), (0, _alta_json(), ""))
    sent = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: sent.append(payload) or {"ok": True, "phone_number_id": 3})
    assert runner.set_voice_number({"DOGRAH_TELEPHONY_CONFIG_ID": "4", "VOZ_SIP_CLIENTES": "/x/sip.py"},
                                   _voice_number_task())["ok"]
    assert sent[0]["telephony_config_id"] == 4 and argvs[0][1] == "/x/sip.py"
    assert runner.set_voice_number({}, _voice_number_task(label=""))["ok"] and sent[1]["label"] == "+34986123456"
    bad = runner.set_voice_number({"DOGRAH_TELEPHONY_CONFIG_ID": "x"}, _voice_number_task())
    assert bad["ok"] is False and bad["untouched"] is True


def test_set_voice_number_does_not_report_a_sip_user_when_dograh_refuses(monkeypatch):
    _sip_script(monkeypatch, (0, _alta_json(), ""))
    monkeypatch.setattr(runner, "dograh", lambda *a: {"ok": False, "error": "number_taken: x", "untouched": True})
    report = runner.set_voice_number({}, _voice_number_task())
    assert report["ok"] is False and "sip_password" not in report and SIP_PASSWORD not in repr(report)


def test_a_line_that_already_exists_gets_a_new_password_with_clave_nueva(monkeypatch):
    argvs = _sip_script(monkeypatch, (3, '{"error": "ya_existe", "detalle": "x"}', ""), (0, _alta_json(), ""))
    sent = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: sent.append(payload) or {"ok": True, "phone_number_id": 3})
    report = runner.set_voice_number({}, _voice_number_task())
    assert report["ok"] and report["sip_password"] == SIP_PASSWORD
    assert [a[2] for a in argvs] == ["alta", "clave-nueva"] and argvs[1][3] == "tienda-ejemplo"
    assert len(sent) == 1


@pytest.mark.parametrize("code", [2, 4, 1])
def test_a_failing_sip_clientes_stops_before_dograh_and_leaks_nothing(monkeypatch, code):
    out = json.dumps({"error": "twilio_caido", "detalle": f"secret detail {SIP_PASSWORD}", "password": SIP_PASSWORD})
    argvs = _sip_script(monkeypatch, (code, out, f"trace {SIP_PASSWORD}"))
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    report = runner.set_voice_number({}, _voice_number_task())
    assert report["ok"] is False and f"exit {code}" in report["error"] and "twilio_caido" in report["error"]
    assert "secret detail" not in repr(report) and SIP_PASSWORD not in repr(report) and len(argvs) == 1


def test_clave_nueva_failing_after_exit_3_is_an_error_with_its_exit_code(monkeypatch):
    _sip_script(monkeypatch, (3, "{}", ""), (4, json.dumps({"error": "sin_linea", "detalle": "zzz"}), ""))
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    report = runner.set_voice_number({}, _voice_number_task())
    assert report["ok"] is False and "clave-nueva" in report["error"] and "exit 4" in report["error"]
    assert "zzz" not in repr(report)


def test_sip_clientes_that_cannot_run_is_reported_by_class_only(monkeypatch):
    def run(argv, **kwargs):
        raise FileNotFoundError(f"/opt/voz/sip_clientes.py {SIP_PASSWORD}")
    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    report = runner.set_voice_number({}, _voice_number_task())
    assert report["ok"] is False and "FileNotFoundError" in report["error"] and SIP_PASSWORD not in repr(report)


@pytest.mark.parametrize("stdout", [
    _alta_json(password=""), _alta_json(password="short"), _alta_json(password="has space " * 3),
    _alta_json(dograh_direccion="ali999999999999"), _alta_json(dograh_direccion=None),
    _alta_json(usuario="bob3fk29dm4x", dograh_direccion="bob3fk29dm4x"), "not json", "", "[1, 2]"])
def test_a_reply_without_a_valid_user_and_password_is_an_error_and_never_reaches_dograh(monkeypatch, stdout):
    _sip_script(monkeypatch, (0, stdout, ""))
    monkeypatch.setattr(runner, "dograh", lambda *a: pytest.fail("Dograh must not be called"))
    report = runner.set_voice_number({}, _voice_number_task())
    assert report["ok"] is False and "answered without" in report["error"]


def test_the_sip_password_is_reported_to_hermes_but_never_logged(monkeypatch, capsys, tmp_path):
    _sip_script(monkeypatch, (0, _alta_json(), ""))
    monkeypatch.setattr(runner, "dograh", lambda *a: {"ok": True, "phone_number_id": 3})
    posted = []
    monkeypatch.setattr(runner, "LOCK", str(tmp_path / "lock"))
    monkeypatch.setattr(runner, "load_config", lambda: {"BL_OPS_RUNNER_SECRET": "s" * 32, "COOLIFY_TOKEN": "c"})
    monkeypatch.setattr(runner, "hermes", lambda path, body, secret: posted.append((path, body)) or (
        {"tasks": [{"id": "t1", "type": "set_voice_number", **_voice_number_task()}]} if path.endswith("pending") else {}))
    monkeypatch.setattr(runner.sys, "argv", ["sites-runner.py"])
    assert runner.main() == 0
    result = next(body for path, body in posted if path.endswith("result"))
    assert result["sip_password"] == SIP_PASSWORD and result["sip_user"] == SIP_USER
    seen = capsys.readouterr()
    assert SIP_PASSWORD not in seen.out + seen.err and "task t1: ok" in seen.out


def _http_error(code):
    return urllib.error.HTTPError("u", code, "x", None, io.BytesIO(b""))


@pytest.fixture
def reports(monkeypatch):
    """Hermes answers what is in ``answers``, one per report; sleeping moves the clock."""
    clock, answers, sent = [0.0], [], []

    def hermes(path, body, secret):
        sent.append((path, body))
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(runner, "hermes", hermes)
    monkeypatch.setattr(runner.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return answers, sent, clock


def test_a_report_is_repeated_while_hermes_restarts(reports):
    """2026-12-31: one 503 during a gateway restart took a good pool site out of the pool."""
    answers, sent, _clock = reports
    answers[:] = [_http_error(503), _http_error(404), urllib.error.URLError("refused"), {"status": "recorded"}]
    runner.report_result({"id": "t1", "ok": True}, "s")
    assert sent == [("/api/bl/ops/result", {"id": "t1", "ok": True})] * 4


@pytest.mark.parametrize("code", [401, 409])
def test_a_refused_report_is_not_repeated(reports, code):
    answers, sent, _clock = reports
    answers[:] = [_http_error(code)]
    with pytest.raises(urllib.error.HTTPError):
        runner.report_result({"id": "t1", "ok": True}, "s")
    assert len(sent) == 1


def test_a_report_gives_up_inside_its_limit(reports):
    answers, sent, clock = reports
    answers[:] = [_http_error(503)]
    with pytest.raises(urllib.error.HTTPError):
        runner.report_result({"id": "t1", "ok": True}, "s")
    assert len(sent) > 5 and clock[0] <= runner.REPORT_TIMEOUT


def test_check_voice_test_checks_its_ids_and_asks_dograh(monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: sent.append(payload) or {"ok": True, "calls": 0})
    assert runner.check_voice_test({}, {"workflow_id": "5", "since": 1_764_000_000}) == {"ok": True, "calls": 0}
    assert sent == [{"action": "check_test", "workflow_id": 5, "since": 1_764_000_000}]
    assert runner.check_voice_test({}, {"workflow_id": "5", "since": "soon"})["ok"] is False
    assert runner.check_voice_test({}, {"workflow_id": "0", "since": 1_764_000_000})["ok"] is False


def test_every_config_task_is_dispatched_by_name():
    assert set(runner.CONFIG_TASKS) == {"create_chat_inbox", "create_phone_inbox", "create_voice_flow",
                                        "set_voice_number", "check_voice_test", "delete_chat_account", "switch_voice",
                                        "delete_voice", "connect_whatsapp"}
    assert all(callable(fn) for fn in runner.CONFIG_TASKS.values())


class PhoneChatwoot:
    """A Chatwoot that remembers what it was asked to create."""

    def __init__(self):
        self.accounts, self.inboxes, self.agents, self.calls = [], [], [], []

    def __call__(self, base, method, path, token, body=None):
        self.calls.append((method, path, body))
        if path == "/platform/api/v1/accounts":
            if method == "POST":
                self.accounts.append({"id": 7, "custom_attributes": body["custom_attributes"]})
                return {"id": 7}
            return {"payload": self.accounts}
        if path == "/platform/api/v1/users":
            return {"id": 3}
        if path.endswith("/account_users"):
            return {}
        if path == "/platform/api/v1/users/3/token":
            return {"access_token": "service-user-token-xyz"}
        if path == "/api/v1/accounts/7/inboxes":
            if method == "POST":
                self.inboxes.append({"id": 12, "name": body["name"], "channel_type": "Channel::Api"})
                return self.inboxes[-1]
            return {"payload": self.inboxes}
        if path == "/api/v1/accounts/7/agents":
            if method == "POST":
                self.agents.append({"email": body["agent"]["email"]})
                return {}
            return self.agents
        raise AssertionError(f"unexpected Chatwoot call {method} {path}")


def _phone_task(**overrides):
    return {"order_id": "ord_p1", "company_name": "Tienda Ejemplo", "customer_email": "Ana@Tienda.example",
            "site_url": "https://tienda.example", **overrides}


def test_a_phone_inbox_is_an_api_inbox_called_telefono_with_the_customer_invited_and_a_repeat_finds_it(monkeypatch):
    fake = PhoneChatwoot()
    monkeypatch.setattr(runner, "chatwoot", fake)
    config = {"CHATWOOT_URL": "https://chat.example", "CHATWOOT_PLATFORM_TOKEN": "p" * 12, "CHATWOOT_READER_USER_ID": "2"}
    assert runner.create_phone_inbox(config, _phone_task()) == {"ok": True, "account_id": 7, "inbox_id": 12}
    created = [(m, p) for m, p, _ in fake.calls if m == "POST" and p.endswith(("/inboxes", "/agents", "/accounts"))]
    assert created == [("POST", "/platform/api/v1/accounts"), ("POST", "/api/v1/accounts/7/inboxes"),
                       ("POST", "/api/v1/accounts/7/agents")]
    inbox_body = next(b for m, p, b in fake.calls if m == "POST" and p.endswith("/inboxes"))
    assert inbox_body == {"name": "Teléfono", "channel": {"type": "api"}}
    assert fake.agents == [{"email": "ana@tienda.example"}] and not any("agent_bots" in p for _m, p, _b in fake.calls)

    fake.calls.clear()
    assert runner.create_phone_inbox(config, _phone_task()) == {"ok": True, "account_id": 7, "inbox_id": 12}
    assert not [c for c in fake.calls if c[0] == "POST" and c[1].endswith(("/inboxes", "/agents", "/accounts"))]
    assert len(fake.accounts) == len(fake.inboxes) == len(fake.agents) == 1


def test_a_phone_inbox_without_config_or_a_valid_task_calls_nothing(monkeypatch):
    fake = PhoneChatwoot()
    monkeypatch.setattr(runner, "chatwoot", fake)
    config = {"CHATWOOT_URL": "https://chat.example", "CHATWOOT_PLATFORM_TOKEN": "p" * 12, "CHATWOOT_READER_USER_ID": "2"}
    assert runner.create_phone_inbox({}, _phone_task())["ok"] is False
    assert runner.create_phone_inbox(config, _phone_task(customer_email="nope"))["ok"] is False
    assert runner.create_phone_inbox(config, _phone_task(site_url="http://x.example"))["ok"] is False
    assert fake.calls == []


# ── a customer who cancelled ───────────────────────────────────────────────

BL_SITE = "br41s/bl-site-package"


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    path = tmp_path / "ledger" / "deletions.jsonl"
    monkeypatch.setattr(runner, "DELETIONS", path)
    monkeypatch.setattr(runner, "HAND_BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(runner.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    return path


@pytest.fixture
def hosted(monkeypatch, ledger):
    """Coolify with the customer's app, another customer's and Hermes; DELETE removes from the list."""
    calls = []
    listed = [{"uuid": "app1", "fqdn": f"{POOL},https://tienda.es", "git_repository": BL_SITE},
              {"uuid": "app2", "fqdn": "https://s-zzzzzz.sites.biglobster.top", "git_repository": BL_SITE},
              {"uuid": "hermes", "fqdn": "https://hermes.biglobster.top", "git_repository": "br41s/hermes-sandbox"}]

    def coolify(method, path, token, body=None):
        calls.append((method, path))
        if method == "DELETE":
            uuid = path.split("/")[2].split("?")[0]
            listed[:] = [a for a in listed if a["uuid"] != uuid]
            return {}
        return list(listed)
    monkeypatch.setattr(runner, "coolify", coolify)
    return calls, listed


def _site_task(**overrides):
    return {"site_url": POOL, "coolify_uuid": "app1", **overrides}


def test_delete_site_removes_that_app_with_its_volume_and_a_repeat_is_ok(hosted, ledger):
    calls, listed = hosted
    assert runner.delete_site("token", _site_task()) == {"ok": True, "coolify_uuid": "app1"}
    deleted = [p for m, p in calls if m == "DELETE"]
    assert len(deleted) == 1 and deleted[0].startswith("/applications/app1?") and "delete_volumes=true" in deleted[0]
    assert [a["uuid"] for a in listed] == ["app2", "hermes"]
    assert json.loads(ledger.read_text())["target"] == "app1"
    assert runner.delete_site("token", _site_task())["already_gone"] is True
    assert len([1 for m, _p in calls if m == "DELETE"]) == 1


def test_delete_site_takes_the_hand_made_copies_and_the_images_of_that_app_only(hosted, tmp_path, monkeypatch):
    """The rehearsal of 2026-12-23 left both on the host."""
    app = POOL.removeprefix("https://").split(".")[0]
    for name in (app, "s-zzzzzz"):
        (tmp_path / "backups" / name).mkdir(parents=True)
        (tmp_path / "backups" / name / "app.db").write_text("x", encoding="utf-8")
    removed, broken = [], [True]

    def docker(argv, **_kwargs):
        if argv[:3] == ["docker", "image", "ls"]:
            return subprocess.CompletedProcess(argv, 0, "app1:aaa\napp1:bbb\napp1:<none>\napp12:ccc\n", "")
        if broken:
            raise subprocess.CalledProcessError(1, argv)
        removed.extend(argv[3:])
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(runner.subprocess, "run", docker)
    assert runner.delete_site("token", _site_task())["ok"] is False  # what stays is retried
    broken.clear()
    assert runner.delete_site("token", _site_task())["already_gone"] is True
    assert removed == ["app1:aaa", "app1:bbb"]
    assert [p.name for p in (tmp_path / "backups").iterdir()] == ["s-zzzzzz"]


@pytest.mark.parametrize("change, task", [
    ({}, _site_task(coolify_uuid="app2")),  # the address and the app do not match
    ({}, _site_task(site_url="https://hermes.biglobster.top", coolify_uuid="hermes")),
    ({}, _site_task(coolify_uuid="")),
    ({"git_repository": "br41s/hermes-sandbox"}, _site_task()),
    ({"git_repository": None}, _site_task()),
    ({"fqdn": f"{POOL},https://cliente.biglobster.top"}, _site_task()),
    ({"uuid": "app9"}, _site_task()),  # the address moved to another app
    ({"fqdn": "https://s-he6wun.sites.biglobster.top"},
     _site_task(site_url="https://s-he6wun.sites.biglobster.top"))])
def test_delete_site_refuses_anything_but_the_customers_own_app(hosted, change, task, monkeypatch):
    calls, listed = hosted
    listed[0].update(change)
    monkeypatch.setattr(runner, "_delete_site_leftovers", lambda *a: pytest.fail("must not clean"))
    assert runner.delete_site("token", task)["ok"] is False
    assert not [1 for m, _p in calls if m == "DELETE"]


def test_delete_site_reports_a_deletion_coolify_does_not_carry_out(hosted, monkeypatch):
    _calls, listed = hosted
    kept = list(listed)
    monkeypatch.setattr(runner, "coolify", lambda method, path, token, body=None: {} if method == "DELETE" else kept)
    clock = iter(range(1_800_000_000, 1_900_000_000, 60))
    monkeypatch.setattr(runner.time, "time", lambda: next(clock))
    report = runner.delete_site("token", _site_task())
    assert not report["ok"] and "still lists" in report["error"]


def test_no_more_than_a_few_deletions_of_a_kind_a_day_and_a_retry_is_not_counted(ledger):
    for n in range(runner.DELETIONS_PER_DAY):
        assert runner._too_many("delete_site", f"app{n}") == ""
    assert runner._too_many("delete_site", "app0") == ""
    assert "refusing" in runner._too_many("delete_site", "one-more")
    assert runner._too_many("delete_voice", "5") == ""
    old = [json.dumps({**json.loads(line), "at": 1}) for line in ledger.read_text().splitlines()]
    ledger.write_text("\n".join(old) + "\n")
    assert runner._too_many("delete_site", "one-more") == ""


def test_an_unreadable_ledger_deletes_nothing(hosted, ledger):
    calls, _listed = hosted
    ledger.parent.mkdir()
    ledger.write_text("not json\n")
    assert "refusing" in runner.delete_site("token", _site_task())["error"]
    assert not [1 for m, _p in calls if m == "DELETE"]


class LeavingChatwoot(FakeChatwoot):
    def __init__(self):
        super().__init__()
        self.accounts = [{"id": 4, "custom_attributes": {"bl_order_id": "ord_1"}}, {"id": 5, "custom_attributes": {}}]
        self.agents = [{"id": 1, "email": runner.CHAT_SERVICE_EMAIL}, {"id": 2, "email": "ana@tienda.example"}]
        self.deleted = []

    def __call__(self, base, method, path, token, body=None):
        if method == "DELETE":
            assert token == ("platform-token-123" if path.startswith("/platform/") else "admin-token")
            self.deleted.append(path)
            return {}
        return super().__call__(base, method, path, token, body)


def test_delete_chat_account_takes_the_customers_users_off_first(monkeypatch, ledger):
    fake, forgotten = LeavingChatwoot(), []
    monkeypatch.setattr(runner, "chatwoot", fake)
    monkeypatch.setattr(runner, "_forget_account", lambda config, account: forgotten.append(account) or "")
    assert runner.delete_chat_account(CONFIG, {"account_id": "4", "order_id": "ord_1"}) == {"ok": True}
    assert fake.deleted == ["/api/v1/accounts/4/agents/2", "/platform/api/v1/accounts/4"] and forgotten == [4]
    fake.accounts.pop(0)
    assert runner.delete_chat_account(CONFIG, {"account_id": "4", "order_id": "ord_1"})["already_gone"] is True
    assert forgotten == [4, 4]
    assert ("GET", "/platform/api/v1/accounts") not in fake.calls, "one deleted account breaks that list"


def test_a_permission_left_behind_is_a_failed_deletion_and_a_retry_finishes_it(monkeypatch, ledger):
    fake, answers = LeavingChatwoot(), ["not removed", "not removed", ""]
    monkeypatch.setattr(runner, "chatwoot", fake)
    monkeypatch.setattr(runner, "_forget_account", lambda config, account: answers.pop(0))
    task = {"account_id": "4", "order_id": "ord_1"}
    assert runner.delete_chat_account(CONFIG, task) == {"ok": False, "error": "not removed (account 4)"}
    fake.accounts.pop(0)
    assert not runner.delete_chat_account(CONFIG, task)["ok"]
    assert runner.delete_chat_account(CONFIG, task) == {"ok": True, "already_gone": True}


@pytest.mark.parametrize("containers, code, ok", [("abc\n", 0, True), ("abc\n", 1, False), ("", 0, False), ("a\nb\n", 0, False)])
def test_forgetting_an_account_touches_only_its_permission_in_the_one_rails_container(monkeypatch, containers, code, ok):
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return SimpleNamespace(returncode=0 if argv[1] == "ps" else code, stdout=containers, stderr="")

    monkeypatch.setattr(runner.subprocess, "run", run)
    assert (runner._forget_account({}, 6) == "") is ok
    if containers == "abc\n":
        assert ran[1] == ["docker", "exec", "abc", "bundle", "exec", "rails", "runner",
                          'PlatformAppPermissible.where(permissible_type: "Account", permissible_id: 6).delete_all']
    else:
        assert len(ran) == 1


@pytest.mark.parametrize("task", [{"account_id": "4", "order_id": "ord_2"}, {"account_id": "5", "order_id": "ord_1"},
                                  {"account_id": "x", "order_id": "ord_1"}, {"account_id": "4", "order_id": ""}])
def test_delete_chat_account_refuses_an_account_of_another_order(monkeypatch, ledger, task):
    fake = LeavingChatwoot()
    monkeypatch.setattr(runner, "chatwoot", fake)
    assert runner.delete_chat_account(CONFIG, task)["ok"] is False and fake.deleted == []


def test_switch_voice_asks_dograh_and_wants_a_real_boolean(monkeypatch):
    sent = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: sent.append(payload) or {"ok": True, "numbers": 1})
    task = {"workflow_id": "5", "order_id": "ord_1", "active": False}
    assert runner.switch_voice({}, task)["ok"]
    assert sent == [{"action": "switch_flow", "workflow_id": 5, "order_id": "ord_1", "active": False}]
    assert not runner.switch_voice({}, {**task, "active": "false"})["ok"] and len(sent) == 1


@pytest.mark.parametrize("code, ok", [(0, True), (3, True), (4, False)])
def test_delete_voice_empties_the_flow_then_drops_the_sip_user(monkeypatch, tmp_path, ledger, code, ok):
    lines = tmp_path / "clientes-sip"
    lines.mkdir()
    (lines / "bl-tienda.conf.baja-20261223").write_text("x")
    (lines / "bl-tienda-dos.conf").write_text("x")
    ran = []
    monkeypatch.setattr(runner, "dograh", lambda config, payload: ran.append(payload["action"]) or {"ok": True, "calls": 2})
    monkeypatch.setattr(runner.subprocess, "run",
                        lambda argv, **kw: ran.append(argv[2:]) or SimpleNamespace(returncode=code, stdout="", stderr=""))
    report = runner.delete_voice({"VOZ_SIP_CLIENTES": str(tmp_path / "sip_clientes.py")},
                                 {"workflow_id": "5", "order_id": "ord_1", "profile": "bl-tienda"})
    assert report["ok"] is ok and ran == ["delete_flow", ["baja", "bl-tienda"]]
    assert sorted(p.name for p in lines.iterdir()) == (["bl-tienda-dos.conf"] if ok else
                                                      ["bl-tienda-dos.conf", "bl-tienda.conf.baja-20261223"])


def test_delete_voice_keeps_the_sip_user_when_dograh_refuses(monkeypatch, ledger):
    monkeypatch.setattr(runner, "dograh", lambda config, payload: {"ok": False, "error": "a call is still open"})
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **k: pytest.fail("must not run"))
    assert not runner.delete_voice({}, {"workflow_id": "5", "order_id": "ord_1", "profile": "bl-tienda"})["ok"]


# ── the customer's WhatsApp number ──

WA_TOKEN = "EAAG" + "z9" * 60
WA_PASSWORD = "m3ta/" + "p" * 40
WA_NUMBER = "+34986123456"
WA_CONFIG = {**CONFIG, "VOZ_TLS_HOST": "voz.biglobster.top"}
WA_TASK = {"order_id": "cs_test_1", "account_id": "1", "company_name": "Tienda", "profile": "tienda-ejemplo",
           "phone_number_id": "106540352242922", "waba_id": "102290129340398", "whatsapp_token": WA_TOKEN,
           "workflow_id": "5"}


class WhatsappChatwoot(FakeChatwoot):
    """``FakeChatwoot`` that also takes a WhatsApp inbox; ``refuse`` is a (method, path end) that answers 422."""

    refuse = ()

    def account_api(self, method, path, account, body):
        tail = path.split("/", 5)[5]
        if self.refuse and method == self.refuse[0] and tail.endswith(self.refuse[1]):
            raise runner.ChatwootError(f"Chatwoot {method} {re.sub(r'/[0-9]+', '/:id', path)} answered 422")
        if tail == "inboxes" and method == "POST" and body["channel"]["type"] == "whatsapp":
            channel = body["channel"]
            assert channel["provider"] == "whatsapp_cloud"
            self.inboxes.append({"id": 40, "account": account, "channel_type": "Channel::Whatsapp", "bot": None,
                                 "phone_number": channel["phone_number"],
                                 "provider_config": {**channel["provider_config"], "webhook_verify_token": "v" * 32,
                                                     "verification_pin": "123456"}})
            return self.inboxes[-1]
        if tail.startswith("inboxes/") and method == "PATCH":
            inbox = next(i for i in self.inboxes if i["id"] == int(tail.split("/")[1]))
            inbox["provider_config"] = body["channel"]["provider_config"]
            return inbox
        if tail.endswith("/register_webhook"):
            return {"message": "ok"}
        return super().account_api(method, path, account, body)


@pytest.fixture
def wa(monkeypatch):
    """Chatwoot with the order's account, Meta, sip_clientes.py and Dograh, all in memory."""
    cw = WhatsappChatwoot()
    monkeypatch.setattr(runner, "chatwoot", cw)
    runner.create_phone_inbox(CONFIG, {**CHAT_TASK})
    state = SimpleNamespace(cw=cw, graph=[], fail={}, sip=[], dograh=[], line=0, flow={"ok": True, "phone_number_id": 9})

    def graph(step, method, path, token, body=None):
        assert token == WA_TOKEN and WA_TOKEN not in path
        state.graph.append((method, path, body))
        if (method, path) in state.fail:
            raise runner.GraphError(step, *state.fail[method, path])
        if path == "app?fields=id":
            return {"id": "2065020744170000"}
        if path.startswith("106540352242922?"):
            return {"display_phone_number": "+34 986 12 34 56"}
        if "/phone_numbers?" in path:
            return {"data": [{"id": "106540352242922"}]}
        if path.endswith("include_sip_credentials=true"):
            return {"calling": {"sip": {"servers": [{"hostname": "other.example", "sip_user_password": "x" * 20},
                                                    {"hostname": "voz.biglobster.top", "sip_user_password": WA_PASSWORD}]}}}
        return {"success": True}

    def run(argv, **kwargs):
        state.sip.append((argv, kwargs.get("input")))
        return SimpleNamespace(returncode=state.line, stdout='{"usuario": "alih2m4kq7tz", "dograh_direccion": "alih2m4kq7tz"}')

    def dograh(config, payload):
        state.dograh.append(payload)
        return dict(state.flow)
    monkeypatch.setattr(runner, "graph", graph)
    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner, "dograh", dograh)
    return state


def test_connecting_whatsapp_repairs_an_account_the_bot_could_not_read(wa):
    wa.cw.readers.clear()
    assert runner.connect_whatsapp(CONFIG, dict(WA_TASK))["ok"] and wa.cw.readers == {1}


def test_connect_whatsapp_makes_the_inbox_and_points_the_calls_at_the_receptionist(wa, capsys):
    report = runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))
    assert report == {"ok": True, "inbox_id": 40, "number": WA_NUMBER, "calls": "live", "base_url": CW,
                      "app_id": "2065020744170000", "verify_token": "v" * 32}
    inbox = wa.cw.inboxes[-1]
    assert inbox["phone_number"] == WA_NUMBER and inbox["provider_config"]["api_key"] == WA_TOKEN
    assert inbox["bot"] is None  # no Chat Assistant in this account: a person answers
    [settings] = [body for method, path, body in wa.graph if method == "POST"]
    assert settings["calling"]["status"] == "ENABLED"
    assert settings["calling"]["sip"] == {"status": "ENABLED",
                                          "servers": [{"hostname": "voz.biglobster.top", "port": 5061}]}
    [(argv, stdin)] = wa.sip
    assert argv[2:] == ["alta-whatsapp", "tienda-ejemplo", "--numero", WA_NUMBER] and stdin == WA_PASSWORD
    assert wa.dograh[0]["address"] == "alih2m4kq7tz" and wa.dograh[0]["workflow_id"] == 5
    out = capsys.readouterr().out + json.dumps(report)
    assert WA_TOKEN not in out and WA_PASSWORD not in out


def test_a_token_whose_app_meta_does_not_say_still_connects(wa):
    wa.fail["GET", "app?fields=id"] = (400, 100)
    report = runner.connect_whatsapp(WA_CONFIG, {**WA_TASK, "workflow_id": ""})
    assert report["ok"] and report["app_id"] == ""


def test_the_chat_assistants_bot_answers_the_whatsapp_inbox(wa):
    runner.create_chat_inbox(CONFIG, dict(CHAT_TASK))
    assert runner.connect_whatsapp(WA_CONFIG, {**WA_TASK, "workflow_id": ""})["calls"] == "skipped"
    assert wa.cw.inboxes[-1]["bot"] == wa.cw.bots[0]["id"]
    assert wa.sip == [] and not [c for c in wa.graph if c[0] == "POST"]  # no receptionist: calls untouched


def test_connecting_again_keeps_the_inbox_its_pin_and_its_verify_token(wa):
    first = runner.connect_whatsapp(WA_CONFIG, {**WA_TASK, "workflow_id": ""})
    wa.cw.inboxes[-1]["provider_config"]["api_key"] = "old"
    again = runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))
    assert again == {**first, "calls": "live"}
    inboxes = [i for i in wa.cw.inboxes if i["channel_type"] == "Channel::Whatsapp"]
    assert len(inboxes) == 1
    assert inboxes[0]["provider_config"] == {"api_key": WA_TOKEN, "phone_number_id": "106540352242922",
                                             "business_account_id": "102290129340398",
                                             "webhook_verify_token": "v" * 32, "verification_pin": "123456"}


@pytest.mark.parametrize(("where", "failure", "starts"), [
    ("106540352242922?fields=display_phone_number", (401, 190), "token: "),
    ("106540352242922?fields=display_phone_number", (400, 100), "ids: "),
    ("102290129340398/phone_numbers?fields=id&limit=100", (400, 100), "ids: "),
    ("106540352242922?fields=display_phone_number", (503, 2), "Meta refused")])
def test_what_the_customer_typed_wrong_is_told_apart_before_anything_is_made(wa, where, failure, starts):
    wa.fail["GET", where] = failure
    report = runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))
    assert not report["ok"] and report["error"].startswith(starts) and WA_TOKEN not in report["error"]
    assert not [i for i in wa.cw.inboxes if i["channel_type"] == "Channel::Whatsapp"]


def test_a_number_of_another_whatsapp_account_is_refused(wa):
    report = runner.connect_whatsapp(WA_CONFIG, {**WA_TASK, "phone_number_id": "106540352242999"})
    assert not report["ok"] and report["error"].startswith("ids: ")


def test_a_number_chatwoot_already_has_elsewhere_is_number_taken(wa):
    wa.cw.refuse = ("POST", "inboxes")
    report = runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))
    assert not report["ok"] and report["error"].startswith("number_taken: ") and wa.sip == []


def test_another_orders_account_is_never_touched(wa):
    report = runner.connect_whatsapp(WA_CONFIG, {**WA_TASK, "order_id": "cs_test_2"})
    assert not report["ok"] and "not this order's" in report["error"]
    assert not [i for i in wa.cw.inboxes if i["channel_type"] == "Channel::Whatsapp"]


def test_calls_under_metas_limit_leave_the_messages_connected(wa):
    wa.fail["POST", "106540352242922/settings"] = (400, 138015)
    report = runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))
    assert report["ok"] and report["calls"] == "limit" and wa.sip == []


def test_without_the_tls_host_the_calls_are_unavailable_and_meta_is_not_told(wa):
    report = runner.connect_whatsapp(CONFIG, dict(WA_TASK))
    assert report["ok"] and report["calls"] == "unavailable"
    assert not [c for c in wa.graph if c[0] == "POST"]


@pytest.mark.parametrize("broken", ["line", "flow"])
def test_calls_that_cannot_reach_the_receptionist_are_turned_off_again(wa, broken, capsys):
    if broken == "line":
        wa.line = 4
    else:
        wa.flow = {"ok": False, "error": "flow 5 is missing or archived"}
    report = runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))
    assert report["ok"] and report["calls"] == "failed"
    assert wa.graph[-1] == ("POST", "106540352242922/settings", {"calling": {"status": "DISABLED"}})
    assert WA_PASSWORD not in capsys.readouterr().out


def test_a_webhook_chatwoot_cannot_set_does_not_undo_the_number(wa):
    wa.cw.refuse = ("POST", "register_webhook")
    assert runner.connect_whatsapp(WA_CONFIG, dict(WA_TASK))["ok"]


@pytest.mark.parametrize(("field", "value"), [
    ("whatsapp_token", "short"), ("phone_number_id", "../me"), ("waba_id", ""), ("profile", "T;rm"),
    ("account_id", "x"), ("order_id", ""), ("workflow_id", "abc"), ("company_name", "")])
def test_connect_whatsapp_refuses_a_task_it_does_not_recognise(wa, field, value):
    report = runner.connect_whatsapp(WA_CONFIG, {**WA_TASK, field: value})
    assert not report["ok"] and wa.graph == [] and WA_TOKEN not in report["error"]


def test_a_meta_error_keeps_the_code_never_the_body_or_the_token(monkeypatch):
    def refuse(request, timeout):
        assert WA_TOKEN not in request.full_url
        body = io.BytesIO(f'{{"error": {{"code": 190, "message": "bad token {WA_TOKEN}"}}}}'.encode())
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, body)
    monkeypatch.setattr(runner.urllib.request, "urlopen", refuse)
    with pytest.raises(runner.GraphError) as caught:
        runner.graph("the phone number", "GET", "1?fields=x", WA_TOKEN)
    assert caught.value.code == 190 and WA_TOKEN not in str(caught.value)


# ── bl-site-package's version while its repo is private ─────────────────────


def test_the_released_version_is_read_with_hermes_token_and_falls_back_to_the_public_address(monkeypatch):
    asked = []

    def site_json(target):
        asked.append(target)
        return None if isinstance(target, str) else {"version": "1.60.0"}
    monkeypatch.setattr(runner, "site_json", site_json)
    monkeypatch.setattr(runner, "hermes_container", lambda: "hermes")
    monkeypatch.setattr(runner, "hermes_env", lambda container, name: "tok" if name == "GITHUB_TOKEN" else "")
    assert runner.released_package() == {"version": "1.60.0"}
    assert asked[0].unredirected_hdrs["Authorization"] == "Bearer tok" and not asked[0].headers.get("Authorization")

    monkeypatch.setattr(runner, "hermes_env", lambda container, name: "")
    assert runner.released_package() is None and asked[-1] == runner.RELEASED_PACKAGE_JSON
