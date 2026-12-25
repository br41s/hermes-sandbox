"""The Website Maintenance e-mails the customer receives, on every platform (fork-owned).

Owner's decision, 2026-12-13: "Website Maintenance for all sites must report daily the
critical points (form, order, buttons, etc.) and a monthly summary, all by email."

Both e-mails are written here, in code, from the deterministic check result; no model
writes a word of them, so the wording the owner approved is the wording that goes out:

* **daily**, every local day: the critical points first (the site answering, its forms, its
  order path, its buttons and contact links, the certificate), then the warnings, then what
  was checked and works;
* **monthly**, on the first run of a local month: the previous month, from the run history.

Each goes out at most once per local day or month: the history is stamped *before* the send
(the daily tests' rule), so a retried run never mails the customer twice, at the price of a
lost e-mail when a run dies mid-send. How it leaves is the caller's ``send``: the site's own
``/api/site/notify`` on bl-site-package, Hermes's SMTP (``tools/maintenance_mail.py``) on
WordPress. The ``MAINT_TZ`` zone decides the day and the month.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from tools.site_adapters import wordpress_critical as wpc

HISTORY_KEY = "customer_emails"
HISTORY_KEEP = 60
TLS_CRITICAL_DAYS = 7
MAX_ITEMS = 10
SIGNATURE = "— Mantenimiento web de BigLobster"
HONESTY = ("Es una comprobación al día, a la hora de la revisión, no una vigilancia "
           "continua de la web.")
MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre")

Send = Callable[[str, str, bool], dict]

# ── bl-site daily tests: the client-facing names and advice (moved from bl_site_health_tool) ──

FAILURE_NAMES = {
    "uptime": "la web",
    "extra_urls": "páginas adicionales",
    "links": "enlaces de WhatsApp/teléfono",
    "form": "formulario",
    "order": "pedidos",
}
FAILURE_ADVICE = {
    "uptime": "BigLobster ya está avisado y lo está revisando.",
    "extra_urls": "BigLobster ya está avisado y lo está revisando.",
    "links": "Revisa el número en el panel (Datos del negocio) o avísanos.",
    "form": (
        "Hasta que se arregle, puede que no te lleguen mensajes de la web: atiende "
        "el WhatsApp y el teléfono. BigLobster ya está avisado."
    ),
    "order": (
        "Hasta que se arregle, puede que no te lleguen pedidos de la web. "
        "BigLobster ya está avisado."
    ),
}

# What the monthly summary calls each daily check, per platform.
BL_SITE_CHECKS = {
    "uptime": "La web responde",
    "links": "Enlaces de WhatsApp y teléfono",
    "form": "Formulario de contacto (envío de prueba)",
    "order": "Pedidos (pedido de prueba)",
    "extra_urls": "Páginas adicionales",
}
WORDPRESS_CHECKS = {
    "uptime": "La web responde",
    "connection": "Conexión de BigLobster con tu WordPress",
    "indexing": "Portada visible para Google",
    "tls": "Certificado de seguridad (https)",
    "forms": "Formularios de contacto",
    "orders": "Tienda: carrito y pago",
    "key_links": "Botones y enlaces de las páginas principales",
}


def failure_detail_es(name: str, check: dict) -> str:
    detail = check.get("detail") or ""
    if name == "links":
        missing = [n["value"] for n in check.get("numbers") or [] if not n.get("found_on")]
        return (
            f"Estos números no aparecen como enlace en la web o no se pueden marcar: "
            f"{', '.join(missing)}."
        )
    if name in ("form", "order"):
        what = "del formulario de contacto" if name == "form" else "del sistema de pedidos"
        # The English detail stays in the report for BigLobster; the client gets
        # the cause in plain Spanish when it is one we can name.
        if "not configured" in detail:
            cause = " El envío de correo de tu web no está configurado, así que sus avisos no pueden salir."
        elif "could not connect to its mail server" in detail:
            cause = " Tu web no pudo conectar con el servidor de correo."
        elif "refused" in detail:
            cause = " El servidor de correo de tu web rechazó el aviso."
        else:
            cause = ""
        return f"La prueba {what} no ha funcionado.{cause}"
    prefix = {"uptime": "Estas páginas no respondieron",
              "extra_urls": "Estas páginas adicionales no respondieron"}.get(name)
    return f"{prefix}: {detail}." if prefix else detail


def failure_body(failed: list[str], checks: dict[str, dict]) -> str:
    return "\n\n".join(
        f"## {FAILURE_NAMES[name]}\n\n{failure_detail_es(name, checks[name])}\n\n{FAILURE_ADVICE[name]}"
        for name in failed
    )


# ── small formatting helpers ────────────────────────────────────────────────

def es_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def es_iso_date(iso: Optional[str]) -> str:
    try:
        return es_date(date.fromisoformat(str(iso)[:10]))
    except ValueError:
        return str(iso)


def es_month(period: str) -> str:
    year, month = period.split("-")
    return f"{MONTHS[int(month) - 1]} de {year}"


def es_pct(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " %"


def capped(items: list[str], limit: int = MAX_ITEMS) -> list[str]:
    if len(items) <= limit:
        return items
    return items[:limit] + [f"Y {len(items) - limit} más del mismo tipo."]


def count(n: int, one: str, many: str) -> str:
    """``1 enlace roto`` / ``3 enlaces rotos``: Spanish agreement for a number and its noun."""
    return f"{n} {one if n == 1 else many}"


def _status_text(status: int) -> str:
    return "el servidor no contestó" if not status else f"código {status}"


def _tls_findings(tls: Optional[dict], warn_days: int) -> tuple[list[str], list[str], list[str]]:
    """``(critical, warnings, ok)`` for the certificate, shared by both platforms."""
    if not tls:
        return [], [], []
    if tls.get("error"):
        return ["No se pudo comprobar el certificado de seguridad (https) de la web: los "
                "navegadores pueden estar avisando de que no es segura. Si sigue así mañana, "
                "habla con tu proveedor de hosting."], [], []
    days, expires = tls.get("days_remaining", 0), es_iso_date(tls.get("expires"))
    if days < TLS_CRITICAL_DAYS:
        return [f"El certificado de seguridad (https) caduca el {expires} (quedan {days} días). "
                "Tu proveedor de hosting tiene que renovarlo ya."], [], []
    if days < warn_days:
        return [], [f"El certificado de seguridad (https) caduca el {expires} (quedan {days} días). "
                    "Casi todos los proveedores lo renuevan solos; si no, pídeselo al tuyo."], []
    return [], [], [f"Certificado de seguridad (https) válido hasta el {expires}."]


def _down_findings(down: list[dict], label: str) -> list[str]:
    return [f"La página {d.get(label)} no respondió ({_status_text(d.get('status', 0))})." for d in down]


def _seconds(ms: int) -> str:
    return f"{ms / 1000:.1f}".replace(".", ",")


def _slow_findings(slow: list[dict], label: str) -> list[str]:
    return [f"La página {p.get(label)} tardó {_seconds(p.get('ms', 0))} s en cargar." for p in slow]


# ── bl-site-package ─────────────────────────────────────────────────────────

_BL_OK = {
    "links": "Los enlaces de WhatsApp y teléfono llevan a los números configurados.",
    "form": ("Formulario de contacto: la web aceptó, guardó y envió por correo un mensaje de "
             "prueba (te llega aparte, con el asunto «TEST:»)."),
    "order": ("Pedidos: la web registró un pedido de prueba y envió su aviso por correo (te llega "
              "aparte, con el asunto «TEST:»). No prueba pagos con tarjeta."),
    "extra_urls": "Las páginas adicionales respondieron.",
}
_SOCIAL_KINDS = {"whatsapp": "El número de WhatsApp", "phone": "El teléfono", "email": "El correo"}
_LEGAL_FIELDS = {"legal_name": "razón social", "legal_id": "NIF/CIF", "legal_address": "dirección legal",
                 "legal_email": "correo legal", "biz_city": "ciudad", "biz_phone": "teléfono",
                 "biz_street": "calle", "biz_postal_code": "código postal"}


def _bl_daily_tests(tests: dict) -> tuple[dict, dict]:
    """``(statuses, details)`` of today's daily tests, or of the run that already did them."""
    if tests.get("ran"):
        return tests.get("checks") or {}, tests.get("failed_details") or {}
    last = tests.get("last") or {}
    return last.get("checks") or {}, {}


def _bl_critical(report: dict) -> tuple[list[str], list[str]]:
    critical = _down_findings(report.get("availability", {}).get("down") or [], "path")
    statuses, details = _bl_daily_tests(report.get("daily_tests") or {})
    ok = []
    if not critical:
        ok.append(f"La web respondió en las {report.get('availability', {}).get('checked', 0)} "
                  "páginas revisadas.")
    for name, status in statuses.items():
        if name == "uptime":
            continue  # the page list above already says it, page by page
        if status == "fail":
            check = details.get(name) or {}
            critical.append(f"{failure_detail_es(name, check)} {FAILURE_ADVICE.get(name, '')}".strip())
        elif status == "pass" and name in _BL_OK:
            ok.append(_BL_OK[name])
    return critical, ok


def _bl_warnings(report: dict) -> list[str]:
    warnings = []
    broken = report.get("broken_links") or []
    if broken:
        warnings.append(f"Hay {count(len(broken), 'enlace roto', 'enlaces rotos')} en la web. El "
                        "mantenimiento corrige cada día los que puede y te avisa de los que no.")
    drift = report.get("publish_drift") or []
    if drift:
        warnings.append(f"{count(len(drift), 'artículo publicado no se ve', 'artículos publicados no se ven')} "
                        "todavía en la web. BigLobster ya está avisado.")
    warnings += _slow_findings(report.get("slow_pages") or [], "path")
    if (report.get("sitemap") or {}).get("urls") == 0:
        warnings.append("El mapa del sitio (sitemap) está vacío, así que Google encuentra peor tus "
                        "páginas. El mantenimiento lo corrige.")
    for issue in report.get("social_contact_issues") or []:
        what = _SOCIAL_KINDS.get(issue.get("kind"))
        if issue.get("issue") == "invalid_format" and what:
            warnings.append(f"{what} «{issue.get('value')}» no tiene un formato válido: corrígelo en "
                            "tu panel (Datos del negocio).")
        elif issue.get("issue") == "dead_profile":
            warnings.append(f"El perfil social {issue.get('value')} ya no existe.")
    dead_ends = (report.get("old_site_redirects") or {}).get("dead_ends") or []
    if dead_ends:
        warnings.append(f"{count(len(dead_ends), 'dirección', 'direcciones')} de tu web anterior "
                        f"{'no lleva' if len(dead_ends) == 1 else 'no llevan'} a ninguna parte. BigLobster lo revisa.")
    missing = [_LEGAL_FIELDS[f] for f in (report.get("empty_legal_fields") or []) +
               (report.get("empty_business_fields") or []) if f in _LEGAL_FIELDS]
    if missing:
        warnings.append(f"Faltan datos en tu panel: {', '.join(missing)}. Se usan en el aviso legal y "
                        "en lo que Google muestra de tu negocio.")
    return warnings


def bl_site_findings(report: dict) -> dict:
    critical, ok = _bl_critical(report)
    tls_critical, tls_warnings, tls_ok = _tls_findings(report.get("tls"), report.get("tls_warn_days", 21))
    return {"critical": critical + tls_critical, "warnings": tls_warnings + _bl_warnings(report),
            "ok": ok + tls_ok}


BL_SITE_EXTRA = ("Los correos «TEST:» del formulario y de los pedidos los envía tu propia web, "
                 "aparte: que te lleguen es la prueba de que sus avisos funcionan. Si no los ves, "
                 "mira en la carpeta de spam.")


# ── WordPress ───────────────────────────────────────────────────────────────

_REST_PROBLEMS = {
    "authorization_header_stripped": (
        "Tu hosting quita la cabecera «Authorization» antes de que llegue a WordPress, y "
        "BigLobster no puede trabajar en tu web. Pide a tu proveedor de hosting que deje pasar "
        "esa cabecera (en Apache, «CGIPassAuth On»)."),
    "application_password_rejected": (
        "La contraseña de aplicación de BigLobster ya no vale (se revocó o se borró el usuario). "
        "Vuelve a conectar tu web con BigLobster."),
    "application_passwords_disabled": (
        "Un plugin de seguridad o tu hosting ha desactivado las contraseñas de aplicación de "
        "WordPress, y BigLobster no puede trabajar en tu web. Vuelve a permitirlas para el "
        "usuario conectado, o pídeselo a quien te mantiene la web."),
    "rest_api_unreachable": (
        "La API de tu WordPress no responde (a veces la bloquea un plugin de seguridad), y "
        "BigLobster no puede trabajar en tu web. Que lo revise quien te mantiene la web."),
}
_DRIFT_REASONS = {"unpublished": "pasó a borrador o privado", "trashed": "está en la papelera",
                  "deleted": "ya no existe", "not_answering": "su dirección no responde"}


def _wp_connection(report: dict) -> tuple[str, list[str]]:
    problem = (report.get("rest_api") or {}).get("problem")
    if not problem:
        return "pass", []
    return "fail", [_REST_PROBLEMS.get(problem, "BigLobster no puede conectar con tu WordPress. "
                                                "Escríbenos y lo revisamos.")]


def _wp_indexing(report: dict) -> tuple[str, list[str]]:
    noindex = (report.get("home_noindex") or {}).get("noindex")
    if noindex is None:
        return "unknown", []
    if noindex:
        return "fail", ["La portada le pide a Google que no la muestre (noindex): te cuesta visitas "
                        "cada día. Casi siempre es la casilla «Disuadir a los motores de búsqueda» "
                        "de WordPress (Ajustes → Lectura) o un ajuste del plugin de SEO."]
    return "pass", []


def _wp_warnings(report: dict) -> list[str]:
    warnings = []
    if (report.get("sitemap") or {}).get("found") is False:
        warnings.append("No encontramos el mapa del sitio (sitemap), así que Google encuentra peor tus "
                        "páginas. WordPress trae uno propio que se desactiva con «Disuadir a los motores "
                        "de búsqueda» (Ajustes → Lectura), y los plugins de SEO ponen el suyo.")
    for link in report.get("broken_links") or []:
        where = ", ".join(link.get("found_on") or []) or "un artículo"
        warnings.append(f"Enlace roto en {where}: {link.get('url')} ({_status_text(link.get('status', 0))}). "
                        "Se corrige editando ese artículo en WordPress (Entradas).")
    warnings += _slow_findings(report.get("slow_pages") or [], "url")
    for post in report.get("publish_drift") or []:
        warnings.append(f"El artículo «{post.get('title')}», escrito por BigLobster, "
                        f"{_DRIFT_REASONS.get(post.get('reason'), 'ya no está publicado')}. "
                        "Si lo retiraste tú, ignora este aviso.")
    return warnings


def wordpress_findings(report: dict) -> dict:
    """Findings plus ``checks``, the day's status of each critical point for the monthly summary."""
    down = report.get("availability", {}).get("down") or []
    critical = _down_findings(down, "url")
    ok = [] if down else [f"La web respondió ({report.get('availability', {}).get('checked', 0)} "
                          "páginas revisadas)."]
    checks = {"uptime": "fail" if down else "pass"}
    connection, items = _wp_connection(report)
    checks["connection"], critical = connection, critical + items
    if connection == "pass":
        ok.append("La conexión de BigLobster con tu WordPress funciona.")
    checks["indexing"], items = _wp_indexing(report)
    critical += items
    tls_critical, tls_warnings, tls_ok = _tls_findings(report.get("tls"), report.get("tls_warn_days", 21))
    if report.get("tls"):
        checks["tls"] = "fail" if tls_critical else "pass"
    daily = wpc.findings(report.get("daily_critical") or {})
    checks.update(daily["checks"])
    return {"critical": critical + daily["critical"] + tls_critical,
            "warnings": tls_warnings + _wp_warnings(report),
            "ok": ok + daily["ok"] + tls_ok, "checks": checks}


# ── the two e-mails ─────────────────────────────────────────────────────────

def _bullets(items: list[str], empty: str) -> str:
    return "\n".join(f"- {item}" for item in capped(items)) if items else f"- {empty}"


def daily_email(site: str, local_now: datetime, tz_name: str, findings: dict,
                extra: str = "") -> tuple[str, str]:
    critical, warnings = findings["critical"], findings["warnings"]
    if critical:
        state = f"{len(critical)} punto{'s' if len(critical) != 1 else ''} crítico{'s' if len(critical) != 1 else ''}"
    else:
        state = "todo lo crítico funciona" + (f", {len(warnings)} aviso{'s' if len(warnings) != 1 else ''}"
                                              if warnings else "")
    subject = f"Revisión diaria de tu web — {site} — {es_date(local_now.date())}: {state}"
    parts = [
        "Hola,",
        f"Esta es la revisión diaria de {site}, hecha hoy, {es_date(local_now.date())}, a las "
        f"{local_now.strftime('%H:%M')} (hora de {tz_name}).",
        "PUNTOS CRÍTICOS\n" + _bullets(critical, "Ninguno: todo lo crítico funciona."),
        "AVISOS\n" + _bullets(warnings, "Ninguno."),
        "LO QUE HEMOS COMPROBADO Y FUNCIONA\n" + _bullets(findings["ok"], "Nada más que añadir."),
    ]
    if extra:
        parts.append(extra)
    parts += [HONESTY, SIGNATURE]
    return subject, "\n\n".join(parts) + "\n"


def _local_period(at: Optional[str], tz: ZoneInfo) -> str:
    try:
        return datetime.fromisoformat(str(at)).astimezone(tz).strftime("%Y-%m")
    except ValueError:
        return ""


def month_stats(history: dict, period: str, tz: ZoneInfo, daily_key: str) -> dict:
    """The month's runs and, per daily check, how many days passed and failed."""
    runs = [r for r in history.get("runs", []) if _local_period(r.get("at"), tz) == period]
    incidents = [r for r in runs if not r.get("all_up")]
    per_check: dict[str, dict] = {}
    for entry in history.get(daily_key, []):
        if not str(entry.get("date", "")).startswith(period) or entry.get("status", "done") != "done":
            continue
        for name, status in (entry.get("checks") or {}).items():
            row = per_check.setdefault(name, {"pass": 0, "fail": 0, "last_fail": None})
            if status in ("pass", "fail"):
                row[status] += 1
            if status == "fail":
                row["last_fail"] = entry["date"]
    return {"runs": len(runs), "up": len(runs) - len(incidents), "incidents": len(incidents),
            "last_incident": incidents[-1]["at"] if incidents else None, "checks": per_check}


def _check_line(label: str, row: dict) -> Optional[str]:
    days = row["pass"] + row["fail"]
    if not days:
        return None
    if not row["fail"]:
        return f"{label}: correcto {'el único día revisado' if days == 1 else f'los {days} días revisados'}."
    return (f"{label}: falló {row['fail']} de {days} {'día' if days == 1 else 'días'} "
            f"(el último, el {es_iso_date(row['last_fail'])}).")


def monthly_email(site: str, period: str, stats: dict, labels: dict[str, str],
                  findings: dict) -> tuple[str, str]:
    month = es_month(period)
    subject = f"Resumen mensual del mantenimiento de tu web — {site} — {month}"
    uptime = es_pct(100.0 * stats["up"] / stats["runs"]) if stats["runs"] else "sin datos"
    incidents = ("ninguna" if not stats["incidents"] else
                 f"{stats['incidents']}, la última el {es_iso_date(stats['last_incident'])}")
    checks = [line for name, label in labels.items()
              if name in stats["checks"] and (line := _check_line(label, stats["checks"][name]))]
    pending = findings["critical"] + findings["warnings"]
    body = "\n\n".join([
        "Hola,",
        f"Este es el resumen del mantenimiento de {site} en {month}.",
        "DISPONIBILIDAD\n"
        f"- Revisiones hechas: {stats['runs']} (una al día).\n"
        f"- La web respondió en {stats['up']} de {stats['runs']} revisiones ({uptime}).\n"
        f"- Incidencias: {incidents}.",
        "PUNTOS CRÍTICOS, DÍA A DÍA\n" + _bullets(checks, "Sin datos de este mes."),
        "PENDIENTE A DÍA DE HOY\n" + _bullets(pending, "Nada."),
        "La disponibilidad es la de las revisiones hechas, una al día; no es una vigilancia "
        "minuto a minuto.",
        SIGNATURE,
    ]) + "\n"
    return subject, body


# ── once per day, once per month ────────────────────────────────────────────

# Nothing left Hermes for these: a run after the operator fixes the setting may still send today.
NOT_ATTEMPTED = ("no_recipient", "invalid_recipient", "smtp_not_configured")


def stamped(history: dict, kind: str, period: str) -> bool:
    return any(e.get("kind") == kind and e.get("period") == period and e.get("status") != "not_attempted"
               for e in history.get(HISTORY_KEY, []))


def previous_period(local_now: datetime) -> str:
    return (local_now.date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def send_once(history: dict, kind: str, period: str, mail: tuple[str, str], operator_copy: bool,
               send: Send, save: Callable[[], None]) -> dict:
    entry = {"kind": kind, "period": period, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
             "status": "sending"}
    history[HISTORY_KEY] = (history.get(HISTORY_KEY) or [])[-(HISTORY_KEEP - 1):] + [entry]
    save()
    result = send(mail[0], mail[1], operator_copy)
    status = "sent" if result.get("sent") else (
        "not_attempted" if result.get("error") in NOT_ATTEMPTED else "failed")
    entry.update(status=status, error=result.get("error"))
    save()
    return {**result, "kind": kind, "period": period, "subject": mail[0]}


def record_daily(history: dict, key: str, local_date: str, checks: dict) -> None:
    """Today's critical-point statuses, one entry per local day (the last run of the day wins)."""
    entries = [e for e in history.get(key, []) if e.get("date") != local_date]
    failed = [name for name, status in checks.items() if status == "fail"]
    history[key] = (entries + [{"date": local_date, "status": "done", "checks": dict(checks),
                                "failed": failed}])[-HISTORY_KEEP:]


def deliver(history: dict, *, site: str, local_now: datetime, tz: ZoneInfo, tz_name: str,
            findings: dict, labels: dict[str, str], daily_key: str, send: Send,
            save: Callable[[], None], extra: str = "") -> dict:
    """Send what is due today: ``{"daily": result | None, "monthly": result | None}``.

    None means that e-mail was not due (already sent, or a month with no runs to sum up).
    """
    out: dict[str, Optional[dict]] = {"daily": None, "monthly": None}
    today = local_now.date().isoformat()
    if not stamped(history, "daily", today):
        mail = daily_email(site, local_now, tz_name, findings, extra)
        out["daily"] = send_once(history, "daily", today, mail, bool(findings["critical"]), send, save)
    period = previous_period(local_now)
    stats = month_stats(history, period, tz, daily_key)
    if stats["runs"] and not stamped(history, "monthly", period):
        mail = monthly_email(site, period, stats, labels, findings)
        out["monthly"] = send_once(history, "monthly", period, mail, True, send, save)
    return out
