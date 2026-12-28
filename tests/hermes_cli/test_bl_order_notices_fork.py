"""Paid orders before ``/conectar`` ends: the notice, the 10-minute sweep, reminders, alert, digest.

The CEO hears on Telegram, at once, a new order and a stuck or failing one; the 09:00 digest stays
in agent.log and a quiet sweep says nothing (2026-12-20).

Silence has to mean nothing needed a hand. These tests pin it: the shop's notice is checked like
the page's link and recorded once; the sweep is signed; a customer is reminded at 24 h and 72 h
and never after the order settled; the CEO hears an order open for 7 days (or with an expired
link) once, and the 09:00 Madrid digest only on a day with something in it.
"""
import asyncio
import hashlib
import hmac
import io
import json
import time
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import notices, order_link

SECRET = "whsec-test"
NOON = datetime(2026, 12, 15, 12, 0, tzinfo=notices.DIGEST_TZ).timestamp()
NINE = datetime(2026, 12, 16, 9, 5, tzinfo=notices.DIGEST_TZ).timestamp()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, SECRET)
    return tmp_path


@pytest.fixture(autouse=True)
def ceo(monkeypatch):
    sent = []
    monkeypatch.setattr(rental, "_notify_ceo", sent.append)
    return sent


@pytest.fixture
def client(home):
    app = FastAPI()
    app.include_router(notices.router)
    return TestClient(app)


@pytest.fixture
def mail(monkeypatch):
    sent = []

    def send(to, subject, body):
        sent.append((to, subject, body))
        return {"sent": True, "error": None, "detail": None}
    monkeypatch.setattr("tools.maintenance_mail.send", send)
    return sent


def _token(**overrides):
    payload = {"order_id": "cs_1", "slug": "bl-tienda-1a2b", "client_name": "Tienda", "agents": ["gap-hunter"],
               "exp": int(time.time()) + 14 * 86400, "email": "ana@tienda.example", "lang": "es", **overrides}
    return order_link.mint(payload, SECRET.encode())


def _state(home):
    return json.loads((home / notices.NOTICES_FILENAME).read_text())


def _seed(home, received_at, **fields):
    """A notice as ``record`` writes it, received at ``received_at``."""
    entry = {"received_at": int(received_at), "token": "tok", "client_name": "Tienda", "email": "ana@tienda.example",
             "lang": "es", "agents": ["gap-hunter"], "site_launch": False, "exp": int(received_at) + 14 * 86400,
             "reminded": [], **fields}
    rental._save_state(notices.NOTICES_FILENAME, {"orders": {"cs_1": entry}})


def _orders(**records):
    rental._save_state(rental.ORDERS_FILENAME, records)


def test_the_shops_notice_is_checked_like_the_link_and_recorded_once(client, home):
    token = _token()
    assert client.post("/api/bl/order/notify", json={"token": token}).json()["status"] == "recorded"
    assert client.post("/api/bl/order/notify", json={"token": token}).json()["status"] == "known"
    entry = _state(home)["orders"]["cs_1"]
    assert entry["email"] == "ana@tienda.example" and entry["token"] == token and entry["reminded"] == []
    assert client.post("/api/bl/order/notify", json={"token": token[:-2] + "xx"}).status_code == 401
    assert client.post("/api/bl/order/notify", json={"token": _token(exp=int(time.time()) - 1)}).status_code == 401
    assert client.post("/api/bl/order/notify", content=b"not json").status_code == 401


def test_a_new_order_sends_the_ceo_one_message_and_a_repeat_none(client, home, ceo):
    token = _token(agents=["gap-hunter", "content-updater"])
    client.post("/api/bl/order/notify", json={"token": token})
    client.post("/api/bl/order/notify", json={"token": token})
    assert len(ceo) == 1
    assert ceo[0].startswith("🔔 Pedido nuevo: Tienda")
    assert "gap-hunter, content-updater" in ceo[0] and "ana@tienda.example" in ceo[0] and "cs_1" in ceo[0]


def test_an_order_first_seen_on_its_link_is_announced_once_too(home, ceo):
    order = {"order_id": "cs_2", "client_name": "Bar", "agents": [], "site_launch": True,
             "exp": int(time.time()) + 86400, "email": "b@bar.example"}
    asyncio.run(notices.record(order, "tok", opened=True))
    asyncio.run(notices.record(order, "tok", opened=True))
    assert len(ceo) == 1 and "web" in ceo[0] and "no llegó" in ceo[0]


def _sweep_script():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "scripts" / "bl_order_sweep.py"
    spec = importlib.util.spec_from_file_location("bl_order_sweep", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


@pytest.mark.parametrize("moved, failure, asked", [
    (False, None, ["9119"]),  # the dashboard serves the customers: it sweeps
    (True, None, ["9120"]),  # ops/panel-switch.sh moved them to the gateway
    (True, ConnectionRefusedError(), ["9120", "9119"]),
    (False, ConnectionRefusedError(), ["9119", "9120"]),
    (True, TimeoutError(), ["9120"]),  # it may be sweeping: a second sweep would mail twice
])
def test_the_sweep_asks_whoever_serves_the_customers(home, monkeypatch, moved, failure, asked):
    script = _sweep_script()
    monkeypatch.setenv("BL_RENTAL_WEBHOOK_SECRET", SECRET)
    monkeypatch.delenv("HERMES_DASHBOARD_PORT", raising=False)
    if moved:
        (home / script.MARKER).touch()
    calls = []

    def urlopen(request, timeout):
        calls.append(request.full_url.split(":")[2].split("/")[0])
        if failure and len(calls) == 1:
            raise script.urllib.error.URLError(failure)
        return io.BytesIO(b"{}")
    monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)
    assert script.main() == 0 and calls == asked


def test_the_sweep_script_never_prints_so_the_job_never_posts(monkeypatch, capsys):
    script = _sweep_script()

    class Answer:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return self.body

    monkeypatch.setenv("BL_RENTAL_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(script.urllib.request, "urlopen", lambda *a, **k: Answer(
        json.dumps({"alerts": ["⚠️ something"], "digest": "📋 digest", "reminders_sent": 0}).encode()))
    assert script.main() == 0 and capsys.readouterr().out == ""

    def down(*a, **k):
        raise script.urllib.error.URLError("refused")
    monkeypatch.setattr(script.urllib.request, "urlopen", down)
    assert script.main() == 0 and capsys.readouterr().out == ""
    monkeypatch.delenv("BL_RENTAL_WEBHOOK_SECRET")
    assert script.main() == 0 and capsys.readouterr().out == ""


def test_without_the_secret_every_notice_is_refused(client, home, monkeypatch):
    token = _token()
    monkeypatch.delenv(order_link.SECRET_ENV_VAR)
    assert client.post("/api/bl/order/notify", json={"token": token}).status_code == 401


def _signed(body=b'{"action":"sweep"}', secret=SECRET, stamp=None):
    stamp = str(stamp or int(time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {"X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"}}


def test_the_sweep_answers_only_a_signed_call(client, home, mail):
    assert client.post("/api/bl/order/sweep", content=b"{}").status_code == 401
    assert client.post("/api/bl/order/sweep", **_signed(secret="other")).status_code == 401
    assert client.post("/api/bl/order/sweep", **_signed(stamp=int(time.time()) - 3600)).status_code == 401
    answer = client.post("/api/bl/order/sweep", **_signed())
    assert answer.status_code == 200 and answer.json()["alerts"] == []


def test_a_visit_to_the_link_stamps_it_and_starts_following_an_unnoticed_order(home):
    order = order_link.verify(_token())
    assert asyncio.run(notices.record(order, "tok", opened=True)) is True
    first = _state(home)["orders"]["cs_1"]["opened_at"]
    asyncio.run(notices.record(order, "tok", opened=True))
    assert _state(home)["orders"]["cs_1"]["opened_at"] == first


def test_reminders_go_at_24_and_72_hours_once_each(home, mail):
    _seed(home, NOON)
    assert asyncio.run(notices.sweep(NOON + 23 * 3600))["reminders_sent"] == 0
    assert asyncio.run(notices.sweep(NOON + 25 * 3600))["reminders_sent"] == 1
    assert asyncio.run(notices.sweep(NOON + 26 * 3600))["reminders_sent"] == 0
    assert asyncio.run(notices.sweep(NOON + 73 * 3600))["reminders_sent"] == 1
    assert [to for to, _s, _b in mail] == ["ana@tienda.example"] * 2
    _to, subject, body = mail[0]
    assert subject == "Tus agentes de BigLobster te esperan" and "/conectar?o=tok" in body and "conectar tu web" in body


def test_a_settled_order_or_one_without_an_email_is_never_reminded(home, mail):
    for status in ("provisioned", "existing_profile", "failed", "in_progress"):
        _seed(home, NOON)
        _orders(cs_1={"status": status, "started_at": int(NOON) + 25 * 3600 - 60})  # a claim still running
        assert asyncio.run(notices.sweep(NOON + 25 * 3600)) == {"alerts": [], "digest": None, "reminders_sent": 0}
    _orders()
    _seed(home, NOON, email="")
    assert asyncio.run(notices.sweep(NOON + 25 * 3600))["reminders_sent"] == 0
    assert mail == []


def test_an_order_cut_short_on_the_page_is_followed_again(home, mail):
    """Hermes stopped while the page was setting it up: only the customer can press the button again."""
    _seed(home, NOON - 25 * 3600)
    _orders(cs_1={"status": "in_progress", "started_at": int(NOON) - 60, "via": "connect"})
    asyncio.run(notices.sweep(NOON))
    assert mail == []  # still being set up
    asyncio.run(notices.sweep(NOON + rental.STALE_IN_PROGRESS_SECONDS))
    assert len(mail) == 1


def test_a_reminder_that_does_not_leave_alerts_once(home, monkeypatch):
    monkeypatch.setattr("tools.maintenance_mail.send",
                        lambda to, s, b: {"sent": False, "error": "smtp_failed", "detail": "535"})
    _seed(home, NOON)
    first = asyncio.run(notices.sweep(NOON + 25 * 3600))["alerts"]
    assert len(first) == 1 and "did not leave" in first[0] and "535" in first[0]
    assert asyncio.run(notices.sweep(NOON + 26 * 3600))["alerts"] == []


def test_an_order_open_for_seven_days_alerts_once_and_is_no_longer_reminded(home, mail, ceo):
    _seed(home, NOON, reminded=[24, 72], opened_at=int(NOON) + 60)
    alerts = asyncio.run(notices.sweep(NOON + 7 * 86400 + 60))["alerts"]
    assert len(alerts) == 1 and "still open after 7 days" in alerts[0] and "opened, not finished" in alerts[0]
    assert ceo == alerts  # straight to Telegram
    assert asyncio.run(notices.sweep(NOON + 8 * 86400))["alerts"] == [] and mail == [] and len(ceo) == 1


def test_a_rehearsal_is_never_alerted_as_a_paid_order(home, mail, ceo):
    _seed(home, NOON, exp=int(NOON) + 3600)
    state = _state(home)
    state["orders"]["prueba-e2"] = state["orders"].pop("cs_1")
    rental._save_state(notices.NOTICES_FILENAME, state)
    assert asyncio.run(notices.sweep(NOON + 8 * 86400))["alerts"] == [] and ceo == [] and mail == []


def test_a_quiet_sweep_and_the_digest_send_nothing(home, mail, ceo):
    _orders()
    _seed(home, NOON)
    asyncio.run(notices.sweep(NOON + 3600))
    assert asyncio.run(notices.sweep(NINE))["digest"] and ceo == []


def test_a_failing_step_is_heard_once_until_it_recovers(home, mail, ceo, monkeypatch):
    async def broken(now):
        raise RuntimeError("coolify down")

    async def fine(now):
        return []
    monkeypatch.setattr(notices.domain, "sweep", broken)
    asyncio.run(notices.sweep(NOON))
    asyncio.run(notices.sweep(NOON + 600))
    assert len(ceo) == 1 and "customer-domain step failed" in ceo[0] and "coolify down" in ceo[0]
    monkeypatch.setattr(notices.domain, "sweep", fine)
    asyncio.run(notices.sweep(NOON + 1200))
    monkeypatch.setattr(notices.domain, "sweep", broken)
    asyncio.run(notices.sweep(NOON + 1800))
    assert len(ceo) == 2


def test_an_expired_link_alerts_even_before_seven_days(home, mail):
    _seed(home, NOON, exp=int(NOON) + 3600)
    alerts = asyncio.run(notices.sweep(NOON + 2 * 3600))["alerts"]
    assert len(alerts) == 1 and "its link expired" in alerts[0] and "never opened" in alerts[0]


def test_the_digest_comes_at_nine_once_and_only_on_a_day_with_orders(home, mail):
    _seed(home, NINE - 3 * 3600, reminded=[24, 72])
    _orders(cs_2={"status": "provisioned", "provisioned_at": int(NINE) - 3600,
                  "result": {"profile": "bl-otra", "site_url": "https://otra.example", "added_to_existing": True}})
    assert asyncio.run(notices.sweep(NINE - 3600))["digest"] is None  # 08:05
    digest = asyncio.run(notices.sweep(NINE))["digest"]
    assert digest.startswith("📋 Orders, last 24 h: 1 paid, 1 live") and "added to existing profile" in digest
    assert "⏳ Tienda (cs_1, gap-hunter) · link not opened · day 0" in digest
    assert asyncio.run(notices.sweep(NINE + 600))["digest"] is None  # once a day
    _seed(home, NINE - 3 * 86400, reminded=[24, 72])
    _orders()
    assert asyncio.run(notices.sweep(NINE + 86400))["digest"] is None  # nothing happened that day


def test_a_site_launch_sold_alone_is_reminded_of_its_website_not_of_agents(home, mail):
    _seed(home, NOON - 25 * 3600, site_launch=True, agents=[])
    asyncio.run(notices.sweep(NOON))
    [(_to, subject, body)] = mail
    assert subject == "Tu web de BigLobster te espera" and "agentes" not in body
    assert "contarnos cómo quieres tu web" in body
