"""A customer who cancels: agents off at once, nothing deleted until the owner confirms it.

The cron store, the state files and the profile folder are real, under a temp home; the host runner
is played by marking its queued tasks done.
"""
import asyncio
import hashlib
import hmac
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_offboarding as off
from hermes_cli import bl_offboarding_page as page
from hermes_cli import bl_purge, bl_site_ops
from hermes_cli import bl_rental_webhook as rental

SECRET = "whsec-test"
NOW = 1_800_000_000
DAY = 86400
SITE, OTHER = "https://s-abc123.sites.biglobster.top", "https://s-zzz999.sites.biglobster.top"
SAME = {"Sec-Fetch-Site": "same-origin"}


def _write(home, name, data):
    (home / name).write_text(json.dumps(data), encoding="utf-8")


def _read(home, name):
    return json.loads((home / name).read_text(encoding="utf-8"))


def _job(profile, name):
    from cron.jobs import create_job
    with off._store(profile):
        return create_job(prompt="x", schedule="every 1h", name=name)["id"]


def _enabled(profile):
    from cron.jobs import list_jobs
    with off._store(profile):
        return sorted(j["name"] for j in list_jobs() if j.get("enabled", True))


@pytest.fixture(autouse=True)
def told(monkeypatch):
    sent = []
    monkeypatch.setattr(rental, "_notify_ceo", sent.append)
    return sent


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(rental.SECRET_ENV_VAR, SECRET)
    for profile, site in (("bl-ana", SITE), ("bl-leo", OTHER)):
        folder = tmp_path / "profiles" / profile
        folder.mkdir(parents=True)
        (folder / ".env").write_text(f"BL_SITE_URL={site}\n", encoding="utf-8")
        (folder / "config.yaml").write_text("{}\n", encoding="utf-8")
        (tmp_path / "bl-site-backups" / profile).mkdir(parents=True)
    _write(tmp_path, "bl_rental_orders.json", {
        "cs_ana": {"status": "provisioned", "result": {"profile": "bl-ana", "site_url": SITE}},
        "cs_leo": {"status": "provisioned", "result": {"profile": "bl-leo", "site_url": OTHER}}})
    _write(tmp_path, "bl_order_notices.json", {"orders": {
        "cs_ana": {"client_name": "Ana <b>", "received_at": NOW}, "cs_leo": {"client_name": "Leo"},
        "cs_paid": {"client_name": "Eva", "received_at": NOW}}})
    _write(tmp_path, "bl_chat_setup.json", {"chats": {"cs_ana": {"account_id": 7}, "cs_leo": {"account_id": 8}}})
    _write(tmp_path, "bl_voice_setup.json", {"voices": {"cs_ana": {"account_id": 7, "workflow_id": 3}}})
    _write(tmp_path, "bl_chat_registry.json", {"entries": {
        "7": {"profile": "bl-ana", "entry": {"enabled": True}}, "8": {"profile": "bl-leo", "entry": {"enabled": True}}}})
    _write(tmp_path, "bl_site_instances.json", {"instances": [
        {"site_url": SITE, "status": "claimed", "order_id": "cs_ana", "coolify_uuid": "app1"},
        {"site_url": OTHER, "status": "claimed", "order_id": "cs_leo", "coolify_uuid": "app2"}]})
    (tmp_path / "tenant_profiles").write_text("bl-ana\nbl-leo\n", encoding="utf-8")
    return tmp_path


def _go(coroutine):
    return asyncio.run(coroutine)


def _runner(home, ok=True, only=None):
    """The host runner takes every queued task; the types it did."""
    ops = _read(home, bl_site_ops.OPS_FILENAME)
    done = []
    for task in list(ops.get("queue") or []):
        if only and task["type"] not in only:
            continue
        ops["queue"].remove(task)
        ops.setdefault("finished", {})[task["id"]] = {"id": task["id"], "status": "done" if ok else "failed", "error": "boom"}
        done.append((task["type"], task["params"]))
    _write(home, bl_site_ops.OPS_FILENAME, ops)
    return done


def _cancel_and_confirm(home):
    _go(off.cancelled("cs_ana", NOW))
    _runner(home)
    _go(off.confirm("bl-ana", "bl-ana", NOW + 30 * DAY))


# ── cancelling ──────────────────────────────────────────────────────────────

def test_a_cancellation_switches_everything_off_and_deletes_nothing(home, told):
    _job("bl-ana", "seo")
    _job("bl-leo", "seo")
    assert _go(off.cancelled("cs_ana", NOW)) == {"status": "scheduled", "profile": "bl-ana", "delete_at": NOW + 30 * DAY}
    assert _enabled("bl-ana") == [] and _enabled("bl-leo") == ["seo"]
    entries = _read(home, "bl_chat_registry.json")["entries"]
    assert entries["7"]["entry"]["enabled"] is False and entries["8"]["entry"]["enabled"] is True
    assert _runner(home) == [("switch_voice", {"workflow_id": "3", "order_id": "cs_ana", "active": False})]
    assert (home / "profiles" / "bl-ana").is_dir() and "cs_ana" in _read(home, "bl_rental_orders.json")
    assert len(told) == 1 and "1 agente apagado" in told[0]
    assert _go(off.cancelled("cs_ana", NOW + 5)) == {"status": "known"} and len(told) == 1  # Stripe repeats itself


def test_undo_resumes_only_what_it_paused(home):
    from cron.jobs import pause_job
    _job("bl-ana", "seo")
    by_hand = _job("bl-ana", "paused-by-hand")
    with off._store("bl-ana"):
        pause_job(by_hand, "the owner did it")
    _go(off.cancelled("cs_ana", NOW))
    _go(off.undo("bl-ana", now=NOW + DAY))
    assert _enabled("bl-ana") == ["seo"] and off.load()["cases"] == {}
    assert _read(home, "bl_chat_registry.json")["entries"]["7"]["entry"]["enabled"] is True
    assert _runner(home)[-1][1]["active"] is True


def test_a_customer_with_another_order_only_loses_the_cancelled_one(home, told):
    seo, _shop = _job("bl-ana", "seo"), _job("bl-ana", "shop")
    orders = _read(home, "bl_rental_orders.json")
    orders["cs_ana"]["result"]["jobs"] = [{"job_id": seo}]
    orders["cs_ana2"] = {"status": "existing_profile", "profile": "bl-ana"}
    _write(home, "bl_rental_orders.json", orders)
    assert _go(off.cancelled("cs_ana", NOW))["status"] == "partial"
    assert _enabled("bl-ana") == ["shop"] and off.load()["cases"] == {}
    assert "a mano" in told[0]  # the chat and the phone are shared
    assert _go(off.cancelled("cs_ana2", NOW))["status"] == "scheduled" and _enabled("bl-ana") == []


def test_an_order_nobody_connected_and_one_nobody_knows(home):
    assert _go(off.cancelled("cs_paid", NOW))["status"] == "unconnected"
    assert _read(home, "bl_order_notices.json")["orders"]["cs_paid"]["alerted_at"] == NOW  # no more reminders
    assert _go(off.cancelled("cs_nobody", NOW)) == {"status": "unknown"}


def test_connecting_after_cancelling_is_switched_off_by_the_sweep(home):
    _go(off.cancelled("cs_paid", NOW))
    orders = _read(home, "bl_rental_orders.json")
    orders["cs_paid"] = {"status": "provisioned", "result": {"profile": "bl-eva", "site_url": "https://eva.example"}}
    _write(home, "bl_rental_orders.json", orders)
    (home / "profiles" / "bl-eva").mkdir()
    _job("bl-eva", "seo")
    _go(off.sweep(NOW + 600))
    assert _enabled("bl-eva") == [] and list(off.load()["cases"]) == ["bl-eva"]


@pytest.mark.parametrize("profile, site", [("default", SITE), ("bl-canario", bl_site_ops.REFERENCE_URL)])
def test_a_profile_that_is_not_a_customer_is_never_started(home, profile, site):
    (home / "profiles" / profile).mkdir()
    (home / "profiles" / profile / ".env").write_text(f"BL_SITE_URL={site}\n")
    with pytest.raises(bl_purge.Refused):
        _go(off.start(profile, by="owner", now=NOW))
    assert off.load()["cases"] == {}


# ── the thirty days ─────────────────────────────────────────────────────────

def test_the_owner_is_asked_once_on_the_day_and_nothing_goes_by_itself(home):
    _go(off.cancelled("cs_ana", NOW))
    _runner(home)
    assert _go(off.sweep(NOW + 29 * DAY)) == []
    asked = _go(off.sweep(NOW + 30 * DAY))
    assert len(asked) == 1 and "/bajas" in asked[0]
    assert _go(off.sweep(NOW + 90 * DAY)) == [] and (home / "profiles" / "bl-ana").is_dir()
    assert _runner(home) == []


def test_a_receptionist_that_cannot_be_switched_off_is_reported(home):
    _go(off.cancelled("cs_ana", NOW))
    alerts = []
    for n in range(off.MAX_ATTEMPTS + 1):
        _runner(home, ok=False)
        alerts += _go(off.sweep(NOW + 600 * (n + 1)))
    assert len(alerts) == 1 and "sigue contestando" in alerts[0]


def test_a_customer_who_came_back_is_not_deleted(home):
    _go(off.cancelled("cs_ana", NOW))
    orders = _read(home, "bl_rental_orders.json")
    orders["cs_new"] = {"status": "existing_profile", "profile": "bl-ana"}
    _write(home, "bl_rental_orders.json", orders)
    assert "ha vuelto" in _go(off.sweep(NOW + 30 * DAY))[0]
    with pytest.raises(off.NotNow, match="ha vuelto"):
        _go(off.confirm("bl-ana", "bl-ana", NOW + 31 * DAY))


# ── deleting ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("typed, when", [("", 30 * DAY), ("bl-leo", 30 * DAY), ("BL-ANA", 30 * DAY), ("bl-ana", 60)])
def test_confirming_takes_the_exact_name_and_a_settled_profile(home, typed, when):
    _go(off.cancelled("cs_ana", NOW))
    with pytest.raises(off.NotNow):
        _go(off.confirm("bl-ana", typed, NOW + when))
    assert off.load()["cases"]["bl-ana"]["status"] == "grace"


def test_a_confirmed_deletion_takes_that_customer_only_and_leaves_one_line(home):
    _job("bl-ana", "seo")
    _cancel_and_confirm(home)
    assert _go(off.work("bl-ana", NOW + 30 * DAY)) == []
    assert not (home / "profiles" / "bl-ana").exists() and not (home / "bl-site-backups" / "bl-ana").exists()
    assert (home / "profiles" / "bl-leo").is_dir() and (home / "bl-site-backups" / "bl-leo").is_dir()
    assert _runner(home) == [
        ("delete_site", {"site_url": SITE, "coolify_uuid": "app1"}),
        ("delete_chat_account", {"account_id": "7", "order_id": "cs_ana"}),
        ("delete_voice", {"workflow_id": "3", "order_id": "cs_ana", "profile": "bl-ana"})]
    assert "borrados" in _go(off.sweep(NOW + 30 * DAY + 600))[0]
    state = off.load()
    assert state["cases"] == {} and [e["key"] for e in state["log"]] == ["bl-ana"]
    assert "Ana" not in json.dumps(state)
    assert list(_read(home, "bl_rental_orders.json")) == ["cs_leo"]
    assert [i["site_url"] for i in _read(home, "bl_site_instances.json")["instances"]] == [OTHER]
    assert (home / "tenant_profiles").read_text() == "bl-leo\n"


def test_a_runner_task_that_keeps_failing_is_told_once_and_can_be_retried(home):
    _cancel_and_confirm(home)
    alerts = _go(off.work("bl-ana", NOW + 30 * DAY))
    for n in range(off.MAX_ATTEMPTS):
        _runner(home, only=("delete_chat_account", "delete_voice"))
        _runner(home, ok=False)
        alerts += _go(off.sweep(NOW + 30 * DAY + 600 * (n + 1)))
    assert len(alerts) == 1 and "delete_site: boom" in alerts[0]
    _go(off.confirm("bl-ana", "bl-ana", NOW + 31 * DAY))
    _go(off.work("bl-ana", NOW + 31 * DAY))
    assert [kind for kind, _p in _runner(home)] == ["delete_site"]
    assert "borrados" in _go(off.work("bl-ana", NOW + 31 * DAY + 600))[0]


def test_a_failure_inside_hermes_is_retried_and_never_closes_the_case(home, monkeypatch):
    _cancel_and_confirm(home)
    real, calls = bl_purge.apply, []

    async def broken(target, reason):
        calls.append(1)
        raise OSError("disk")
    monkeypatch.setattr(bl_purge, "apply", broken)
    assert _go(off.work("bl-ana", NOW + 30 * DAY)) == []
    _runner(home)
    assert _go(off.sweep(NOW + 30 * DAY + 600)) == [] and "bl-ana" in off.load()["cases"]
    monkeypatch.setattr(bl_purge, "apply", real)
    assert "borrados" in _go(off.sweep(NOW + 30 * DAY + 1200))[0] and len(calls) == 2


def test_an_unreadable_state_file_stops_everything(home):
    (home / off.FILENAME).write_text("{broken")
    with pytest.raises(RuntimeError):
        off.load()


# ── the shop's notice and the page ──────────────────────────────────────────

@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(off.router)
    app.include_router(page.router)
    return TestClient(app, follow_redirects=False)


def _notice(client, body, secret=SECRET, age=0):
    raw, stamp = json.dumps(body).encode(), str(int(time.time()) - age)
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return client.post("/api/bl/order/cancelled", content=raw,
                       headers={"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"})


def test_the_notice_must_be_signed_and_recent(client, monkeypatch):
    assert _notice(client, {"order_id": "cs_ana"}, secret="other").status_code == 401
    assert _notice(client, {"order_id": "cs_ana"}, age=4000).status_code == 401
    assert _notice(client, {"order_id": "../x"}).status_code == 400
    assert _notice(client, ["cs_ana"]).status_code == 400
    assert off.load()["cases"] == {}
    assert _notice(client, {"order_id": "cs_ana"}).json()["status"] == "scheduled"
    monkeypatch.delenv(rental.SECRET_ENV_VAR)
    assert _notice(client, {"order_id": "cs_leo"}).status_code == 401


def test_the_page_escapes_and_changes_nothing_on_get(client, home):
    _go(off.cancelled("cs_ana", NOW))
    before = {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()}
    text = client.get("/bajas").text
    assert "Ana &lt;b&gt;" in text and "Ana <b>" not in text and "Descargar" not in text
    for path in ("iniciar", "deshacer", "borrar"):
        assert client.get(f"/bajas/{path}").status_code == 405
    assert {p.name: p.read_bytes() for p in home.iterdir() if p.is_file()} == before


@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}])
def test_a_form_from_elsewhere_does_nothing(client, headers):
    _go(off.cancelled("cs_ana", NOW))
    for path, form in (("borrar", {"baja": "bl-ana", "confirmo": "bl-ana"}), ("deshacer", {"baja": "bl-ana"}),
                       ("iniciar", {"perfil": "bl-leo", "seguro": "si"})):
        assert client.post(f"/bajas/{path}", data=form, headers=headers).status_code == 403
    assert list(off.load()["cases"]) == ["bl-ana"] and off.load()["cases"]["bl-ana"]["status"] == "grace"


def test_the_whole_way_from_the_page(client, home):
    assert client.post("/bajas/iniciar", data={"perfil": "bl-ana"}, headers=SAME).status_code == 400
    assert client.post("/bajas/iniciar", data={"perfil": "default", "seguro": "si"}, headers=SAME).status_code == 400
    assert client.post("/bajas/iniciar", data={"perfil": "bl-ana", "seguro": "si"}, headers=SAME).status_code == 303
    assert client.post("/bajas/borrar", data={"baja": "bl-ana", "confirmo": "bl-ana"}, headers=SAME).status_code == 409
    state = off.load()
    state["cases"]["bl-ana"]["started_at"] -= off.SETTLE_SECONDS
    _write(home, off.FILENAME, state)
    assert client.post("/bajas/borrar", data={"baja": "bl-ana", "confirmo": "si"}, headers=SAME).status_code == 409
    assert (home / "profiles" / "bl-ana").is_dir()
    assert client.post("/bajas/borrar", data={"baja": "bl-ana", "confirmo": "bl-ana"}, headers=SAME).status_code == 303
    assert not (home / "profiles" / "bl-ana").exists()
    assert client.post("/bajas/deshacer", data={"baja": "bl-ana"}, headers=SAME).status_code == 409


def test_a_deletion_confirmed_in_the_webapp_is_left_to_the_dashboards_sweep(client, home):
    client.app.state.ui_surface = "webapp"  # served by the gateway: another process than the sweep's
    _go(off.start("bl-ana", by="owner", now=int(time.time()) - off.SETTLE_SECONDS))
    assert client.post("/bajas/borrar", data={"baja": "bl-ana", "confirmo": "bl-ana"}, headers=SAME).status_code == 303
    assert (home / "profiles" / "bl-ana").is_dir()
    assert off.load()["cases"]["bl-ana"]["status"] == "deleting"
    _go(off.sweep(int(time.time())))
    assert not (home / "profiles" / "bl-ana").exists()


def test_the_copy_offered_is_that_customers_newest(client, home):
    assert client.get("/bajas/copia", params={"baja": "bl-leo"}).status_code == 404  # not leaving
    for day in ("20261201", "20261222"):
        (home / "bl-site-backups" / "bl-ana" / f"bl-site-backup-{day}-030000.tar.gz").write_bytes(day.encode())
    _go(off.cancelled("cs_ana", NOW))
    answer = client.get("/bajas/copia", params={"baja": "bl-ana"})
    assert answer.status_code == 200 and answer.content == b"20261222"
    assert client.get("/bajas/copia", params={"baja": "../bl-leo"}).status_code == 404


def test_the_page_needs_the_panels_login_and_the_notice_does_not():
    from hermes_cli.dashboard_auth.public_paths import PUBLIC_API_PATHS
    assert "/api/bl/order/cancelled" in PUBLIC_API_PATHS
    assert not [p for p in PUBLIC_API_PATHS if p.startswith(page.PATH)]
