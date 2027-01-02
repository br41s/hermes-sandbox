"""The maintenance e-mails through ``bl_site_health action="check"``, on both platforms.

WordPress: the check runs its critical points and mails the customer from Hermes's own SMTP
account (a fake SMTP server here), to ``MAINT_REPORT_EMAIL`` with ``OPERATOR_EMAIL`` blind.
bl-site: the same e-mails leave through the client's own ``/api/site/notify``.
"""

import json
from datetime import datetime
from email import message_from_string
from email.policy import default

import pytest

from tests.tools import test_bl_site_health_tool as bl
from tests.tools.fake_smtp import NoTlsSMTP, running
from tests.tools.test_site_adapters_wordpress_health_fork import (
    PUBLIC, SITE, FakeWP, good_cert, pages_for, recent)
from tools import bl_site_health_tool as health
from tools import maintenance_mail
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_health as wph

DEC_13 = datetime(2026, 12, 13, 5, 40)


@pytest.fixture
def smtp(monkeypatch):
    with running() as server:
        monkeypatch.setenv("MAINT_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("MAINT_SMTP_PORT", str(server.port))
        monkeypatch.setenv("MAINT_SMTP_FROM", "BigLobster <mantenimiento@biglobster.example>")
        monkeypatch.setenv("OPERATOR_EMAIL", "ops@biglobster.example")
        monkeypatch.setattr(maintenance_mail.smtplib, "SMTP", NoTlsSMTP)
        yield server


@pytest.fixture
def wp_profile(tmp_path, monkeypatch):
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE, "WP_USERNAME": "agentes",
              "WP_APP_PASSWORD": "abcd efgh", "MAINT_REPORT_EMAIL": "cliente@tienda.example"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    monkeypatch.setattr(health, "_history_path", lambda: tmp_path / "history.json")
    monkeypatch.setattr(health, "_local_now", lambda tz: DEC_13.replace(tzinfo=tz))
    fake, posts = FakeWP(posts=recent()), recent()
    real = wp.site_from_profile
    monkeypatch.setattr(health.wp_adapter, "site_from_profile", lambda: real(transport=fake))
    monkeypatch.setattr(wph, "make_fetch", lambda **_kw: pages_for(posts))
    monkeypatch.setattr(wph, "peer_cert", good_cert)
    monkeypatch.setattr(wph, "resolve_host", PUBLIC)
    return values


def check():
    return json.loads(health.bl_site_health(action="check"))


def test_a_wordpress_customer_gets_the_daily_report_once(wp_profile, smtp):
    report = check()
    daily = report["customer_emails"]["daily"]
    assert daily["sent"] is True and daily["channel"] == "smtp" and daily["to"] == "c***@tienda.example"
    assert daily["operator_copied"] is True
    [message] = smtp.messages
    assert message["to"] == ["cliente@tienda.example", "ops@biglobster.example"]
    msg = message_from_string(message["data"], policy=default)
    # recent()'s first post links to /dos/, which the fixture does not serve: one warning.
    assert msg["Subject"] == "Revisión diaria de tu web — tienda.example — 13/12/2026: todo lo crítico funciona, 1 aviso"
    body = msg.get_body(("plain",)).get_content().replace("\r\n", "\n")
    assert "PUNTOS CRÍTICOS\n- Ninguno: todo lo crítico funciona." in body
    assert f"AVISOS\n- Enlace roto en {SITE}/uno/: {SITE}/dos/ (código 404)." in body
    assert report["daily_critical"]["orders"]["status"] == "skipped"
    assert json.loads(health.bl_site_health(action="history"))["success"] is True
    assert check()["customer_emails"] == {"daily": None, "monthly": None}
    assert len(smtp.messages) == 1


def test_the_days_critical_points_are_kept_for_the_monthly_summary(wp_profile, smtp):
    check()
    saved = json.loads((health._history_path()).read_text(encoding="utf-8"))
    assert saved["daily_critical"][-1]["date"] == "2026-12-13"
    assert saved["daily_critical"][-1]["checks"]["uptime"] == "pass"


def test_without_a_recipient_nothing_is_sent_and_the_operator_can_fix_it_the_same_day(wp_profile, smtp):
    wp_profile.pop("MAINT_REPORT_EMAIL")
    assert check()["customer_emails"]["daily"]["error"] == "no_recipient"
    assert smtp.messages == []
    wp_profile["MAINT_REPORT_EMAIL"] = "cliente@tienda.example"
    assert check()["customer_emails"]["daily"]["sent"] is True


def test_without_an_smtp_account_nothing_is_sent(wp_profile, monkeypatch):
    monkeypatch.delenv("MAINT_SMTP_HOST", raising=False)
    assert check()["customer_emails"]["daily"]["error"] == "smtp_not_configured"


def test_the_password_never_reaches_the_report(wp_profile, smtp, monkeypatch):
    monkeypatch.setenv("MAINT_SMTP_USER", "mailer")
    monkeypatch.setenv("MAINT_SMTP_PASSWORD", "s3cret-pw")
    smtp.refuse = "cliente@tienda.example"
    out = health.bl_site_health(action="check")
    assert json.loads(out)["customer_emails"]["daily"]["error"] == "smtp_error"
    assert "s3cret-pw" not in out


def test_the_first_wordpress_run_of_a_month_mails_the_summary(wp_profile, smtp, monkeypatch):
    check()
    # The run history is stamped in UTC by the real clock; pin it into December for the summary.
    history = health._load_history()
    history["runs"][-1]["at"] = "2026-12-13T04:40:00+00:00"
    health._save_history(history)
    monkeypatch.setattr(health, "_local_now", lambda tz: datetime(2027, 1, 1, 5, 40, tzinfo=tz))
    monthly = check()["customer_emails"]["monthly"]
    assert monthly["sent"] is True and monthly["period"] == "2026-12"
    subjects = [message_from_string(m["data"], policy=default)["Subject"] for m in smtp.messages]
    assert subjects[-1] == "Resumen mensual del mantenimiento de tu web — tienda.example — diciembre de 2026"


# ── bl-site: through the site's own notify ──────────────────────────────────

def test_a_bl_site_customer_gets_the_monthly_summary_through_notify(monkeypatch, tmp_path):
    api = bl.FakeApi()
    monkeypatch.setattr(health, "_http_json", api)
    monkeypatch.setattr(health, "_history_path", lambda: tmp_path / "history.json")
    monkeypatch.setattr(health, "_tls_days_remaining", lambda url: None)
    monkeypatch.setattr(health, "_get_old_site_url", lambda: None)
    monkeypatch.setattr(health, "_daily_test_config", lambda: bl.daily_config())
    monkeypatch.setattr(health, "_fetch", bl.make_fetcher())
    monkeypatch.setattr(health, "_local_now", lambda tz: datetime(2026, 6, 30, 5, 40, tzinfo=tz))
    first = health._run_check(bl.SITE, "tok")
    assert first["customer_emails"]["daily"]["sent"] is True
    assert first["customer_emails"]["monthly"] is None
    # The run history is stamped in UTC by the real clock; pin it into June for the summary.
    history = health._load_history()
    history["runs"][-1]["at"] = "2026-06-30T03:40:00+00:00"
    health._save_history(history)
    monkeypatch.setattr(health, "_local_now", lambda tz: datetime(2026, 7, 1, 5, 40, tzinfo=tz))
    second = health._run_check(bl.SITE, "tok")
    assert second["customer_emails"]["monthly"]["period"] == "2026-06"
    monthly = api.notifies[-1]
    assert monthly["subject"] == "Resumen mensual del mantenimiento de tu web — Fontanería García — junio de 2026"
    assert monthly["operator_copy"] is True
    assert "- Formulario de contacto (envío de prueba): correcto el único día revisado." in monthly["body_markdown"]


def _bl_site(monkeypatch, tmp_path, recipient):
    api = bl.FakeApi()
    monkeypatch.setattr(health, "_http_json", api)
    monkeypatch.setattr(health, "_history_path", lambda: tmp_path / "history.json")
    monkeypatch.setattr(health, "_tls_days_remaining", lambda url: None)
    monkeypatch.setattr(health, "_get_old_site_url", lambda: None)
    monkeypatch.setattr(health, "_daily_test_config", lambda: bl.daily_config())
    monkeypatch.setattr(health, "_fetch", bl.make_fetcher())
    monkeypatch.setattr(health, "_local_now", lambda tz: datetime(2026, 6, 30, 5, 40, tzinfo=tz))
    monkeypatch.setattr("hermes_cli.config.get_env_value",
                        lambda key: recipient if key == "MAINT_REPORT_EMAIL" else None)
    return api


def test_a_bl_site_report_leaves_from_our_account_when_the_profile_has_an_address(monkeypatch, tmp_path, smtp):
    api = _bl_site(monkeypatch, tmp_path, "duenyo@garcia.example")
    daily = health._run_check(bl.SITE, "tok")["customer_emails"]["daily"]
    assert daily["sent"] is True and daily["channel"] == "smtp"
    [message] = smtp.messages
    assert message["to"] == ["duenyo@garcia.example", "ops@biglobster.example"]
    subject = message_from_string(message["data"], policy=default)["Subject"]
    assert subject.startswith("Revisión diaria de tu web — Fontanería García")
    assert not any(n["subject"].startswith("Revisión diaria") for n in api.notifies), "not twice"
    # The site's own TEST receipts still go through the site: they prove its mail works.
    assert all(body["test"] is True for _url, body in api.posts)


def test_a_bl_site_report_falls_back_to_the_sites_notify_without_our_smtp(monkeypatch, tmp_path):
    monkeypatch.delenv("MAINT_SMTP_HOST", raising=False)
    api = _bl_site(monkeypatch, tmp_path, "duenyo@garcia.example")
    daily = health._run_check(bl.SITE, "tok")["customer_emails"]["daily"]
    assert daily["sent"] is True and daily["channel"] == "site_notify"
    assert api.notifies[-1]["subject"].startswith("Revisión diaria de tu web")


def test_a_bl_site_report_with_our_smtp_down_is_not_resent_through_notify(monkeypatch, tmp_path, smtp):
    """An attempted send that failed is reported, not retried by another route: no doubles."""
    smtp.refuse = "duenyo@garcia.example"
    api = _bl_site(monkeypatch, tmp_path, "duenyo@garcia.example")
    daily = health._run_check(bl.SITE, "tok")["customer_emails"]["daily"]
    assert daily["sent"] is False and daily["error"] == "smtp_error"
    assert not any(n["subject"].startswith("Revisión diaria") for n in api.notifies)
