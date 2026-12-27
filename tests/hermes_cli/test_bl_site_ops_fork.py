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


VOICE_NUMBER = {"workflow_id": "5", "number": "+34986123456", "profile": "bl-tienda", "label": "Tienda"}
SIP_PASSWORD = "Pw" + "x9" * 15
VOICE_REPORT = {"ok": True, "phone_number_id": "9", "sip_user": "ali3fk29dm4x", "sip_password": SIP_PASSWORD}


def _run_voice_number(client, report):
    task_id = _queue("set_voice_number", VOICE_NUMBER)
    [task] = _pending(client).json()["tasks"]
    assert task["profile"] == "bl-tienda"
    assert client.post("/api/bl/ops/result", **_signed({"id": task_id, **report})).status_code == 200
    return task_id


def test_a_set_voice_number_report_keeps_the_sip_password_in_secrets_not_on_the_task(client, home):
    task_id = _run_voice_number(client, VOICE_REPORT)
    state = rental._load_state(ops.OPS_FILENAME)
    outcome = ops.task_outcome(state, task_id)
    assert outcome["status"] == "done" and outcome["sip_user"] == "ali3fk29dm4x" and outcome["phone_number_id"] == "9"
    assert SIP_PASSWORD not in json.dumps(outcome) and ops.task_secret(state, task_id) == SIP_PASSWORD
    assert SIP_PASSWORD not in json.dumps(state["task"]) + json.dumps(ops.status())
    ops.drop_task_secret(state, task_id)
    assert ops.task_secret(state, task_id) is None


@pytest.mark.parametrize("change", [{"sip_password": None}, {"sip_password": "short"}, {"sip_user": "bob3fk29dm4x"},
                                    {"sip_user": None}, {"phone_number_id": "0"}])
def test_a_set_voice_number_report_without_a_valid_user_password_or_id_fails(client, home, change):
    report = {k: v for k, v in {**VOICE_REPORT, **change}.items() if v is not None}
    task_id = _run_voice_number(client, report)
    state = rental._load_state(ops.OPS_FILENAME)
    assert ops.task_outcome(state, task_id)["status"] == "failed"
    assert SIP_PASSWORD not in json.dumps(state["finished"]) + json.dumps(state["task"])


def test_a_failed_set_voice_number_report_keeps_no_secret(client, home):
    task_id = _run_voice_number(client, {**VOICE_REPORT, "sip_user": "bob3fk29dm4x"})
    assert ops.task_secret(rental._load_state(ops.OPS_FILENAME), task_id) is None


# ── the free pool follows a release that passed on the reference ──────────
OLD, NEW = "a" * 40, "b" * 40
VERSIONS = {"main": "1.39.0", OLD: "1.38.1", NEW: "1.39.0"}


@pytest.fixture
def release(home, monkeypatch):
    """main is 1.39.0; the reference runs it and is set up; pool apps s-000000.. run ``commits``."""
    monkeypatch.setattr(ops, "_package_version", lambda ref: VERSIONS.get(ref))
    setup = {"configured": True, "company_name": "Ondina"}
    monkeypatch.setattr(rental, "_setup_status", lambda url: setup if url == ops.REFERENCE_URL else None)

    def snapshot(*commits, reference=NEW, reference_status="finished", generated=None):
        apps = [{"name": ops.REFERENCE_APP, "deployed_commit": reference, "last_status": reference_status}]
        apps += [{"name": f"s-{i:06d}", "deployed_commit": c, "last_status": "finished"} for i, c in enumerate(commits)]
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(generated or time.time()))
        rental._save_state(ops.SNAPSHOT_FILENAME, {"generated_at": stamp, "apps": apps})
    return setup, snapshot


def _sweep(now=None):
    return asyncio.run(ops.redeploy_sweep(now or int(time.time())))


def _queued():
    return [t for t in rental._load_state(ops.OPS_FILENAME).get("queue") or [] if t["type"] == "redeploy_app"]


def test_an_outdated_free_instance_is_redeployed_once_and_no_order_can_claim_it(client, release):
    _setup, snapshot = release
    _pool("free", "free", "claimed", "broken")
    snapshot(OLD, NEW, OLD, OLD)
    assert _sweep() == []
    [task] = _queued()  # only the free one on 1.38.1: never a customer's, never a broken one
    assert task["params"] == {"site_url": "https://s-000000.sites.biglobster.top", "version": "1.39.0"}
    entry = _instances()[0]
    assert (entry["status"], entry["redeploy_version"], entry["redeploy_task"]) == ("updating", "1.39.0", task["id"])
    assert rental._claim_instance("ord_1") == "https://s-000001.sites.biglobster.top"
    assert rental._claim_instance("ord_2") is None  # the one being rebuilt is not handed out
    _sweep()
    assert len(_queued()) == 1  # once per version
    handed = _pending(client).json()["tasks"]
    assert [(t["type"], t["site_url"], t["version"]) for t in handed] == [
        ("redeploy_app", "https://s-000000.sites.biglobster.top", "1.39.0")]


@pytest.mark.parametrize("gate", ["reference_old", "reference_deploying", "reference_not_set_up",
                                  "reference_down", "main_unreadable", "snapshot_stale", "snapshot_missing"])
def test_nothing_is_redeployed_until_the_reference_passed(release, monkeypatch, gate):
    setup, snapshot = release
    _pool("free")
    snapshot(OLD, reference=OLD if gate == "reference_old" else NEW,
             reference_status="in_progress" if gate == "reference_deploying" else "finished",
             generated=time.time() - 7200 if gate == "snapshot_stale" else None)
    if gate == "reference_not_set_up":
        setup["configured"] = False
    if gate == "reference_down":
        monkeypatch.setattr(rental, "_setup_status", lambda url: None)
    if gate == "main_unreadable":
        monkeypatch.setattr(ops, "_package_version", lambda ref: None if ref == "main" else VERSIONS.get(ref))
    if gate == "snapshot_missing":
        (rental._hermes_home() / ops.SNAPSHOT_FILENAME).unlink()
    assert _sweep() == [] and _queued() == [] and _instances()[0]["status"] == "free"


def test_an_instance_whose_version_cannot_be_read_is_left_alone(release, monkeypatch):
    _setup, snapshot = release
    _pool("free", "free")
    snapshot("c" * 40, "not-a-commit")
    _sweep()
    assert _queued() == [] and [e["status"] for e in _instances()] == ["free", "free"]


def _redeploy_one(client, release, report):
    _setup, snapshot = release
    _pool("free")
    snapshot(OLD)
    _sweep()
    [task] = _pending(client).json()["tasks"]
    if report is not None:
        assert client.post("/api/bl/ops/result", **_signed({"id": task["id"], **report})).status_code == 200
    return task


def test_a_finished_redeploy_puts_the_instance_back_in_the_pool_quietly(client, release):
    _redeploy_one(client, release, {"ok": True, "coolify_uuid": "app1"})
    assert _sweep() == []
    entry = _instances()[0]
    assert entry["status"] == "free" and entry["redeploy_version"] == "1.39.0" and "redeploy_task" not in entry
    _sweep()  # the snapshot still shows the old commit for a while: not sent again
    assert _queued() == []


def test_a_redeploy_that_changed_nothing_keeps_the_instance_free_on_its_version(client, release):
    _redeploy_one(client, release, {"ok": False, "untouched": True, "error": "main is no longer v1.39.0"})
    [alert] = _sweep()
    assert "not redeployed to v1.39.0" in alert and "main is no longer" in alert
    assert _instances()[0]["status"] == "free"
    assert _sweep() == [] and _queued() == []  # once per version: the next release tries again


def test_a_failed_or_lost_redeploy_takes_the_instance_out_of_the_pool(client, release):
    _redeploy_one(client, release, {"ok": False, "coolify_uuid": "app1", "error": "deployment d1: failed"})
    [alert] = _sweep()
    entry = _instances()[0]
    assert entry["status"] == "broken" and "deployment d1: failed" in entry["broken_reason"] and "broken" in alert
    assert _pending(client).json()["tasks"][0]["type"] == "create_instance"  # restock replaces it


def test_a_redeploy_never_reported_fails_after_30_minutes(client, release):
    _redeploy_one(client, release, None)
    assert _sweep() == []  # still running
    state = rental._load_state(ops.OPS_FILENAME)
    state["task"]["handed_at"] -= ops.TASK_TIMEOUT_SECONDS + 1
    rental._save_state(ops.OPS_FILENAME, state)
    [alert] = _sweep()
    assert _instances()[0]["status"] == "broken" and "no report within 30 minutes" in alert
    assert rental._load_state(ops.OPS_FILENAME).get("failures", 0) == 0  # not a restock failure


def test_instances_being_redeployed_count_as_free_for_restock(client, home):
    _pool("free", "updating", "updating")
    assert _pending(client).json()["tasks"] == []
    assert ops.status()["free"] == 3


def test_the_sweep_is_silent_while_unconfigured(release, monkeypatch):
    _setup, snapshot = release
    _pool("free")
    snapshot(OLD)
    monkeypatch.delenv(ops.SECRET_ENV_VAR)
    assert _sweep() == [] and _queued() == []


def test_one_instance_is_redeployed_at_a_time_so_the_rest_stay_claimable(client, release):
    _setup, snapshot = release
    _pool("free", "free")
    snapshot(OLD, OLD)
    _sweep()
    assert len(_queued()) == 1
    assert [e["status"] for e in _instances()] == ["updating", "free"]
    _sweep()
    assert len(_queued()) == 1  # the second waits
    [task] = _pending(client).json()["tasks"]
    client.post("/api/bl/ops/result", **_signed({"id": task["id"], "ok": True, "coolify_uuid": "app1"}))
    _sweep()  # the first comes back; the second goes
    assert [e["status"] for e in _instances()] == ["free", "updating"]
    assert _queued()[0]["params"]["site_url"] == "https://s-000001.sites.biglobster.top"


def test_a_snapshot_stamped_in_the_future_is_not_trusted(release):
    _setup, snapshot = release
    _pool("free")
    snapshot(OLD, generated=time.time() + 7200)
    assert _sweep() == [] and _queued() == []


# ── instances out of the pool leave the list ──────────────────────────────

GONE, UUID = "https://s-000000.sites.biglobster.top", "app0uuid"


def _cleanup(now=None):
    return asyncio.run(ops.cleanup_sweep(now or int(time.time())))


def _out_of_pool(status="retired", age=3600, **fields):
    rental._save_state(rental.INSTANCES_FILENAME, {"instances": [
        {"site_url": GONE, "status": status, f"{status}_at": int(time.time()) - age, **fields},
        {"site_url": SITE, "status": "free"}]})


def _apps(*apps, reference=True, generated=None):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(generated or time.time()))
    listed = [{"name": ops.REFERENCE_APP, "uuid": "ref"}] if reference else []
    rental._save_state(ops.SNAPSHOT_FILENAME, {"generated_at": stamp, "apps": [*listed, *apps]})


def _deletions():
    return [t for t in rental._load_state(ops.OPS_FILENAME).get("queue") or [] if t["type"] == "delete_site"]


@pytest.mark.parametrize("own_uuid", [UUID, ""])
def test_a_purged_rehearsals_app_is_deleted_and_its_entry_goes(client, home, own_uuid):
    _out_of_pool(delete_app=True, coolify_uuid=own_uuid)
    _apps({"name": "s-000000", "uuid": UUID})  # an entry without a uuid takes it from here
    assert _cleanup() == []
    [task] = _deletions()
    assert task["params"] == {"site_url": GONE, "coolify_uuid": UUID}
    _cleanup()
    assert len(_deletions()) == 1  # not queued twice
    [handed] = _pending(client).json()["tasks"]
    client.post("/api/bl/ops/result", **_signed({"id": handed["id"], "ok": True, "coolify_uuid": UUID}))
    assert _cleanup() == []
    assert [e["site_url"] for e in _instances()] == [SITE]


def test_a_failed_deletion_is_told_once_and_tried_again_later(client, home):
    _out_of_pool(delete_app=True, coolify_uuid=UUID)
    _apps({"name": "s-000000", "uuid": UUID})
    now = int(time.time())
    for round_ in range(2):
        _cleanup(now)
        [handed] = _pending(client).json()["tasks"]
        client.post("/api/bl/ops/result", **_signed({"id": handed["id"], "ok": False, "error": "Coolify said no"}))
        alerts = _cleanup(now)
        assert len(alerts) == (1 if round_ == 0 else 0)
        assert _cleanup(now) == [] and _deletions() == []  # waits
        now += ops.DELETE_RETRY_SECONDS
        _apps({"name": "s-000000", "uuid": UUID}, generated=now)
    assert _instances()[0]["status"] == "retired"


@pytest.mark.parametrize("status", ["broken", "retired"])
def test_an_entry_whose_app_was_deleted_by_hand_goes(home, status):
    _out_of_pool(status, coolify_uuid=UUID)
    _apps()
    assert _cleanup() == []
    assert [e["site_url"] for e in _instances()] == [SITE]


def test_an_entry_stays_while_its_app_may_still_exist(home):
    def kept():
        assert _cleanup() == [] and _deletions() == []
        return len(_instances()) == 2

    _out_of_pool("broken", coolify_uuid=UUID)
    assert kept()  # no snapshot
    _apps({"name": "s-000000", "uuid": UUID})
    assert kept()  # still there: a fault for a person, never deleted here
    _apps({"name": "renamed", "uuid": UUID})
    assert kept()
    _apps(reference=False)
    assert kept()  # a snapshot without the reference proves nothing
    _apps(generated=time.time() - ops.SNAPSHOT_MAX_AGE_SECONDS - 60)
    assert kept()
    _out_of_pool("broken", age=0)
    _apps(generated=time.time() - 300)
    assert kept()  # broken after the snapshot


def test_free_and_claimed_instances_are_never_cleaned_up(home):
    _pool("free", "claimed", "updating")
    _apps()  # none of their apps is listed
    assert _cleanup() == [] and _deletions() == []
    assert [e["status"] for e in _instances()] == ["free", "claimed", "updating"]
