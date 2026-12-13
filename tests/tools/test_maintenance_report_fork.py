"""The customer's maintenance e-mails (tools/maintenance_report.py): wording, order, cadence.

What these pin:

1. The daily e-mail: critical points first, then warnings, then what works; the subject says
   which. Internal matters (release drift, security headers) never reach the customer.
2. Once per local day and once per local month, stamped before the send, so a retried or
   crashed run never mails the customer twice.
3. The monthly summary: the previous month's runs and day-by-day critical points.
4. Each platform's findings: bl-site from its daily tests, WordPress from its checks.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tools import maintenance_report as mr

TZ = ZoneInfo("Europe/Madrid")
DEC_13 = datetime(2026, 12, 13, 5, 40, tzinfo=TZ)
JAN_1 = datetime(2027, 1, 1, 5, 40, tzinfo=TZ)
CLEAN = {"critical": [], "warnings": [], "ok": ["La web respondió (3 páginas revisadas)."]}


class Outbox:
    def __init__(self, sent=True):
        self.sent, self.mails, self.saves = sent, [], 0

    def __call__(self, subject, body, operator_copy):
        self.mails.append({"subject": subject, "body": body, "operator_copy": operator_copy})
        return {"sent": self.sent, "error": None if self.sent else "smtp_error"}

    def save(self):
        self.saves += 1


def deliver(history, outbox, *, now=DEC_13, findings=CLEAN, labels=mr.WORDPRESS_CHECKS):
    return mr.deliver(history, site="tienda.example", local_now=now, tz=TZ, tz_name="Europe/Madrid",
                      findings=findings, labels=labels, daily_key="daily_critical", send=outbox,
                      save=outbox.save)


# ── 1. the daily e-mail ─────────────────────────────────────────────────────

def test_critical_points_come_first_then_warnings_then_what_works():
    findings = {"critical": ["El formulario no envía."], "warnings": ["Un enlace roto."], "ok": ["La web respondió."]}
    subject, body = mr.daily_email("tienda.example", DEC_13, "Europe/Madrid", findings)
    assert subject == "Revisión diaria de tu web — tienda.example — 13/12/2026: 1 punto crítico"
    assert body.index("PUNTOS CRÍTICOS\n- El formulario no envía.") < body.index("AVISOS\n- Un enlace roto.") \
        < body.index("LO QUE HEMOS COMPROBADO Y FUNCIONA\n- La web respondió.")
    assert "hecha hoy, 13/12/2026, a las 05:40 (hora de Europe/Madrid)" in body
    assert body.rstrip().endswith(mr.SIGNATURE) and mr.HONESTY in body


@pytest.mark.parametrize(("critical", "warnings", "state"), [
    (0, 0, "todo lo crítico funciona"), (0, 1, "todo lo crítico funciona, 1 aviso"),
    (0, 3, "todo lo crítico funciona, 3 avisos"), (2, 5, "2 puntos críticos")])
def test_the_subject_says_how_the_day_went(critical, warnings, state):
    findings = {"critical": ["c"] * critical, "warnings": ["w"] * warnings, "ok": []}
    subject, body = mr.daily_email("tienda.example", DEC_13, "Europe/Madrid", findings)
    assert subject.endswith(f": {state}")
    if not critical:
        assert "PUNTOS CRÍTICOS\n- Ninguno: todo lo crítico funciona." in body


def test_long_lists_are_capped():
    findings = {"critical": [f"c{i}" for i in range(14)], "warnings": [], "ok": []}
    _subject, body = mr.daily_email("t", DEC_13, "Europe/Madrid", findings)
    assert "- c9\n- Y 4 más del mismo tipo." in body and "c10" not in body


def test_internal_matters_never_reach_the_customer():
    report = {"availability": {"checked": 12, "down": []}, "release": {"outdated": True, "deployed": "1.0.0"},
              "missing_security_headers": ["strict-transport-security"], "daily_tests": {"ran": True, "checks": {}},
              "tls": {"days_remaining": 90, "expires": "2027-03-01"}, "tls_warn_days": 21}
    findings = mr.bl_site_findings(report)
    _subject, body = mr.daily_email("Cliente", DEC_13, "Europe/Madrid", findings)
    for word in ("1.0.0", "versión", "strict-transport", "cabecera", "instancia"):
        assert word not in body


# ── 2. cadence ──────────────────────────────────────────────────────────────

def test_the_daily_email_goes_out_once_per_local_day():
    history, outbox = {}, Outbox()
    first = deliver(history, outbox)
    assert first["daily"]["sent"] is True and first["daily"]["period"] == "2026-12-13"
    assert deliver(history, outbox) == {"daily": None, "monthly": None}
    assert len(outbox.mails) == 1
    next_day = deliver(history, outbox, now=DEC_13.replace(day=14))
    assert next_day["daily"]["period"] == "2026-12-14" and len(outbox.mails) == 2


def test_the_day_is_stamped_before_the_send():
    history = {}

    def crash(*_args):
        raise RuntimeError("worker killed mid-send")

    saved = []
    with pytest.raises(RuntimeError):
        mr.deliver(history, site="t", local_now=DEC_13, tz=TZ, tz_name="Europe/Madrid", findings=CLEAN,
                   labels={}, daily_key="daily_critical", send=crash, save=lambda: saved.append(1))
    assert saved and history[mr.HISTORY_KEY][-1]["status"] == "sending"
    outbox = Outbox()
    assert deliver(history, outbox)["daily"] is None and outbox.mails == []


def test_a_failed_send_is_recorded_and_not_retried_the_same_day():
    history, outbox = {}, Outbox(sent=False)
    assert deliver(history, outbox)["daily"]["error"] == "smtp_error"
    assert history[mr.HISTORY_KEY][-1]["status"] == "failed"
    assert deliver(history, outbox)["daily"] is None


def test_operator_copy_on_critical_days_and_on_the_monthly():
    history, outbox = {}, Outbox()
    deliver(history, outbox, findings={**CLEAN, "critical": ["x"]})
    assert outbox.mails[-1]["operator_copy"] is True
    deliver(history, outbox, now=DEC_13.replace(day=14))
    assert outbox.mails[-1]["operator_copy"] is False


# ── 3. the monthly summary ──────────────────────────────────────────────────

def december_history():
    runs = [{"at": f"2026-12-{d:02d}T04:40:00+00:00", "all_up": d != 20} for d in range(13, 32)]
    days = [{"date": f"2026-12-{d:02d}", "status": "done",
             "checks": {"uptime": "fail" if d == 20 else "pass", "forms": "fail" if d in (15, 22) else "pass",
                        "orders": "skipped"}} for d in range(13, 32)]
    # 23:30 UTC on 31 December is already 1 January in Madrid: that run belongs to January.
    runs.append({"at": "2026-12-31T23:30:00+00:00", "all_up": False})
    return {"runs": runs, "daily_critical": days, mr.HISTORY_KEY: [{"kind": "monthly", "period": "2026-11"}]}


def test_the_first_run_of_a_month_sums_up_the_previous_one():
    history, outbox = december_history(), Outbox()
    out = deliver(history, outbox, now=JAN_1, findings={**CLEAN, "warnings": ["Un enlace roto."]})
    assert out["monthly"]["sent"] is True and out["monthly"]["period"] == "2026-12"
    monthly = outbox.mails[-1]
    assert monthly["subject"] == "Resumen mensual del mantenimiento de tu web — tienda.example — diciembre de 2026"
    body = monthly["body"]
    assert "- Revisiones hechas: 19 (una al día)." in body
    assert "- La web respondió en 18 de 19 revisiones (94,7 %)." in body
    assert "- Incidencias: 1, la última el 20/12/2026." in body
    assert "- La web responde: falló 1 de 19 días (el último, el 20/12/2026)." in body
    assert "- Formularios de contacto: falló 2 de 19 días (el último, el 22/12/2026)." in body
    assert "Tienda" not in body.split("PENDIENTE")[0], "a check that never applied is not listed"
    assert "PENDIENTE A DÍA DE HOY\n- Un enlace roto." in body
    assert deliver(history, outbox, now=JAN_1.replace(day=2))["monthly"] is None


def test_a_month_with_no_runs_sends_no_summary():
    history, outbox = {}, Outbox()
    assert deliver(history, outbox, now=JAN_1)["monthly"] is None
    assert [m["subject"].startswith("Revisión diaria") for m in outbox.mails] == [True]


def test_record_daily_keeps_one_entry_per_day():
    history = {}
    mr.record_daily(history, "daily_critical", "2026-12-13", {"forms": "fail"})
    mr.record_daily(history, "daily_critical", "2026-12-13", {"forms": "pass"})
    assert history["daily_critical"] == [{"date": "2026-12-13", "status": "done", "checks": {"forms": "pass"},
                                          "failed": []}]


# ── 4. findings per platform ────────────────────────────────────────────────

def wp_report(**extra):
    base = {"availability": {"checked": 3, "down": []}, "rest_api": {"problem": None},
            "home_noindex": {"noindex": False}, "tls": {"days_remaining": 60, "expires": "2027-02-11"},
            "tls_warn_days": 21, "sitemap": {"found": True}, "broken_links": [], "slow_pages": [],
            "publish_drift": [], "daily_critical": {}}
    return {**base, **extra}


def test_a_healthy_wordpress_has_no_critical_points():
    found = mr.wordpress_findings(wp_report())
    assert found["critical"] == [] and found["warnings"] == []
    assert found["checks"] == {"uptime": "pass", "connection": "pass", "indexing": "pass", "tls": "pass"}
    assert "Certificado de seguridad (https) válido hasta el 11/02/2027." in found["ok"]


@pytest.mark.parametrize(("extra", "check", "phrase"), [
    ({"availability": {"checked": 3, "down": [{"url": "https://t.example/", "status": 0}]}}, "uptime",
     "La página https://t.example/ no respondió (el servidor no contestó)."),
    ({"rest_api": {"problem": "application_password_rejected"}}, "connection", "Vuelve a conectar tu web"),
    ({"home_noindex": {"noindex": True}}, "indexing", "Disuadir a los motores de búsqueda"),
    ({"tls": {"days_remaining": 3, "expires": "2026-12-16"}}, "tls", "caduca el 16/12/2026 (quedan 3 días)"),
    ({"tls": {"error": "certificate verify failed"}}, "tls", "No se pudo comprobar el certificado"),
])
def test_each_wordpress_critical_point(extra, check, phrase):
    found = mr.wordpress_findings(wp_report(**extra))
    assert found["checks"][check] == "fail"
    assert any(phrase in line for line in found["critical"]), found["critical"]


def test_wordpress_warnings():
    found = mr.wordpress_findings(wp_report(
        tls={"days_remaining": 15, "expires": "2026-12-28"}, sitemap={"found": False},
        broken_links=[{"url": "https://t.example/x/", "status": 404, "found_on": ["https://t.example/post/"]}],
        slow_pages=[{"url": "https://t.example/", "ms": 3200}],
        publish_drift=[{"title": "Guía", "reason": "trashed"}]))
    assert found["critical"] == [] and found["checks"]["tls"] == "pass"
    text = "\n".join(found["warnings"])
    for phrase in ("caduca el 28/12/2026 (quedan 15 días)", "No encontramos el mapa del sitio",
                   "Enlace roto en https://t.example/post/: https://t.example/x/ (código 404)",
                   "La página https://t.example/ tardó 3,2 s en cargar.", "«Guía», escrito por BigLobster, está en la papelera"):
        assert phrase in text


def test_bl_site_findings_come_from_the_daily_tests():
    report = {"availability": {"checked": 12, "down": []}, "tls": None,
              "daily_tests": {"ran": True, "checks": {"uptime": "pass", "links": "pass", "form": "fail", "order": "pass"},
                              "failed_details": {"form": {"status": "fail", "detail": "the site's e-mail sending is not configured"}}},
              "social_contact_issues": [{"kind": "whatsapp", "value": "12", "issue": "invalid_format"}],
              "empty_legal_fields": ["legal_id"], "empty_business_fields": []}
    found = mr.bl_site_findings(report)
    assert found["critical"] == ["La prueba del formulario de contacto no ha funcionado. El envío de correo de tu web "
                                 "no está configurado, así que sus avisos no pueden salir. " + mr.FAILURE_ADVICE["form"]]
    assert "El número de WhatsApp «12» no tiene un formato válido: corrígelo en tu panel (Datos del negocio)." \
        in found["warnings"]
    assert any("NIF/CIF" in w for w in found["warnings"])
    assert found["ok"][0] == "La web respondió en las 12 páginas revisadas."
    assert any(line.startswith("Pedidos: la web registró un pedido de prueba") for line in found["ok"])


@pytest.mark.parametrize(("n", "broken", "drift", "old"), [
    (1, "Hay 1 enlace roto en la web.", "1 artículo publicado no se ve todavía",
     "1 dirección de tu web anterior no lleva a ninguna parte."),
    (3, "Hay 3 enlaces rotos en la web.", "3 artículos publicados no se ven todavía",
     "3 direcciones de tu web anterior no llevan a ninguna parte.")])
def test_bl_site_warnings_agree_in_number(n, broken, drift, old):
    report = {"availability": {"checked": 1, "down": []}, "broken_links": [{}] * n, "publish_drift": [{}] * n,
              "old_site_redirects": {"dead_ends": [{}] * n}}
    text = "\n".join(mr.bl_site_findings(report)["warnings"])
    for phrase in (broken, drift, old):
        assert phrase in text
