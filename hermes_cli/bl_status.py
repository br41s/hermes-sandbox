"""Owner status page ``/estado`` (fork-owned).

Read-only HTML for the owner: what is wrong right now (incidents from the hourly
watcher, the site pool and its runner, paid orders still waiting for the
customer), rendered with no network calls from local files under HERMES_HOME.
Every dynamic value is escaped with ``html.escape`` and the page has no
JavaScript. It stays behind the panel's Nous OAuth gate; never add it to the
dashboard-auth public allowlist.
"""

from __future__ import annotations

import html
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops
from hermes_cli.bl_connect import notices
from hermes_cli.bl_connect.routes import _SECURITY_HEADERS
from hermes_constants import get_hermes_home
from tools.bl_site_backup import STALE_HOURS

router = APIRouter()

# The owner's pages may be framed by the panel and the Webapp themselves (plugins/control), nothing else.
# Never the connect page's ``no-referrer``: a browser then sends a form with ``Origin: null``, which
# the login gate refuses for a signed-in owner before the request gets here (2026-12-23).
_HEADERS = {
    **_SECURITY_HEADERS,
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": _SECURITY_HEADERS["Content-Security-Policy"].replace(
        "frame-ancestors 'none'", "frame-ancestors 'self'"),
}
STALE_SWEEP_SECONDS = 7200
_MADRID = ZoneInfo("Europe/Madrid")

_STYLE = """
body{margin:0;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;background:#f6f3ee;color:#1d1b19}
main{max-width:48rem;margin:0 auto;padding:2rem 1.25rem 3rem}
h1{font-size:1.5rem;line-height:1.2;margin:0 0 .25rem}
h2{font-size:1.15rem;margin:2rem 0 .5rem}
.box{padding:.6rem .8rem;border-radius:8px;border-left:4px solid #6b645c;background:#fff;margin:.5rem 0}
.box.ok{background:#ecf7ee;border-left-color:#2f7d43}
.box.warn{background:#fff7d6;border-left-color:#b7791f}
.box.bad{background:#fdeaea;border-left-color:#b91c1c}
.box.muted{background:#eeeae4;border-left-color:#6b645c;color:#6b645c}
.muted,small{color:#6b645c}
.card{background:#fff;border-radius:10px;padding:.9rem 1rem;margin:.6rem 0;box-shadow:0 1px 2px rgba(0,0,0,.08)}
pre{white-space:pre-wrap;word-break:break-word;background:#f6f3ee;padding:.6rem;border-radius:6px;font-size:.85rem}
table{border-collapse:collapse;width:100%;background:#fff;margin:.5rem 0}
th,td{text-align:left;padding:.4rem .6rem;border-bottom:1px solid #e4ded5;font-size:.9rem}
tr.bad td{background:#fdeaea}
code{font-size:.9em}
li{margin:.35rem 0}
footer{margin-top:2rem}
nav{display:flex;flex-wrap:wrap;gap:.25rem 1rem;margin:0 0 1.25rem;font-size:.95rem}
nav b{color:#1d1b19}
"""

# The owner's pages. They are read in a frame (plugins/control), so moving between them keeps the menu.
_PAGES = (("/control", "Control"), ("/control/agentes", "Agentes"), ("/control/metricas", "Métricas"), ("/control/webs", "Webs"),
          ("/control/gasto", "Gasto"), ("/control/ajustes", "Ajustes"), ("/control/desplegar", "Despliegues"), ("/estado", "Estado"),
          ("/reglas", "Reglas"), ("/bajas", "Bajas"))


def nav(current: str) -> str:
    """The links between the owner's pages, on top of each one."""
    return "<nav>" + "".join(
        f"<b>{label}</b>" if path == current else f'<a href="{path}">{label}</a>'
        for path, label in _PAGES) + "</nav>"


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _time(ts: float) -> str:
    return datetime.fromtimestamp(ts, _MADRID).strftime("%d/%m %H:%M")


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days = seconds // 86400
    if days >= 1:
        return f"hace {days} d"
    hours = seconds // 3600
    if hours >= 1:
        return f"hace {hours} h"
    return f"hace {seconds // 60} min"


def _iso_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)
    return ts.timestamp()


def _load_sweep(home: Path) -> dict:
    try:
        data = json.loads((home / "incidents" / "last-sweep.json").read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _section_incidents(now: float, home: Path) -> str:
    data = _load_sweep(home)
    at_ts = _iso_ts(data.get("at"))
    raw_incidents = data.get("incidents")
    incidents = [i for i in raw_incidents if isinstance(i, dict)] \
        if isinstance(raw_incidents, list) else []
    dependency_alerts = data.get("dependency_alerts")
    parts = ["<h2>Incidencias</h2>"]
    if at_ts is None:
        parts.append('<p class="box warn">El vigilante todavía no ha guardado ninguna pasada.</p>')
    else:
        age = now - at_ts
        stale = age > STALE_SWEEP_SECONDS
        if stale:
            parts.append(
                f'<p class="box bad">El vigilante no ha pasado desde {_e(_time(at_ts))} '
                f'({_e(_age(age))}): revisa el job incident-watcher.</p>'
            )
        if incidents:
            for incident in incidents:
                parts.append(
                    '<div class="card">'
                    f'<strong>{_e(incident.get("title"))}</strong> '
                    f'<small class="muted">{_e(incident.get("kind"))}</small>'
                    f'<pre>{_e(incident.get("detail"))}</pre>'
                    f'<small>{_e(incident.get("handoff"))}</small>'
                    "</div>"
                )
        elif not stale:
            parts.append(
                f'<p class="box ok">Todo en orden (última pasada {_e(_time(at_ts))}).</p>'
            )
    if isinstance(dependency_alerts, int) and dependency_alerts > 0:
        parts.append(
            f'<p class="muted">Avisos de dependencias abiertos: {_e(dependency_alerts)}</p>'
        )
    return "".join(parts)


def _section_pool(now: float) -> str:
    st = bl_site_ops.status()
    free = int(st.get("free") or 0)
    total = int(st.get("total") or 0)
    target = bl_site_ops.POOL_TARGET_FREE
    cap = bl_site_ops.POOL_CAP
    cls = "bad" if free == 0 else "warn" if free < target else "ok"
    parts = [
        "<h2>Pool de webs</h2>",
        f'<p class="box {cls}">Libres: {_e(free)} de {_e(total)} '
        f"(objetivo {_e(target)}, máximo {_e(cap)})</p>",
    ]
    if not os.environ.get(bl_site_ops.SECRET_ENV_VAR, "").strip():
        parts.append('<p class="box muted">Runner sin configurar (reposición a mano)</p>')
    else:
        seen = st.get("runner_seen_at")
        if isinstance(seen, (int, float)) and not isinstance(seen, bool) \
                and now - seen <= bl_site_ops.RUNNER_SILENT_SECONDS:
            parts.append(f'<p class="box ok">Runner conectado {_e(_age(now - seen))}</p>')
        elif isinstance(seen, (int, float)) and not isinstance(seen, bool):
            parts.append(
                f'<p class="box bad">El runner no se ha conectado desde {_e(_time(seen))} '
                f"({_e(_age(now - seen))}).</p>"
            )
        else:
            parts.append('<p class="box bad">El runner no se ha conectado todavía.</p>')

    task = st.get("task")
    if isinstance(task, dict) and task:
        fields = " · ".join(_e(task.get(k)) for k in ("type", "id", "status"))
        handed_at = task.get("handed_at")
        age_suffix = ""
        if isinstance(handed_at, (int, float)) and not isinstance(handed_at, bool):
            age_suffix = f" ({_e(_age(now - handed_at))})"
        parts.append(f"<p>Tarea: {fields}{age_suffix}</p>")

    failures = int(st.get("failures") or 0)
    if failures > 0:
        parts.append(f'<p class="box bad">Fallos seguidos: {_e(failures)}</p>')

    instances = rental._load_state(rental.INSTANCES_FILENAME).get("instances") or []
    entries = [e for e in instances if isinstance(e, dict)]
    if entries:
        has_order = any(e.get("order_id") for e in entries)
        head = "<tr><th>Web</th><th>Estado</th>" + ("<th>Pedido</th>" if has_order else "") + "</tr>"
        rows = []
        for entry in entries:
            cells = f"<td>{_e(entry.get('site_url'))}</td><td>{_e(entry.get('status'))}</td>"
            if has_order:
                cells += f"<td>{_e(entry.get('order_id'))}</td>"
            rows.append(f"<tr>{cells}</tr>")
        parts.append(f"<table><thead>{head}</thead><tbody>{''.join(rows)}</tbody></table>")
    else:
        parts.append('<p class="muted">Sin instancias.</p>')
    return "".join(parts)


def _section_backups(now: float, home: Path) -> str:
    root = home / "bl-site-backups"
    folders = sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    parts = ["<h2>Copias de seguridad</h2>"]
    if not folders:
        parts.append(
            '<p class="box muted">Todavía no hay copias (las hace Website Maintenance, '
            "una al día).</p>"
        )
        return "".join(parts)
    head = ("<tr><th>Perfil</th><th>Última copia</th><th>Tamaño</th>"
            "<th>Último intento</th></tr>")
    rows = []
    for folder in folders:
        newest = max(folder.glob("bl-site-backup-*.tar.gz"), key=lambda p: p.name,
                     default=None)
        if newest is not None:
            stat_result = newest.stat()
            mtime = stat_result.st_mtime
            last_copy = f"{_time(mtime)} ({_age(now - mtime)})"
            size = f"{stat_result.st_size / (1024 * 1024):.1f} MB"
            stale = now - mtime > STALE_HOURS * 3600
        else:
            last_copy = "ninguna"
            size = "—"
            stale = True
        try:
            data = json.loads((folder / "last.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = None
        attempt = "?"
        if isinstance(data, dict) and data.get("status"):
            attempt = str(data["status"])
            if data.get("error"):
                attempt += f" ({data['error']})"
        row_cls = ' class="bad"' if stale else ""
        cells = (f"<td>{_e(folder.name)}</td><td>{_e(last_copy)}</td>"
                 f"<td>{_e(size)}</td><td>{_e(attempt)}</td>")
        rows.append(f"<tr{row_cls}>{cells}</tr>")
    parts.append(f"<table><thead>{head}</thead><tbody>{''.join(rows)}</tbody></table>")
    return "".join(parts)


def open_orders() -> list[tuple[str, dict]]:
    """Paid orders the customer has not finished connecting, oldest first; our rehearsals are not orders."""
    notices_state = rental._load_state(notices.NOTICES_FILENAME)
    records = notices_state.get("orders", {})
    if not isinstance(records, dict):
        records = {}
    order_states = rental._load_state(rental.ORDERS_FILENAME)
    found = []
    for order_id, record in records.items():
        if not isinstance(record, dict) or notices.is_rehearsal(order_id):
            continue
        if notices._settled(order_states.get(order_id) or {}):
            continue
        found.append((order_id, record))
    return sorted(found, key=lambda item: float(item[1].get("received_at") or 0))


def _section_orders(now: float) -> str:
    waiting = open_orders()
    parts = ["<h2>Pedidos pagados sin terminar</h2>"]
    if not waiting:
        parts.append('<p class="box ok">Ninguno.</p>')
        return "".join(parts)

    items = []
    for order_id, record in waiting:
        agents = [str(a) for a in (record.get("agents") or [])]
        agent_text = ", ".join(agents)
        if not agent_text and record.get("site_launch"):
            agent_text = "web"
        received_at = record.get("received_at")
        days = int((now - float(received_at or now)) // 86400) if received_at else 0
        link_text = "enlace abierto" if record.get("opened_at") else "enlace sin abrir"
        bits = [
            f"<strong>{_e(record.get('client_name'))}</strong>",
            f"<code>{_e(order_id)}</code>",
            _e(agent_text),
            _e(record.get("email")),
            f"día {_e(max(0, days))}",
            _e(link_text),
        ]
        reminded = record.get("reminded") or []
        if reminded:
            bits.append("recordatorios: " + _e(", ".join(f"{h} h" for h in reminded)))
        if record.get("alerted_at"):
            bits.append("<strong>avisado</strong>")
        items.append("<li>" + " · ".join(bits) + "</li>")
    parts.append("<ul>" + "".join(items) + "</ul>")
    return "".join(parts)


def render(now: float, home: Path) -> str:
    body = (
        _section_incidents(now, home)
        + _section_pool(now)
        + _section_backups(now, home)
        + _section_orders(now)
    )
    return (
        '<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex">'
        f"<title>Estado de BigLobster</title><style>{_STYLE}</style></head><body><main>"
        f"{nav('/estado')}<h1>Estado de BigLobster</h1>"
        f'<p class="muted">Generado {_e(_time(now))}</p>'
        f"{body}"
        '<footer><small>Esta página solo lee archivos locales; las incidencias vienen del '
        "vigilante horario.</small></footer>"
        "</main></body></html>"
    )


@router.get("/estado")
async def estado() -> HTMLResponse:
    page = render(time.time(), get_hermes_home())
    return HTMLResponse(page, headers=_HEADERS)
