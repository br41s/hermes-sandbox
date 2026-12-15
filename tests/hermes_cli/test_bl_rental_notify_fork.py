"""``_notify_ceo``: Telegram first, an e-mail to ``OPERATOR_EMAIL`` when Telegram does not deliver.

``send_message_tool`` reports a failed delivery in its JSON reply instead of raising, so a
check that only caught exceptions would let every failed notice vanish into the log.
"""

import json

import pytest

import gateway.outbound.send as outbound
from hermes_cli import bl_rental_webhook as rental
from tools import maintenance_mail

TEXT = "⚠️ Site Launch order-1 (Acme) could not be built: site_unreachable\nsecond line"


@pytest.fixture
def mails(monkeypatch):
    sent = []

    def fake_send(to, subject, body, **_kw):
        sent.append({"to": to, "subject": subject, "body": body})
        return {"sent": True, "error": None, "detail": None}

    monkeypatch.setattr(maintenance_mail, "send", fake_send)
    monkeypatch.setattr(maintenance_mail, "settings", lambda: {"operator": "ops@biglobster.example"})
    return sent


def _telegram(monkeypatch, reply=None, raises=None):
    def fake(args, **_kw):
        if raises:
            raise raises
        return reply

    monkeypatch.setattr(outbound, "send_message_tool", fake)


def test_a_delivered_telegram_notice_sends_no_mail(monkeypatch, mails):
    _telegram(monkeypatch, json.dumps({"success": True, "platform": "telegram"}))
    rental._notify_ceo(TEXT)
    assert mails == []


def test_a_telegram_error_reply_falls_back_to_mail(monkeypatch, mails):
    _telegram(monkeypatch, json.dumps({"error": "platform 'telegram' not configured/enabled"}))
    rental._notify_ceo(TEXT)
    assert len(mails) == 1
    assert mails[0]["to"] == "ops@biglobster.example"
    assert mails[0]["subject"] == "Aviso de Hermes: ⚠️ Site Launch order-1 (Acme) could not be built: site_unreachable"
    assert TEXT in mails[0]["body"] and "not configured/enabled" in mails[0]["body"]


def test_an_exception_or_unreadable_reply_falls_back_to_mail(monkeypatch, mails):
    _telegram(monkeypatch, raises=RuntimeError("boom"))
    rental._notify_ceo(TEXT)
    _telegram(monkeypatch, "not json")
    rental._notify_ceo(TEXT)
    assert len(mails) == 2


def test_a_failed_mail_never_raises(monkeypatch):
    _telegram(monkeypatch, json.dumps({"error": "down"}))
    monkeypatch.setattr(maintenance_mail, "settings", lambda: {"operator": ""})
    monkeypatch.setattr(maintenance_mail, "send",
                        lambda *a, **k: {"sent": False, "error": "no_recipient", "detail": None})
    rental._notify_ceo(TEXT)
    monkeypatch.setattr(maintenance_mail, "send", lambda *a, **k: (_ for _ in ()).throw(OSError("smtp")))
    rental._notify_ceo(TEXT)
