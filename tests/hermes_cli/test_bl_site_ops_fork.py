"""Pool restock through the host runner: Hermes decides, the runner acts, a report registers.

The runner holds the Coolify token, so Hermes must accept from it only what it asked for: one
create task at a time below the target and the cap, an instance only from a report on that task
at a pool-shaped address, and nothing at all without its own secret. The CEO hears problems once.
"""
import asyncio
import hashlib
import hmac
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops as ops

SECRET = "runner-secret-test"
SITE = "https://s-ab12cd.sites.biglobster.top"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(ops.SECRET_ENV_VAR, SECRET)
    return tmp_path


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(ops.router)
    return TestClient(app)


def _signed(body: dict, secret=SECRET):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return {"content": raw, "headers": {"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"}}


def _pool(*statuses):
    rental._save_state(rental.INSTANCES_FILENAME, {"instances": [
        {"site_url": f"https://s-{i:06d}.sites.biglobster.top", "status": s} for i, s in enumerate(statuses)]})


def _instances():
    return rental._load_state(rental.INSTANCES_FILENAME)["instances"]


def _pending(client):
    return client.post("/api/bl/ops/pending", **_signed({"runner": "netcup"}))


def test_nothing_is_answered_without_the_runners_own_secret(client, home, monkeypatch):
    assert client.post("/api/bl/ops/pending", content=b"{}").status_code == 401
    assert client.post("/api/bl/ops/pending", **_signed({}, secret="webhook-secret")).status_code == 401
    assert client.post("/api/bl/ops/result", **_signed({"id": "x", "ok": True, "site_url": SITE},
                                                        secret="other")).status_code == 401
    monkeypatch.delenv(ops.SECRET_ENV_VAR)
    assert client.post("/api/bl/ops/pending", **_signed({})).status_code == 401


def test_one_create_task_at_a_time_below_the_target(client, home):
    _pool("free", "claimed")
    [task] = _pending(client).json()["tasks"]
    assert task["type"] == "create_instance"
    assert _pending(client).json()["tasks"] == []  # still running: never a second one


def test_no_task_at_the_target_or_at_the_cap(client, home):
    _pool("free", "free", "free")
    assert _pending(client).json()["tasks"] == []
    _pool(*(["claimed"] * 9 + ["free"]))
    assert _pending(client).json()["tasks"] == []


def test_a_report_on_the_task_registers_one_free_instance(client, home):
    _pool("claimed")
    [task] = _pending(client).json()["tasks"]
    report = {"id": task["id"], "ok": True, "site_url": SITE + "/", "coolify_uuid": "abc"}
    assert client.post("/api/bl/ops/result", **_signed(report)).json()["status"] == "recorded"
    added = _instances()[-1]
    assert added["site_url"] == SITE and added["status"] == "free" and added["coolify_uuid"] == "abc"
    assert client.post("/api/bl/ops/result", **_signed(report)).status_code == 409  # replayed
    assert len(_instances()) == 2


def test_a_report_on_another_task_or_address_registers_nothing(client, home):
    _pool("claimed")
    [task] = _pending(client).json()["tasks"]
    assert client.post("/api/bl/ops/result", **_signed({"id": "create-0-x", "ok": True, "site_url": SITE})).status_code == 409
    assert client.post("/api/bl/ops/result", **_signed({"id": task["id"], "ok": True,
                                                          "site_url": "https://evil.example"})).json()["status"] == "recorded"
    assert len(_instances()) == 1
    assert rental._load_state(ops.OPS_FILENAME)["failures"] == 1


def test_a_task_never_reported_fails_after_30_minutes_and_restock_tries_again(client, home, monkeypatch):
    _pool()
    [first] = _pending(client).json()["tasks"]
    later = time.time() + ops.TASK_TIMEOUT_SECONDS + 60
    monkeypatch.setattr(ops.time, "time", lambda: later)
    [second] = _pending(client).json()["tasks"]
    assert second["id"] != first["id"] and rental._load_state(ops.OPS_FILENAME)["failures"] == 1


def test_the_ceo_hears_each_problem_once_and_again_only_after_it_clears(home):
    now = int(time.time())
    _pool()
    rental._save_state(ops.OPS_FILENAME, {"runner_seen_at": now - 3600, "failures": 2,
                                          "task": {"status": "failed", "error": "deploy timed out", "coolify_uuid": "u1"}})
    first = asyncio.run(ops.alerts(now))
    assert any("no check-in" in a for a in first) and any("failed 2 times" in a and "u1" in a for a in first)
    assert not any("empty for over an hour" in a for a in first)  # empty just now
    later = asyncio.run(ops.alerts(now + 3700))
    assert [a for a in later if "empty for over an hour" in a] and not any("no check-in" in a for a in later)
    _pool("free")
    assert asyncio.run(ops.alerts(now + 3800)) == []


def test_the_cap_alert_and_silence_while_unconfigured(home, monkeypatch):
    now = int(time.time())
    _pool(*(["claimed"] * 10))
    rental._save_state(ops.OPS_FILENAME, {"runner_seen_at": now})
    assert any("cap of 10" in a for a in asyncio.run(ops.alerts(now)))
    monkeypatch.delenv(ops.SECRET_ENV_VAR)
    assert asyncio.run(ops.alerts(now + 7200)) == []


def _queue(task_type, params, now=None):
    state = rental._load_state(ops.OPS_FILENAME)
    task_id = ops.queue_task(state, task_type, params, now or int(time.time()))
    rental._save_state(ops.OPS_FILENAME, state)
    return task_id


def test_a_queued_task_goes_before_restock_and_its_secret_is_not_kept(client, home):
    _pool()  # the pool is short: restock would be due
    task_id = _queue("set_turnstile", {"site_url": SITE, "site_key": "0x4AAAAAAnew", "secret": "widget-secret"})
    [task] = _pending(client).json()["tasks"]
    assert (task["id"], task["type"], task["secret"]) == (task_id, "set_turnstile", "widget-secret")
    assert "widget-secret" not in (home / ops.OPS_FILENAME).read_text()
    assert ops.task_outcome(rental._load_state(ops.OPS_FILENAME), task_id)["status"] == "running"
    assert _pending(client).json()["tasks"] == []  # one task at a time
    assert client.post("/api/bl/ops/result", **_signed({"id": task_id, "ok": False, "error": "boom"})).status_code == 200
    state = rental._load_state(ops.OPS_FILENAME)
    assert ops.task_outcome(state, task_id).items() >= {"status": "failed", "error": "boom"}.items()
    assert state.get("failures", 0) == 0 and _instances() == []  # not a restock failure, no instance
    assert _pending(client).json()["tasks"][0]["type"] == "create_instance"  # restock resumes


def test_a_queued_task_never_reported_fails_for_its_owner_and_not_as_restock(client, home):
    task_id = _queue("add_domain", {"site_url": SITE, "domain": "tienda.es", "www": True})
    _pool("free", "free", "free")
    _pending(client)
    state = rental._load_state(ops.OPS_FILENAME)
    state["task"]["handed_at"] -= ops.TASK_TIMEOUT_SECONDS + 1
    rental._save_state(ops.OPS_FILENAME, state)
    _pending(client)
    state = rental._load_state(ops.OPS_FILENAME)
    assert ops.task_outcome(state, task_id)["status"] == "failed" and state.get("failures", 0) == 0
    assert ops.task_outcome(state, "add_domain-0-unknown") is None
    with pytest.raises(ValueError):
        ops.queue_task(state, "create_instance", {}, 0)


CHAT = {"order_id": "ord_1", "company_name": "Tienda", "customer_email": "ana@tienda.es", "site_url": SITE,
        "bot_webhook_url": "https://wa.biglobster.top/webhook?secret=" + "w" * 43}
BOT_TOKEN = "botTokenAbc123xyz789"
CHAT_REPORT = {"ok": True, "account_id": "7", "inbox_id": "12", "website_token": "WebTok123abc",
               "base_url": "https://chat.biglobster.top", "agent_bot_token": BOT_TOKEN}


def _run_chat(client, report):
    task_id = _queue("create_chat_inbox", CHAT)
    [task] = _pending(client).json()["tasks"]
    assert task["bot_webhook_url"] == CHAT["bot_webhook_url"]  # the runner gets it once
    assert client.post("/api/bl/ops/result", **_signed({"id": task_id, **report})).status_code == 200
    return task_id


def test_a_chat_inbox_report_keeps_its_fields_and_its_token_apart(client, home):
    task_id = _run_chat(client, CHAT_REPORT)
    state = rental._load_state(ops.OPS_FILENAME)
    outcome = ops.task_outcome(state, task_id)
    assert outcome["status"] == "done" and outcome["account_id"] == "7" and outcome["website_token"] == "WebTok123abc"
    assert BOT_TOKEN not in json.dumps(outcome) and ops.task_secret(state, task_id) == BOT_TOKEN
    assert "w" * 43 not in json.dumps(state["finished"]) + json.dumps(state["task"])  # the webhook secret left with the queue
    assert BOT_TOKEN not in json.dumps(ops.status())  # /estado
    ops.drop_task_secret(state, task_id)
    assert ops.task_secret(state, task_id) is None


@pytest.mark.parametrize("missing", ["agent_bot_token", "website_token", "base_url"])
def test_a_chat_inbox_report_without_a_field_or_with_a_bad_one_fails(client, home, missing):
    task_id = _run_chat(client, {**CHAT_REPORT, missing: "not ok!"})
    state = rental._load_state(ops.OPS_FILENAME)
    assert ops.task_outcome(state, task_id).items() >= {
        "status": "failed", "error": "the report lacked a field this task returns"}.items()
    assert BOT_TOKEN not in json.dumps(state["finished"])


def test_a_finished_tasks_secret_leaves_with_it(client, home):
    task_id = _run_chat(client, CHAT_REPORT)
    state = rental._load_state(ops.OPS_FILENAME)
    for i in range(ops.FINISHED_KEPT + 1):  # newer finished tasks push it out
        ops._keep_finished(state, {"id": f"x{i}", "type": "add_domain", "done_at": int(time.time()) + 10 + i})
    assert task_id not in state["finished"] and ops.task_secret(state, task_id) is None
