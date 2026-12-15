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
    report = {"id": task["id"], "ok": True, "site_url": SITE + "/", "coolify_uuid": "abc", "version": "1.38.0"}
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
