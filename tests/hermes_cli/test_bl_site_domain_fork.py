"""A Site Launch website moves to the customer's own domain, guided (hermes_cli/bl_connect/domain.py).

The page is public, so its signed link is the whole boundary: a connect link is not one, and a
valid one only records the typed domain. Everything after is the sweep's, step by step: DNS read
on two public resolvers, an ``add_domain`` task for the runner through the real signed ops
routes, proof that HTTPS answers as this very instance, then the switch. DNS, the site's
answers, SMTP and Cloudflare are faked; the state files and the ops routes are real.
"""
import asyncio
import hashlib
import hmac
import http.client
import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_chat_registry
from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops as ops
from hermes_cli.bl_connect import domain, flow, order_link

SECRET = "connect-secret-test"
RUNNER = "runner-secret-test"
SITE = "https://s-ab12cd.sites.biglobster.top"
DAY = 86400
OTHER_IP = "203.0.113.9"
REAL_POINTS_HERE = domain.points_here


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, SECRET)
    monkeypatch.setenv(ops.SECRET_ENV_VAR, RUNNER)
    monkeypatch.setenv(flow.BASE_URL_ENV, "http://testserver")
    monkeypatch.delenv(domain.CF_TOKEN_ENV, raising=False)
    monkeypatch.delenv(domain.CF_ACCOUNT_ENV, raising=False)
    rental._save_state(rental.ORDERS_FILENAME, {"ord_1": {"status": "provisioned", "result": {
        "site_launch": True, "site_url": SITE, "profile": "bl-tienda", "panel_password": "panel-pw"}}})
    profile = tmp_path / "profiles" / "bl-tienda"
    profile.mkdir(parents=True)
    (profile / ".env").write_text(f"BL_SITE_URL={SITE}\nMAINT_REPORT_EMAIL=ana@tienda.es\n")
    return tmp_path


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(domain.router)
    app.include_router(ops.router)
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def dns(monkeypatch):
    """A fake DNS: ``zone`` names with an SOA, ``a``/``aaaa``/``caa``/``ns`` answers, per resolver if needed."""
    world = {"zones": {"tienda.es"}, "a": {"tienda.es": [domain.SERVER_IP], "www.tienda.es": [domain.SERVER_IP]},
             "aaaa": {}, "caa": {}, "txt": {}, "ns": {"tienda.es": ["ns1.registrar.example."]}, "down": False, "by": {}}

    def fake(resolver, name, rtype):
        if world["down"]:
            return None
        if world.get("status") is not None:
            return {"Status": world["status"]}
        here = {**world, **world["by"].get(resolver, {})}
        code = {"SOA": 6, "A": 1, "AAAA": 28, "CAA": 257, "NS": 2, "TXT": 16}[rtype]
        values = {"SOA": ["ns1. host. 1 2 3 4 5"] if name in here["zones"] else [],
                  "A": here["a"].get(name, []), "AAAA": here["aaaa"].get(name, []),
                  "CAA": here["caa"].get(name, []), "NS": here["ns"].get(name, []),
                  "TXT": here["txt"].get(name, [])}[rtype]
        return {"Status": 0, "Answer": [{"name": f"{name}.", "type": code, "data": v} for v in values]}
    monkeypatch.setattr(domain, "_doh_get", fake)
    # A normal customer: their domain points elsewhere when they type it, and DNS turns right later.
    # The TXT tests below put the real typing-time lookup back.
    monkeypatch.setattr(domain, "points_here", lambda name: False)
    return world


@pytest.fixture
def mail(monkeypatch):
    sent = []
    from tools import maintenance_mail
    monkeypatch.setattr(maintenance_mail, "send", lambda to, subject, body, **kw: sent.append((to, subject, body))
                        or {"sent": True})
    return sent


def _link(order_id="ord_1", lang="es"):
    return order_link.mint_domain(order_id, lang, int(time.time()) + 3600)


def _records():
    return rental._load_state(domain.DOMAINS_FILENAME).get("domains") or {}


def _sweep(now):
    return asyncio.run(domain.sweep(now))


def _signed(body):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(RUNNER.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"content": raw, "headers": {"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"}}


def _runner_does(client, ok=True, **report):
    """The runner's round: take the next task, report it."""
    rental._save_state(rental.INSTANCES_FILENAME, {"instances": [
        {"site_url": f"https://s-{i:06d}.sites.biglobster.top", "status": "free"} for i in range(5)]})  # no restock
    [task] = client.post("/api/bl/ops/pending", **_signed({"runner": "netcup"})).json()["tasks"]
    answer = client.post("/api/bl/ops/result", **_signed({"id": task["id"], "ok": ok, **report}))
    assert answer.status_code == 200
    return task


def _requested(client, typed="tienda.es"):
    return client.post("/conectar/dominio", data={"o": _link(), "domain": typed})


# ── the link and the page ────────────────────────────────────────────────────

def test_the_domain_link_is_its_own_credential_and_never_a_connect_link(home):
    token = _link()
    assert order_link.verify_domain(token)["order_id"] == "ord_1"
    assert order_link.verify(token) is None
    connect = order_link.mint({"order_id": "ord_1", "lang": "es", "exp": int(time.time()) + 3600,
                               "slug": "tienda", "client_name": "Tienda", "agents": []})
    assert order_link.verify_domain(connect) is None
    assert order_link.verify_domain(token[:-2] + "xx") is None
    assert order_link.verify_domain(order_link.mint_domain("ord_1", "es", int(time.time()) - 1)) is None
    link = domain.link_for("ord_1")
    assert link.startswith("http://testserver/conectar/dominio?o=")


def test_without_the_secret_there_is_no_link_and_no_page(client, monkeypatch):
    token = _link()
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    assert domain.link_for("ord_1") is None
    assert client.get("/conectar/dominio", params={"o": token}).status_code == 403
    assert client.post("/conectar/dominio", data={"o": token, "domain": "tienda.es"}).status_code == 403
    assert _records() == {}


@pytest.mark.parametrize("typed,expected", [
    ("https://www.Tienda.es/contacto", "www.tienda.es"), ("tienda.es.", "tienda.es"),
    ("tiénda.es", "xn--tinda-csa.es"), ("straße.de", None), ("s-ab12cd.sites.biglobster.top", None), ("biglobster.top", None),
    ("tienda", None), ("tienda .es", None), ("", None)])
def test_what_the_customer_types_becomes_a_public_domain_or_nothing(typed, expected):
    assert domain.normalize(typed) == expected


def test_an_order_that_is_not_a_provisioned_site_launch_gets_no_form(client, home):
    rental._save_state(rental.ORDERS_FILENAME, {"ord_1": {"status": "provisioned", "result": {
        "site_url": "https://tienda.es", "profile": "bl-tienda"}}})
    assert client.get("/conectar/dominio", params={"o": _link()}).status_code == 404
    assert _requested(client).status_code == 404 and _records() == {}


def test_a_domain_of_their_own_gets_the_a_and_www_records(client, dns):
    page = client.get("/conectar/dominio", params={"o": _link()})
    assert page.status_code == 200 and page.headers["Cache-Control"] == "no-store" and "<form" in page.text
    assert _requested(client, "https://www.tienda.es/").status_code == 303
    record = _records()["ord_1"]
    assert (record["domain"], record["kind"], record["www"], record["status"]) == ("tienda.es", "apex", True, "waiting_dns")
    assert record["email"] == "ana@tienda.es" and record["site_url"] == SITE
    page = client.get("/conectar/dominio", params={"o": _link()}).text
    assert domain.SERVER_IP in page and ">@<" in page and ">www<" in page and "Cloudflare" not in page


def test_a_subdomain_gets_one_cname_to_the_pool_name_and_cloudflare_a_grey_cloud_warning(client, dns):
    dns["ns"]["tienda.es"] = ["ada.ns.cloudflare.com."]
    _requested(client, "web.tienda.es")
    record = _records()["ord_1"]
    assert (record["kind"], record["www"], record["cloudflare"]) == ("sub", False, True)
    assert domain.records_for(record) == [("CNAME", "web", "s-ab12cd.sites.biglobster.top")]
    assert "nube en gris" in client.get("/conectar/dominio", params={"o": _link()}).text


@pytest.mark.parametrize("typed,problem", [("no es un dominio", "invalid"), ("nadie.es", "not_registered")])
def test_a_bad_domain_comes_back_to_the_page_with_fixed_text(client, dns, typed, problem):
    answer = _requested(client, typed)
    assert answer.status_code == 303 and parse_qs(urlparse(answer.headers["location"]).query)["n"] == [problem]
    assert _records() == {}
    page = client.get(answer.headers["location"]).text
    assert domain._NOTICES["es"][problem] in page


def test_a_domain_being_connected_cannot_be_swapped_from_the_page(client, dns):
    _requested(client)
    state = rental._load_state(domain.DOMAINS_FILENAME)
    state["domains"]["ord_1"]["status"] = "adding"
    rental._save_state(domain.DOMAINS_FILENAME, state)
    dns["zones"].add("otra.es")
    assert _requested(client, "otra.es").status_code == 409
    assert _records()["ord_1"]["domain"] == "tienda.es"
    assert _requested(client, "tienda.es").status_code == 303 and _records()["ord_1"]["status"] == "adding"


# ── DNS ──────────────────────────────────────────────────────────────────────

def _apex():
    return {"domain": "tienda.es", "zone": "tienda.es", "www": True}


def test_dns_is_right_only_when_every_name_points_here_alone_on_both_resolvers(dns):
    assert domain.check_dns(_apex()) is None
    dns["by"]["https://8.8.8.8/resolve"] = {"a": {"tienda.es": [OTHER_IP], "www.tienda.es": [domain.SERVER_IP]}}
    assert domain.check_dns(_apex()) == "a_other"
    dns["by"] = {}
    dns["a"]["tienda.es"] = [domain.SERVER_IP, OTHER_IP]
    assert domain.check_dns(_apex()) == "a_other"
    dns["a"]["tienda.es"] = []
    assert domain.check_dns(_apex()) == "a_missing"
    dns["a"]["tienda.es"] = [domain.SERVER_IP]
    dns["aaaa"]["tienda.es"] = ["2001:db8::1"]
    assert domain.check_dns(_apex()) == "aaaa"
    dns["aaaa"] = {}
    dns["a"]["www.tienda.es"] = []
    assert domain.check_dns(_apex()) == "www"
    dns["down"] = True
    assert domain.check_dns(_apex()) == "unreachable"


def test_a_caa_record_blocks_only_when_it_names_issuers_without_lets_encrypt(dns):
    dns["caa"]["tienda.es"] = ['0 issue "digicert.com"']
    assert domain.check_dns(_apex()) == "caa"
    dns["caa"]["tienda.es"] = ['0 issue "digicert.com"', '0 issue "letsencrypt.org; validationmethods=http-01"']
    assert domain.check_dns(_apex()) is None
    dns["caa"]["tienda.es"] = ['0 iodef "mailto:it@tienda.es"']
    assert domain.check_dns(_apex()) is None
    raw = bytes([0, 5]) + b"issue" + b"digicert.com"
    dns["caa"]["tienda.es"] = [f"\\# {len(raw)} {raw.hex()}"]
    assert domain.check_dns(_apex()) == "caa"


# ── the sweep ────────────────────────────────────────────────────────────────

@pytest.fixture
def site(monkeypatch):
    """The new domain's HTTPS answer and the panel; ``calls`` records the panel writes."""
    world = {"serves": True, "panel_error": None, "calls": []}
    monkeypatch.setattr(domain, "serves_this_instance", lambda record: world["serves"])

    def set_site_url(record, password):
        world["calls"].append((record["domain"], password))
        return world["panel_error"]
    monkeypatch.setattr(domain, "set_site_url", set_site_url)
    return world


def test_right_dns_goes_live_through_the_runner_then_the_panel_profile_and_one_e_mail(client, dns, mail, site, home):
    _requested(client)
    now = int(time.time())
    assert _sweep(now) == [] and _records()["ord_1"]["status"] == "adding"
    task = _runner_does(client, fqdn=[SITE, "https://tienda.es", "https://www.tienda.es"], coolify_uuid="app1")
    assert task["type"] == "add_domain" and (task["site_url"], task["domain"], task["www"]) == (SITE, "tienda.es", True)
    alerts = _sweep(now + 600)
    record = _records()["ord_1"]
    assert record["status"] == "live" and site["calls"] == [("tienda.es", "panel-pw")]
    assert "BL_SITE_URL=https://tienda.es" in (home / "profiles" / "bl-tienda" / ".env").read_text()
    [(to, subject, body)] = mail
    assert to == "ana@tienda.es" and subject == "Tu web ya está en tu dominio" and SITE in body
    assert len(alerts) == 1 and "Turnstile not updated for tienda.es" in alerts[0]
    assert _sweep(now + 1200) == [] and len(mail) == 1  # once each


def test_a_live_domain_moves_the_chat_assistants_site_url_too(client, dns, mail, site, home):
    entry = {"siteUrl": SITE, "openrouterApiKey": "sk-or-test", "enabled": True}
    asyncio.run(bl_chat_registry.upsert("bl-tienda", 4, entry))
    asyncio.run(bl_chat_registry.upsert("bl-otra", 5, entry))
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    _sweep(now + 600)
    entries = bl_chat_registry._load_registry()["entries"]
    assert entries["4"]["entry"]["siteUrl"] == "https://tienda.es"
    assert entries["5"]["entry"]["siteUrl"] == SITE
    assert _records()["ord_1"]["done"].get("chat")


def test_an_unreadable_chat_registry_is_retried_and_never_undoes_the_switch(client, dns, mail, site, home):
    (home / bl_chat_registry.REGISTRY_FILENAME).write_text("{not json")
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    _sweep(now + 600)
    record = _records()["ord_1"]
    assert record["status"] == "live" and not record["done"].get("chat")
    assert "chat registry siteUrl" in record["last_error"]
    (home / bl_chat_registry.REGISTRY_FILENAME).unlink()
    _sweep(now + 1200)
    assert _records()["ord_1"]["done"].get("chat")


def test_nothing_switches_before_https_answers_as_this_instance_and_the_ceo_hears_at_2_hours(client, dns, mail, site):
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    site["serves"] = False
    assert _sweep(now + 600) == [] and _records()["ord_1"]["status"] == "added" and site["calls"] == [] and mail == []
    [alert] = _sweep(now + domain.NO_CERT_SECONDS + 600)
    assert "HTTPS still does not answer" in alert
    assert _sweep(now + domain.NO_CERT_SECONDS + 1200) == []
    site["serves"] = True
    _sweep(now + domain.NO_CERT_SECONDS + 1800)
    assert _records()["ord_1"]["status"] == "live" and "no_cert" not in _records()["ord_1"]["alerted"]


def test_a_panel_that_refuses_is_retried_and_heard_of_on_the_second_error(client, dns, mail, site):
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    site["panel_error"] = "panel login at x answered 401"
    assert _sweep(now + 600) == [] and _records()["ord_1"]["status"] == "added"
    [alert] = _sweep(now + 1200)
    assert "2 errors in a row" in alert and "401" in alert and mail == []
    site["panel_error"] = None
    _sweep(now + 1800)
    assert _records()["ord_1"]["status"] == "live"


def test_a_runner_that_keeps_failing_is_left_alone_after_three_attempts_until_the_customer_resubmits(client, dns, mail, site):
    _requested(client)
    now = int(time.time())
    alerts = _sweep(now)  # queues add_domain
    for attempt in range(domain.MAX_ADD_ATTEMPTS):
        _runner_does(client, ok=False, error="Coolify answered 422")
        alerts += _sweep(now + (2 * attempt + 1) * 600)  # records the failure: retried next round, or blocked
        if attempt < domain.MAX_ADD_ATTEMPTS - 1:
            assert _records()["ord_1"]["status"] == "dns_ok"
            alerts += _sweep(now + (2 * attempt + 2) * 600)  # queues it again
    record = _records()["ord_1"]
    assert record["status"] == "blocked" and record["attempts"] == domain.MAX_ADD_ATTEMPTS
    assert sum("errors in a row" in a for a in alerts) == 1 and "422" in record["last_error"]
    assert _sweep(now + 5000) == [] and rental._load_state(ops.OPS_FILENAME).get("queue") == []
    _requested(client)  # the customer submits the page again: it starts over
    assert _records()["ord_1"]["status"] == "waiting_dns" and _records()["ord_1"]["attempts"] == 0


def test_wrong_dns_is_reminded_on_day_3_and_10_and_the_ceo_hears_on_day_14(client, dns, mail, site):
    dns["a"]["tienda.es"] = [OTHER_IP]
    _requested(client)
    start = _records()["ord_1"]["requested_at"]
    assert _sweep(start + DAY) == [] and mail == []
    assert _records()["ord_1"]["dns_problem"] == "a_other"
    _sweep(start + 3 * DAY)
    _sweep(start + 3 * DAY + 600)
    [(to, subject, body)] = mail
    assert to == "ana@tienda.es" and "tienda.es" in subject and domain.SERVER_IP in body and "/conectar/dominio?o=" in body
    _sweep(start + 10 * DAY)
    assert len(mail) == 2
    [alert] = _sweep(start + 15 * DAY)
    assert "14 days ago" in alert and "ana@tienda.es" in alert
    assert _sweep(start + 15 * DAY + 600) == []


def test_dns_that_cannot_be_read_decides_nothing(client, dns, mail):
    _requested(client)
    dns["down"] = True
    _sweep(int(time.time()) + 4 * DAY)
    record = _records()["ord_1"]
    assert record["status"] == "waiting_dns" and mail == [] and record.get("dns_problem") is None


# ── Turnstile ────────────────────────────────────────────────────────────────

@pytest.fixture
def cloudflare(monkeypatch):
    monkeypatch.setenv(domain.CF_TOKEN_ENV, "cf-token-test")
    monkeypatch.setenv(domain.CF_ACCOUNT_ENV, "acct")
    widgets = {domain.SHARED_WIDGET: {"name": "BigLobster sites", "mode": "managed",
                                      "domains": [domain.POOL_HOSTNAME, "cliente.biglobster.top"]}}
    calls = []

    def cf(method, path, body=None):
        calls.append((method, path, body))
        if method == "POST":
            key = f"0x4AAAAAAnew{len(widgets):08d}"
            widgets[key] = {**body, "sitekey": key, "secret": "0x4AAAAAAsecret-" + "s" * 20}
            return widgets[key]
        widget = widgets[path.lstrip("/")]
        if method == "PUT":
            widget.update(body)
        return {**widget, "secret": widget.get("secret", "shared-secret-never-used")}
    monkeypatch.setattr(domain, "_cf", cf)
    return {"widgets": widgets, "calls": calls}


def test_the_shared_widget_gets_the_domain_with_its_whole_list_kept(home, cloudflare):
    assert domain.place_in_widget("tienda.es", []) == (domain.SHARED_WIDGET, None)
    [(get, _p, _b), (put, path, body), (check, _p2, _b2)] = cloudflare["calls"]
    assert (get, put, path, check) == ("GET", "PUT", f"/{domain.SHARED_WIDGET}", "GET")
    assert body["domains"] == [domain.POOL_HOSTNAME, "cliente.biglobster.top", "tienda.es"] and body["mode"] == "managed"
    assert domain.place_in_widget("tienda.es", []) == (domain.SHARED_WIDGET, None)  # already listed: no PUT
    assert [m for m, _p, _b in cloudflare["calls"]].count("PUT") == 1


def test_a_live_site_waits_for_turnstile_credentials_and_is_placed_once_they_are_set(client, dns, mail, site, monkeypatch):
    monkeypatch.setenv(domain.CF_ACCOUNT_ENV, "acct")
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    [alert] = _sweep(now + 600)
    assert "Turnstile not updated" in alert
    monkeypatch.setenv(domain.CF_TOKEN_ENV, "cf-token-test")
    calls = []
    monkeypatch.setattr(domain, "place_in_widget", lambda d, ours: calls.append(d) or (domain.SHARED_WIDGET, None))
    assert _sweep(now + 1200) == []
    record = _records()["ord_1"]
    assert calls == ["tienda.es"] and record["done"].get("turnstile") and "turnstile" not in record["alerted"]
    assert record["turnstile_widget"] == domain.SHARED_WIDGET and len(mail) == 1


def test_a_full_shared_widget_means_a_new_widget_whose_keys_reach_the_site_and_never_stay_on_disk(
        client, dns, mail, site, cloudflare, home):
    cloudflare["widgets"][domain.SHARED_WIDGET]["domains"] = [f"d{i}.es" for i in range(domain.WIDGET_HOSTNAMES)]
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    assert _sweep(now + 600) == []
    record = _records()["ord_1"]
    new = record["turnstile_widget"]
    assert new != domain.SHARED_WIDGET and rental._load_state(domain.DOMAINS_FILENAME)["widgets"] == [new]
    assert cloudflare["widgets"][new]["domains"] == [domain.POOL_HOSTNAME, "tienda.es"]
    assert not record["done"].get("turnstile") and record["status"] == "live" and mail == []  # waits for Turnstile
    task = _runner_does(client)
    assert task["type"] == "set_turnstile" and task["site_key"] == new and task["secret"].startswith("0x4AAAAAAsecret")
    assert task["secret"] not in (home / ops.OPS_FILENAME).read_text()
    assert task["secret"] not in (home / domain.DOMAINS_FILENAME).read_text()
    _sweep(now + 1200)
    assert _records()["ord_1"]["done"].get("turnstile") and len(mail) == 1


def _second_order():
    profile = Path(os.environ["HERMES_HOME"]) / "profiles" / "bl-otra"
    profile.mkdir(parents=True)
    (profile / ".env").write_text("MAINT_REPORT_EMAIL=luis@otra.es\n")
    state = rental._load_state(rental.ORDERS_FILENAME)
    state["ord_2"] = {"status": "provisioned", "result": {"site_launch": True, "profile": "bl-otra",
                                                          "site_url": "https://s-zz99yy.sites.biglobster.top"}}
    rental._save_state(rental.ORDERS_FILENAME, state)


def test_a_domain_another_order_is_connecting_is_refused(client, dns, home):
    _second_order()
    assert client.post("/conectar/dominio", data={"o": _link("ord_2"), "domain": "tienda.es"}).status_code == 303
    state = rental._load_state(domain.DOMAINS_FILENAME)
    state["domains"]["ord_2"]["status"] = "live"
    rental._save_state(domain.DOMAINS_FILENAME, state)
    answer = _requested(client)  # ord_1 types the same domain: it points here too, as every site here does
    assert parse_qs(urlparse(answer.headers["location"]).query)["n"] == ["taken"]
    assert list(_records()) == ["ord_2"]


def _txt(dns, record, value=None):
    """Publish the record's ownership TXT (or another ``value``), quoted as resolvers answer it."""
    dns["txt"][f"_biglobster.{record['domain']}"] = [f'"{value or "bl-verify=" + record["txt_token"]}"']


def test_two_orders_typing_one_domain_both_have_to_prove_it(client, dns, mail, site):
    _second_order()
    client.post("/conectar/dominio", data={"o": _link("ord_2"), "domain": "tienda.es"})  # a squatter, DNS unproven
    assert not _records()["ord_2"].get("txt_required")  # alone, nobody asks it for proof
    assert _requested(client).status_code == 303
    first, second = _records()["ord_2"], _records()["ord_1"]
    assert first["txt_required"] and second["txt_required"] and first["txt_token"] != second["txt_token"]
    now = int(time.time())
    _sweep(now)  # DNS is right for both, and neither proved anything
    assert {(r["status"], r.get("dns_problem")) for r in _records().values()} == {("waiting_dns", "txt_missing")}
    _txt(dns, second)  # the real owner publishes theirs
    _sweep(now + 600)
    assert _records()["ord_1"]["status"] == "adding" and _records()["ord_2"]["status"] == "waiting_dns"
    assert [t["type"] for t in rental._load_state(ops.OPS_FILENAME)["queue"]] == ["add_domain"]


def test_a_domain_already_pointing_here_when_typed_waits_for_its_txt(client, dns, mail, site, monkeypatch):
    monkeypatch.setattr(domain, "points_here", REAL_POINTS_HERE)  # tienda.es already resolves to us
    _requested(client)
    record = _records()["ord_1"]
    assert record["txt_required"] and len(record["txt_token"]) >= 24
    page = client.get("/conectar/dominio", params={"o": _link()}).text
    assert ">TXT<" in page and ">_biglobster<" in page and f"bl-verify={record['txt_token']}" in page
    assert "Tu dominio ya apunta a nuestro servidor; este registro demuestra que es tuyo." in page
    now = int(time.time())
    _sweep(now)
    assert (_records()["ord_1"]["status"], _records()["ord_1"]["dns_problem"]) == ("waiting_dns", "txt_missing")
    _txt(dns, record)
    _sweep(now + 600)
    assert _records()["ord_1"]["status"] == "adding"
    _requested(client)  # the same domain again: the requirement is never lifted
    assert _records()["ord_1"]["txt_required"] and _records()["ord_1"]["txt_token"] == record["txt_token"]


def test_a_txt_with_another_value_does_not_pass(client, dns, mail, site, monkeypatch):
    monkeypatch.setattr(domain, "points_here", REAL_POINTS_HERE)
    _requested(client)
    record = _records()["ord_1"]
    _txt(dns, record, value="bl-verify=" + "x" * 24)
    assert domain.check_dns(record) == "txt_missing"
    _txt(dns, record, value=f"bl-verify={record['txt_token']}-and-more")
    assert domain.check_dns(record) == "txt_missing"
    dns["by"]["https://8.8.8.8/resolve"] = {"txt": {}}  # one resolver still without it
    _txt(dns, record)
    assert domain.check_dns(record) == "txt_missing"
    dns["by"] = {}
    dns["txt"][f"_biglobster.{record['domain']}"] = [f'"bl-verify=" "{record["txt_token"]}"']  # split strings
    assert domain.check_dns(record) is None


def test_dns_that_cannot_be_read_when_typed_asks_for_the_txt(client, dns, monkeypatch):
    monkeypatch.setattr(domain, "points_here", REAL_POINTS_HERE)
    calls = []
    real_get = domain._doh_get

    def flaky(resolver, name, rtype):  # the zone reads, the typing-time A lookups fail
        calls.append(rtype)
        return {"Status": 2} if rtype == "A" else real_get(resolver, name, rtype)
    monkeypatch.setattr(domain, "_doh_get", flaky)
    _requested(client)
    assert _records()["ord_1"]["txt_required"] and "A" in calls


def test_a_normal_customer_never_sees_a_txt_row(client, dns, mail, site, monkeypatch):
    monkeypatch.setattr(domain, "points_here", REAL_POINTS_HERE)
    dns["a"] = {"tienda.es": [OTHER_IP], "www.tienda.es": [OTHER_IP]}  # still at their old host when typed
    _requested(client)
    record = _records()["ord_1"]
    assert not record.get("txt_required")
    page = client.get("/conectar/dominio", params={"o": _link()}).text
    assert ">TXT<" not in page and "_biglobster" not in page and "demuestra que es tuyo" not in page
    dns["a"] = {"tienda.es": [domain.SERVER_IP], "www.tienda.es": [domain.SERVER_IP]}  # then they follow the page
    _sweep(int(time.time()))
    assert _records()["ord_1"]["status"] == "adding"


def test_the_reminder_names_the_missing_txt(client, dns, mail, site, monkeypatch):
    monkeypatch.setattr(domain, "points_here", REAL_POINTS_HERE)
    _requested(client)
    record = _records()["ord_1"]
    _sweep(record["requested_at"] + 3 * DAY)
    [(_to, _subject, body)] = mail
    assert f"bl-verify={record['txt_token']}" in body and "_biglobster" in body and "TXT" in body


def test_a_body_larger_than_the_form_is_refused_before_it_is_read(client, dns):
    big = client.post("/conectar/dominio", data={"o": _link(), "domain": "tienda.es", "pad": "x" * 5000})
    assert big.status_code == 413 and _records() == {}


# ── the corrective round: failures stay with their domain ────────────────────

def test_one_domain_that_raises_costs_neither_the_others_nor_the_order_sweep(client, dns, mail, site, monkeypatch):
    _second_order()
    dns["zones"].add("otra.es")
    dns["a"].update({"otra.es": [domain.SERVER_IP], "www.otra.es": [domain.SERVER_IP]})
    _requested(client)
    client.post("/conectar/dominio", data={"o": _link("ord_2"), "domain": "otra.es"})
    real = domain.check_dns

    def check(record):
        if record["domain"] == "tienda.es":
            raise http.client.IncompleteRead(b"")
        return real(record)
    monkeypatch.setattr(domain, "check_dns", check)
    now = int(time.time())
    assert _sweep(now) == []
    assert _records()["ord_2"]["status"] == "adding"
    broken = _records()["ord_1"]
    assert broken["status"] == "waiting_dns" and broken["errors"] == 1 and "IncompleteRead" in broken["last_error"]
    [alert] = _sweep(now + 600)
    assert "tienda.es" in alert and "2 errors in a row" in alert

    from hermes_cli.bl_connect import notices

    async def explode(now):
        raise RuntimeError("domains file unreadable")
    monkeypatch.setattr(domain, "sweep", explode)
    answer = asyncio.run(notices.sweep(now + 1200))
    assert any("customer-domain step failed" in a for a in answer["alerts"]) and "reminders_sent" in answer


def test_doh_servfail_is_no_answer_not_a_missing_record(dns):
    dns["status"] = 2
    assert domain.check_dns(_apex()) == "unreachable"
    assert domain.inspect("tienda.es") == {"problem": "dns_unreachable"}


def test_the_profile_url_is_written_without_touching_the_shared_environment(client, dns, mail, site, home, monkeypatch):
    monkeypatch.setenv("BL_SITE_URL", "https://biglobster.top")  # the launch profile's own value
    before = dict(os.environ)
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    _sweep(now + 600)
    assert _records()["ord_1"]["status"] == "live" and dict(os.environ) == before
    text = (home / "profiles" / "bl-tienda" / ".env").read_text()
    assert text.count("BL_SITE_URL=") == 1 and "MAINT_REPORT_EMAIL=ana@tienda.es" in text


def test_a_refused_profile_write_never_goes_live(client, dns, mail, site, monkeypatch):
    from hermes_cli import config
    monkeypatch.setattr(config, "env_write_refusal", lambda key, action: f"Cannot {action} {key}: managed")
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    _sweep(now + 600)
    record = _records()["ord_1"]
    assert record["status"] == "added" and "managed" in record["last_error"] and mail == []
    assert record["done"].get("site_url") and not record["done"].get("profile")


def test_two_domains_going_live_together_both_stay_on_the_shared_widget(client, dns, mail, site, cloudflare):
    _second_order()
    dns["zones"].add("otra.es")
    dns["a"].update({"otra.es": [domain.SERVER_IP], "www.otra.es": [domain.SERVER_IP]})
    _requested(client)
    client.post("/conectar/dominio", data={"o": _link("ord_2"), "domain": "otra.es"})
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    _runner_does(client)
    _sweep(now + 600)
    listed = cloudflare["widgets"][domain.SHARED_WIDGET]["domains"]
    assert "tienda.es" in listed and "otra.es" in listed
    assert all(r["done"].get("turnstile") for r in _records().values()) and len(mail) == 2


def test_a_turnstile_failure_holds_the_e_mail_when_turnstile_can_be_done(client, dns, mail, site, cloudflare, monkeypatch):
    def refuse(domain_, ours):
        raise domain.CloudflareError("Cloudflare answered 403")
    monkeypatch.setattr(domain, "place_in_widget", refuse)
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    _sweep(now + 600)
    assert _records()["ord_1"]["status"] == "live" and mail == []


def test_a_new_widget_is_recorded_even_when_the_round_fails_after_it(client, dns, mail, site, cloudflare, monkeypatch):
    cloudflare["widgets"][domain.SHARED_WIDGET]["domains"] = [f"d{i}.es" for i in range(domain.WIDGET_HOSTNAMES)]
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    monkeypatch.setattr(domain.bl_site_ops, "queue_task", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        _sweep(now + 600)
    assert len(rental._load_state(domain.DOMAINS_FILENAME)["widgets"]) == 1


def test_the_https_proof_follows_no_redirect(monkeypatch):
    from tools.site_adapters import public_net
    hops = []

    def hop(method, url, headers, body, timeout, max_bytes):
        hops.append(url)
        if url.startswith("https://tienda.es"):
            return 301, {}, b"", f"{SITE}/api/setup/status"
        return 200, {}, json.dumps({"configured": True, "company_name": "Tienda"}).encode(), None
    monkeypatch.setattr(public_net, "_hop", hop)
    monkeypatch.setattr(public_net, "block_reason", lambda url, allow_local=False: None)
    assert domain.serves_this_instance({"domain": "tienda.es", "site_url": SITE}) is False
    assert hops == ["https://tienda.es/api/setup/status", f"{SITE}/api/setup/status"]


def test_a_live_domain_without_an_e_mail_address_is_heard_of_once_and_leaves_the_sweep(client, dns, mail, site, home):
    (home / "profiles" / "bl-tienda" / ".env").write_text(f"BL_SITE_URL={SITE}\n")
    _requested(client)
    now = int(time.time())
    _sweep(now)
    _runner_does(client)
    alerts = _sweep(now + 600)
    assert any("no e-mail address" in a for a in alerts) and mail == []
    assert not any("no e-mail address" in a for a in _sweep(now + 1200))


def test_no_certificate_is_heard_once_even_while_the_runner_retries():
    rec = {"domain": "tienda.es", "status": "dns_ok", "dns_ok_at": 0, "requested_at": 0, "done": {}}
    assert any("HTTPS still does not answer" in a for a in domain._alerts("ord_1", rec, domain.NO_CERT_SECONDS + 1))
    rec["status"] = "adding"
    assert domain._alerts("ord_1", rec, domain.NO_CERT_SECONDS + 600) == []


def test_a_reminder_is_marked_before_it_is_sent_so_a_crash_never_repeats_it(client, dns, monkeypatch):
    dns["a"]["tienda.es"] = [OTHER_IP]
    _requested(client)
    start = _records()["ord_1"]["requested_at"]
    sent = []
    from tools import maintenance_mail

    def send_then_crash(to, subject, body, **kw):
        sent.append(subject)
        raise RuntimeError("SMTP connection dropped after DATA")
    monkeypatch.setattr(maintenance_mail, "send", send_then_crash)
    _sweep(start + 3 * DAY)
    _sweep(start + 3 * DAY + 600)
    assert len(sent) == 1 and _records()["ord_1"]["reminded"] == [3]


def test_the_cloudflare_credentials_are_read_without_a_profile_scope(monkeypatch):
    """The domain step runs in no profile's secret scope: under multiplex get_env_value raises
    there (canary 2026-12-16), so the service's own token comes from the process env."""
    from hermes_cli import config

    monkeypatch.setenv(domain.CF_TOKEN_ENV, "cf-token-test")
    monkeypatch.setenv(domain.CF_ACCOUNT_ENV, "cf-account-test")
    monkeypatch.setattr(config, "get_env_value", lambda key: (_ for _ in ()).throw(AssertionError(key)))
    assert domain._cf_credentials() == ("cf-token-test", "cf-account-test")
