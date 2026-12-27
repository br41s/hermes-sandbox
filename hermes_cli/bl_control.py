"""``/control``: the owner's single page over what is otherwise spread out (fork-owned).

Read-only: what is wrong now, how each publishing switch is set, how every agent is doing, each
customer's settings and services, the OpenRouter spend against its caps, limits and models. The
Webapp and the panel show it in a frame, under their own menu entry (``plugins/control``). It reads local files only and never writes: the spend comes from the hourly
watcher's ``last-sweep.json``.

It stays behind the panel's login: never add it to the dashboard-auth public allowlist. No
JavaScript, every dynamic value is escaped, and no key is ever shown. A store that cannot be read
is said to be unreadable, never shown as empty.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional

import hermes_yaml as yaml
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from hermes_cli import bl_offboarding as off
from hermes_cli.bl_status import (
    _HEADERS,
    _MADRID,
    _STYLE,
    STALE_SWEEP_SECONDS,
    _age,
    _e,
    _iso_ts,
    _load_sweep,
    _time,
    nav,
    open_orders,
)
from hermes_cli.config import read_user_config_raw
from hermes_cli.fork_ext.env_pins import is_rented_tenant
from hermes_cli.profile_env import load_env_file
from hermes_cli.web_server_surface import surface
from hermes_constants import get_hermes_home
from tools.site_adapters.writing_pace import CAP_ENV, SOFT_START_DAYS, SOFT_START_MAX, START_ENV

_log = logging.getLogger(__name__)

router = APIRouter()

PATH = "/control"
AGENTS_PATH = f"{PATH}/agentes"
WINDOW_DAYS = 7
MAX_ERROR_CHARS = 220
_PAGE_STYLE = """
main{max-width:60rem}
.scroll{overflow-x:auto}
.tag{display:inline-block;padding:.1rem .5rem;border-radius:.75rem;font-size:.8rem;background:#eeeae4;color:#4d473f}
.tag.ok{background:#d9efdd;color:#1f5a2f}
.tag.warn{background:#fdeeb5;color:#6f4a08}
.tag.bad{background:#f9d3d3;color:#8f1414}
td small{display:block}
summary{cursor:pointer;margin:.6rem 0}
"""


def _tag(kind: str, text: str) -> str:
    return f'<span class="tag {kind}">{_e(text)}</span>'


def _muted(text: Any) -> str:
    return f'<small class="muted">{_e(text)}</small>' if text else ""


def _table(head: tuple[str, ...], rows: list[str]) -> str:
    cells = "".join(f"<th>{_e(h)}</th>" for h in head)
    return f'<div class="scroll"><table><thead><tr>{cells}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


# ── what is wrong now ───────────────────────────────────────────────────────

def _section_now(now: float, sweep: dict) -> str:
    parts = ["<h2>Ahora mismo</h2>"]
    at = _iso_ts(sweep.get("at"))
    incidents = sweep.get("incidents")
    count = len(incidents) if isinstance(incidents, list) else 0
    if at is None or now - at > STALE_SWEEP_SECONDS:
        seen = f"no pasa desde {_time(at)} ({_age(now - at)})" if at else "todavía no ha pasado"
        parts.append(f'<p class="box bad">El vigilante {_e(seen)}, así que puede haber fallos sin ver.</p>')
    if count:
        noun = "incidencia abierta" if count == 1 else "incidencias abiertas"
        parts.append(f'<p class="box bad">{count} {noun}. <a href="/estado">Ver el detalle</a></p>')
    elif at is not None and now - at <= STALE_SWEEP_SECONDS:
        parts.append(f'<p class="box ok">Sin incidencias (última revisión {_e(_time(at))}).</p>')
    pending = len(open_orders())
    if pending:
        noun = "pedido pagado sin terminar" if pending == 1 else "pedidos pagados sin terminar"
        parts.append(f'<p class="box warn">{pending} {noun}. <a href="/estado">Verlos</a></p>')
    try:
        leaving = len(off.load()["cases"])
    except RuntimeError:
        parts.append('<p class="box bad">No he podido leer las bajas de clientes.</p>')
    else:
        if leaving:
            noun = "cliente dándose de baja" if leaving == 1 else "clientes dándose de baja"
            parts.append(f'<p class="box warn">{leaving} {noun}. <a href="/bajas">Verlos</a></p>')
    return "".join(parts)


# ── switches ────────────────────────────────────────────────────────────────

def _live(value: str) -> tuple[str, str]:
    return ("ok", "Encendido") if value.lower() == "live" else ("warn", "En pruebas: prepara, no publica")


def _on(value: str) -> tuple[str, str]:
    return ("ok", "Encendido") if value.lower() == "on" else ("", "Apagado")


def _seo_mail(value: str) -> tuple[str, str]:
    known = {"on": ("ok", "Encendido"), "preview": ("warn", "En pruebas: solo te llega a ti")}
    return known.get(value.lower(), ("", "Apagado"))


def _whatsapp(value: str) -> tuple[str, str]:
    """As ``bl_connect/whatsapp.py`` ``_offered`` reads it: a word for everyone, or order ids."""
    values = re.findall(r"[^\s,]+", value)
    words = {v.lower() for v in values}
    if "on" in words:
        return "ok", "Encendido para todos"
    orders = sum(v.lower() != "messages" for v in values)
    also = f"; mensajes y llamadas para {orders} pedido(s)" if orders else ""
    if "messages" in words:
        return "ok", f"Mensajes para todos{also}"
    return ("warn", f"Solo para {orders} pedido(s)") if orders else ("", "Apagado")


# (name, what it does, how the value reads, whether the main .env wins over the service env).
# The last one follows the code that acts on it: a job reads its scope, the other two os.environ.
SWITCHES = (
    ("SHORTS_PUBLISH_MODE", "Publicar los shorts en YouTube", _live, True),
    ("META_PUBLISH_MODE", "Publicar en Facebook e Instagram", _live, True),
    ("SOCIAL_REPLY_MODE", "Responder comentarios", _live, True),
    ("SOCIAL_DM_MODE", "Enviar el mensaje privado a quien comenta la palabra clave", _live, True),
    ("SEO_CUSTOMER_MAIL", "Correo mensual de SEO a los clientes", _seo_mail, False),
    ("BL_WHATSAPP_CONNECT", "Que los clientes conecten su WhatsApp", _whatsapp, False),
    ("GSC_CUSTOMER_SIGNIN", "Que los clientes den acceso a Search Console con un botón", _on, False),
)

# (name, what it limits, what the code uses when it is unset). A test holds the defaults to the code.
LIMITS = (
    ("FLOW_MAX_PER_DAY", "Shorts de Flow publicados al día", "2"),
    ("FLOW_PACK_LANGS", "Idiomas de los guiones de Flow", "es,en"),
    ("SHORTS_YOUTUBE_PRIVACY", "Visibilidad de los shorts en YouTube", "public"),
    ("SHORTS_CRITIC", "Crítico que puntúa el arranque de cada short", "on"),
    ("SHORTS_CRITIC_MIN", "Nota mínima que pide el crítico, sobre 10", "7"),
    ("SOCIAL_REPLIES_MAX_PER_DAY", "Respuestas a comentarios al día", "15"),
    ("SOCIAL_DMS_MAX_PER_DAY", "Mensajes privados al día", "10"),
    ("HERMES_CRON_MAX_RUNTIME", "Segundos que puede durar un agente", "1800"),
)


def _setting(dotenv: dict, name: str, scoped: bool = True) -> str:
    return str((scoped and dotenv.get(name)) or os.environ.get(name) or "").strip()


def _section_switches(home: Path) -> str:
    dotenv = load_env_file(home / ".env")
    rows = []
    for name, what, read, scoped in SWITCHES:
        kind, text = read(_setting(dotenv, name, scoped))
        rows.append(f"<tr><td>{_e(what)}<small><code>{_e(name)}</code></small></td><td>{_tag(kind, text)}</td></tr>")
    return ("<h2>Interruptores</h2>" + _table(("Qué hace", "Cómo está"), rows)
            + '<p class="muted">Por ahora se cambian en Coolify, y hay que parar y arrancar Hermes.</p>')


def _section_limits(home: Path) -> str:
    dotenv = load_env_file(home / ".env")
    rows = []
    for name, what, default in LIMITS:
        value = _setting(dotenv, name)
        shown = _e(value) if value else f'{_e(default)} <small class="muted">el de fábrica</small>'
        rows.append(f"<tr><td>{_e(what)}<small><code>{_e(name)}</code></small></td><td>{shown}</td></tr>")
    return "<h2>Límites y ajustes</h2>" + _table(("Qué es", "Valor"), rows)


# ── models ──────────────────────────────────────────────────────────────────

def _model_name(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("default") or value.get("model")
    return str(value or "—")


def _section_models(home: Path) -> str:
    profiles = home / "profiles"
    folders = [("principal", home)] + (
        [(p.name, p) for p in sorted(profiles.iterdir())] if profiles.is_dir() else [])
    rows = []
    for name, folder in folders:
        path = folder / "config.yaml"
        try:
            config = read_user_config_raw(path)
            if not config:
                continue
            main, spare = _model_name(config.get("model")), _model_name(config.get("fallback_model"))
        except NotADirectoryError:
            continue
        except (OSError, ValueError, AttributeError, yaml.YAMLError):
            main, spare = "no se puede leer", "—"
        rows.append(f"<tr><td>{_e(name)}</td><td>{_e(main)}</td><td>{_e(spare)}</td></tr>")
    dotenv = load_env_file(home / ".env")
    extra = "".join(f"<li>{_e(what)}: {_e(_setting(dotenv, name) or 'el de fábrica')} <code>{_e(name)}</code></li>"
                    for name, what in (("OPENROUTER_IMAGE_MODEL", "Imágenes"), ("AUXILIARY_VISION_MODEL", "Ver imágenes"),
                                       ("SHORTS_CRITIC_MODEL", "Crítico de los shorts")))
    return ("<h2>Modelos</h2>" + _table(("Perfil", "Modelo", "Repuesto"), rows) + f"<ul>{extra}</ul>"
            + '<p class="muted">Un agente con modelo propio lo lleva escrito en la lista de agentes.</p>')


# ── agents ──────────────────────────────────────────────────────────────────

class Agent(NamedTuple):
    profile: str
    job: dict
    state: str
    runs: Counter
    readable: bool  # False when the store's run history could not be read


def _stores(home: Path) -> list[tuple[str, Path]]:
    profiles = home / "profiles"
    found = [("principal", home)]
    if profiles.is_dir():
        found += [(p.name, p) for p in sorted(profiles.iterdir())]
    return [(name, path) for name, path in found if (path / "cron" / "jobs.json").is_file()]


def _runs(store: Path, now: float) -> Optional[dict[str, Counter]]:
    """``{job: runs by status}`` of the last days; None when the history cannot be read."""
    db = store / "cron" / "executions.db"
    if not db.is_file():
        return {}
    found: dict[str, Counter] = {}
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)) as conn:
            # julianday() because a store stamps its runs in its own profile's time zone.
            for job_id, status, count in conn.execute(
                    "SELECT job_id, status, COUNT(*) FROM executions WHERE status IN ('claimed','running') "
                    "OR julianday(claimed_at) >= julianday(?, 'unixepoch') GROUP BY job_id, status",
                    (now - WINDOW_DAYS * 86400,)):
                found.setdefault(job_id, Counter())[status] = count
    except sqlite3.Error:
        _log.warning("Could not read %s", db, exc_info=True)
        return None
    return found


def agents(home: Path, now: float) -> tuple[list[Agent], list[str]]:
    """Every agent of every store, and the stores whose list could not be read."""
    from cron.jobs import effective_job_state

    found, unreadable = [], []
    for profile, store in _stores(home):
        try:
            data = json.loads((store / "cron" / "jobs.json").read_text(encoding="utf-8-sig"), strict=False)
            jobs = data["jobs"] if isinstance(data, dict) else data
            jobs = [j for j in jobs if isinstance(j, dict)]
        except (OSError, ValueError, KeyError, TypeError):
            unreadable.append(profile)
            continue
        runs = _runs(store, now)
        found += [Agent(profile, job, effective_job_state(job), (runs or {}).get(str(job.get("id")), Counter()),
                        runs is not None) for job in jobs]
    return found, unreadable


def _error(agent: Agent) -> str:
    return str(agent.job.get("last_error") or agent.job.get("last_delivery_error") or "")


def _health(agent: Agent) -> tuple[int, str, str]:
    """``(order, tag, words)``: what needs looking at comes first."""
    if agent.runs["running"]:
        return 2, "ok", "Trabajando"
    if agent.runs["claimed"]:
        return 2, "", "En cola"
    if agent.state == "error" or agent.job.get("last_error") or agent.job.get("last_status") in ("error", "interrupted"):
        return 0, "bad", "Falló"
    if agent.job.get("last_delivery_error"):
        return 1, "warn", "No pudo entregar"
    if not agent.job.get("last_run_at"):
        return 3, "", "Sin estrenar"
    return 4, "ok", "Bien"


def _when(value: Any) -> str:
    ts = _iso_ts(value)
    return _time(ts) if ts is not None else "—"


def _agent_row(agent: Agent) -> str:
    from agent.redact import redact_sensitive_text

    _order, kind, words = _health(agent)
    error = ""
    if kind in ("bad", "warn") and _error(agent):
        text = redact_sensitive_text(_error(agent), force=True)
        error = f"<small>{_e(text[:MAX_ERROR_CHARS])}{'…' if len(text) > MAX_ERROR_CHARS else ''}</small>"
    done = agent.runs["completed"]
    failed = agent.runs["failed"] + agent.runs["unknown"]
    week = f"{done} bien, {failed} mal" if agent.readable else "no se puede leer"
    owner = agent.profile + (f" · {agent.job['model']}" if agent.job.get("model") else "")
    return (f"<tr><td>{_e(agent.job.get('name') or agent.job.get('id'))}{_muted(owner)}</td>"
            f"<td>{_tag(kind, words)}{error}</td><td>{_e(_when(agent.job.get('last_run_at')))}</td>"
            f"<td>{_e(_when(agent.job.get('next_run_at')))}</td><td>{_e(week)}</td></tr>")


def _active(found: list[Agent]) -> list[Agent]:
    return sorted((a for a in found if a.state not in ("paused", "completed")),
                  key=lambda a: (_health(a)[0], a.profile, str(a.job.get("name") or "")))


def _failing(found: list[Agent]) -> list[Agent]:
    return [a for a in _active(found) if _health(a)[0] < 2]


def _unreadable(names: list[str]) -> str:
    return "".join(f'<p class="box bad">No he podido leer los agentes de {_e(name)}.</p>' for name in names)


def _count(found: list[Agent]) -> str:
    active, failing = _active(found), _failing(found)
    paused = sum(a.state == "paused" for a in found)
    return (f'<p class="box {"bad" if failing else "ok" if active else "muted"}">Activos: {len(active)} · '
            f"Con problemas en su última ejecución: {len(failing)} · En pausa: {paused}</p>")


def _agent_table(rows: list[Agent]) -> str:
    return _table(("Agente", "Cómo va", "Última vez", "Próxima", f"Últimos {WINDOW_DAYS} días"),
                  [_agent_row(a) for a in rows]) if rows else ""


def _section_agents(found: list[Agent], unreadable: list[str]) -> str:
    """The summary on the first page: only the ones that need looking at."""
    return ("<h2>Agentes</h2>" + _unreadable(unreadable) + _count(found) + _agent_table(_failing(found))
            + f'<p><a href="{AGENTS_PATH}">Ver todos, cliente a cliente</a></p>')


def _agent_group(title: str, note: str, found: list[Agent]) -> str:
    paused = "".join(f"<li>{_e(a.job.get('name') or a.job.get('id'))} {_muted(a.job.get('paused_reason'))}</li>"
                     for a in found if a.state == "paused")
    return (f"<h2>{_e(title)}</h2>{_muted(note)}{_count(found)}" + _agent_table(_active(found))
            + (f"<details><summary>En pausa</summary><ul>{paused}</ul></details>" if paused else ""))


def render_agents(now: float, home: Path, cron_href: str = "/cron") -> str:
    """``/control/agentes``: every agent under the customer it works for, then BigLobster's own."""
    found, unreadable = agents(home, now)
    rented = customers(home)
    groups = [_agent_group(c.env.get("CUSTOMER_NAME") or c.profile, c.env.get("BL_SITE_URL") or "No se puede leer su ficha",
                           [a for a in found if a.profile == c.profile]) for c in rented]
    names = {c.profile for c in rented}
    own = dict.fromkeys(a.profile for a in found if a.profile not in names)
    groups += [_agent_group(f"Perfil {name}", "", [a for a in found if a.profile == name]) for name in own]
    body = (_unreadable(unreadable) + "".join(groups)
            # A page of the app around the frame, so it opens in the whole window.
            + f'<p class="muted">Para pausarlos o cambiarlos: <a href="{cron_href}" target="_top">tareas programadas</a>.</p>')
    return _document(AGENTS_PATH, "Agentes, cliente a cliente", now, body)


# ── customers ───────────────────────────────────────────────────────────────

def _pace(env: dict, today: date) -> str:
    """New posts a week, as ``writing_pace.weekly_cap`` decides it for the profile."""
    raw = str(env.get(CAP_ENV) or "").strip()
    if not raw:
        return "sin tope"
    try:
        chosen = max(1, int(raw))
    except ValueError:
        chosen = SOFT_START_MAX
    try:
        until = date.fromisoformat(str(env.get(START_ENV) or "").strip()) + timedelta(days=SOFT_START_DAYS - 1)
    except ValueError:
        return str(chosen)
    if today <= until and chosen > SOFT_START_MAX:
        return f"{SOFT_START_MAX} hasta el {until:%d/%m}, luego {chosen}"
    return str(chosen)


class Customer(NamedTuple):
    profile: str
    env: dict  # empty when the profile's .env could not be read


def customers(home: Path) -> list[Customer]:
    """The rented profiles."""
    profiles = home / "profiles"
    found = []
    for folder in sorted(p for p in profiles.iterdir() if p.is_dir()) if profiles.is_dir() else []:
        try:
            if is_rented_tenant(folder / ".env"):
                found.append(Customer(folder.name, load_env_file(folder / ".env")))
        except (OSError, ValueError):
            found.append(Customer(folder.name, {}))
    return found


def _section_customers(home: Path, now: float, found: list[Agent]) -> str:
    today = datetime.fromtimestamp(now, _MADRID).date()
    rows = []
    for profile, env in customers(home):
        name = env.get("CUSTOMER_NAME") or profile
        if not env.get("BL_SITE_URL"):
            rows.append(f'<tr class="bad"><td>{_e(name)}</td><td colspan="3">No se puede leer su ficha</td></tr>')
            continue
        mine = [a for a in found if a.profile == profile]
        failing = len(_failing(mine))
        draft = str(env.get("SITE_PUBLISH_MODE") or "").strip().lower() == "draft"
        rows.append(f"<tr><td>{_e(name)}{_muted(env['BL_SITE_URL'])}</td>"
                    f"<td>{'En borrador' if draft else 'Directo'}</td><td>{_e(_pace(env, today))}</td>"
                    f"<td>{len(_active(mine))}{' ' + _tag('bad', f'{failing} con problemas') if failing else ''}</td></tr>")
    if not rows:
        return '<h2>Clientes con agentes</h2><p class="muted">Ninguno.</p>'
    return "<h2>Clientes con agentes</h2>" + _table(
        ("Cliente", "Artículos nuevos", "Artículos por semana", "Agentes activos"), rows)


_SERVICES = (("Chat", "bl_chat_setup.json", "chats"), ("Recepcionista", "bl_voice_setup.json", "voices"),
             ("WhatsApp", "bl_whatsapp_setup.json", "numbers"))
_SERVICE_STATES = {
    "live": ("ok", "En marcha"), "connected": ("ok", "Conectado"), "created": ("warn", "Falta ponerlo en su web"),
    "needs_number": ("warn", "Falta su número"), "testing": ("warn", "Falta la llamada de prueba"),
    "blocked": ("bad", "Atascado"), "failed": ("bad", "Falló"),
}


def _section_services(home: Path) -> str:
    """Each customer's chat, receptionist and WhatsApp, from the records the connect page keeps."""
    rows, problems = [], []
    for label, filename, key in _SERVICES:
        try:
            records = json.loads((home / filename).read_text(encoding="utf-8-sig"))[key]
            records = [r for r in records.values() if isinstance(r, dict)]
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            problems.append(f'<p class="box bad">No he podido leer los datos de {_e(label)}.</p>')
            continue
        for rec in records:
            kind, words = _SERVICE_STATES.get(str(rec.get("status")), ("", "Preparándose"))
            rows.append(f"<tr><td>{_e(rec.get('company_name') or rec.get('profile') or 'sin nombre')}</td><td>{_e(label)}</td>"
                        f"<td>{_tag(kind, words)}</td><td>{_e(rec.get('number') or '—')}</td></tr>")
    table = _table(("Cliente", "Servicio", "Cómo está", "Número"), rows) if rows else '<p class="muted">Ninguno.</p>'
    return "<h2>Chat y teléfono de clientes</h2>" + "".join(problems) + table


# ── spend ───────────────────────────────────────────────────────────────────

_RESETS = {"daily": "al día", "weekly": "a la semana", "monthly": "al mes"}


def _money(value: Any) -> str:
    return f"{value:.2f} $" if isinstance(value, (int, float)) else "—"


def _section_spend(sweep: dict) -> str:
    parts = ["<h2>Gasto de OpenRouter</h2>"]
    records = sweep.get("openrouter")
    records = [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []
    if not records:
        parts.append('<p class="box muted">Aún no hay datos: los trae el vigilante en su revisión de cada hora.</p>')
        return "".join(parts)
    rows = []
    for record in records:
        holders = ["principal" if h == "main" else str(h) for h in record.get("holders") or []]
        who = ", ".join(holders[:4]) + (f" y {len(holders) - 4} más" if len(holders) > 4 else "")
        limit, left = record.get("limit"), record.get("limit_remaining")
        if record.get("refused"):
            state, cap = _tag("bad", "OpenRouter rechaza la clave"), "—"
        elif not record.get("answered"):
            state, cap = _tag("warn", "No contestó"), "—"
        elif not isinstance(limit, (int, float)):
            state, cap = _tag("", "Sin tope"), "sin tope"
        else:
            cap = f"{_money(limit)} {_RESETS.get(str(record.get('limit_reset')), 'en total')}"
            low = isinstance(left, (int, float)) and left <= limit * 0.2
            kind = "bad" if isinstance(left, (int, float)) and left <= 0 else "warn" if low else "ok"
            state = _tag(kind, f"Quedan {_money(max(left, 0) if isinstance(left, (int, float)) else None)}")
        rows.append(f"<tr><td>{_e(who)}</td><td>{state}</td><td>{_e(cap)}</td>"
                    f"<td>{_e(_money(record.get('usage_daily')))}</td><td>{_e(_money(record.get('usage_weekly')))}</td>"
                    f"<td>{_e(_money(record.get('usage_monthly')))}</td></tr>")
    parts.append(_table(("Quién usa la clave", "Estado", "Tope", "Hoy", "Semana", "Mes"), rows))
    parts.append(f'<p class="muted">Leído el {_e(_when(sweep.get("at")))}.</p>')
    return "".join(parts)


_ELSEWHERE = """<h2>Lo que sigue fuera</h2><ul>
<li>Tope diario de gasto y voces de los shorts:
<a href="https://github.com/br41s/hermes-sandbox/settings/variables/actions" target="_blank" rel="noopener">variables de GitHub</a>.</li>
<li>Topes de cada clave: <a href="https://openrouter.ai/settings/keys" target="_blank" rel="noopener">OpenRouter</a>.</li>
<li>Gasto de la voz de Ali: <a href="https://aistudio.google.com/" target="_blank" rel="noopener">Google AI Studio</a>. Su guion está en Dograh.</li>
<li>Claves y contraseñas: Coolify.</li></ul>"""


class Facts(NamedTuple):
    now: float
    home: Path
    sweep: dict
    agents: list[Agent]
    unreadable: list[str]


# The page, top to bottom. Moving a section is moving its line.
SECTIONS: tuple[Callable[[Facts], str], ...] = (
    lambda f: _section_now(f.now, f.sweep),
    lambda f: _section_switches(f.home),
    lambda f: _section_agents(f.agents, f.unreadable),
    lambda f: _section_customers(f.home, f.now, f.agents),
    lambda f: _section_services(f.home),
    lambda f: _section_spend(f.sweep),
    lambda f: _section_limits(f.home),
    lambda f: _section_models(f.home),
    lambda f: _ELSEWHERE,
)


def _document(path: str, title: str, now: float, body: str) -> str:
    return ('<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f'<title>{_e(title)}</title><style>{_STYLE}{_PAGE_STYLE}</style></head><body><main>'
            f'{nav(path)}<h1>{_e(title)}</h1><p class="muted">Generado {_e(_time(now))}, hora de Madrid. Solo para ver.</p>'
            f"{body}</main></body></html>")


def render(now: float, home: Path) -> str:
    found, unreadable = agents(home, now)
    facts = Facts(now, home, _load_sweep(home), found, unreadable)
    return _document(PATH, "Control", now, "".join(section(facts) for section in SECTIONS))


# Not async: they open every store's database, so FastAPI runs them off the event loop.
@router.get(PATH)
def control() -> HTMLResponse:
    return HTMLResponse(render(time.time(), get_hermes_home()), headers=_HEADERS)


@router.get(AGENTS_PATH)
def control_agents(request: Request) -> HTMLResponse:
    # The Webapp's routes live after the ``#``; the panel's are plain paths.
    cron = "/#/cron" if surface(request.app.state) == "webapp" else "/cron"
    return HTMLResponse(render_agents(time.time(), get_hermes_home(), cron), headers=_HEADERS)
