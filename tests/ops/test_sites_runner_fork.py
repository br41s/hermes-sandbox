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


# ── create_chat_inbox against a fake Chatwoot that keeps state ───────────────

CW = "https://chat.example.com"
BOT_URL = "https://wa.biglobster.top/webhook?secret=" + "s" * 43
CHAT_TASK = {"order_id": "cs_test_1", "company_name": "Tienda", "customer_email": "Ana@Tienda.es",
             "site_url": "https://tienda.es", "bot_webhook_url": BOT_URL}
CONFIG = {"CHATWOOT_URL": CW, "CHATWOOT_PLATFORM_TOKEN": "platform-token-123"}
BOT_TOKEN = "botTokenSecretValue1234"


class FakeChatwoot:
    """Accounts, users, bots, inboxes and agents in memory; refuses the Account API to the platform token."""

    def __init__(self):
        self.accounts, self.bots, self.inboxes, self.agents, self.calls = [], [], [], [], []
        self.users, self.admins = {}, set()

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
        if (method, path) == ("POST", "/platform/api/v1/users"):
            return self.users.setdefault(body["email"], {"id": 7, "email": body["email"]})
        if path.endswith("/account_users"):
            self.admins.add(int(path.split("/")[5]))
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
