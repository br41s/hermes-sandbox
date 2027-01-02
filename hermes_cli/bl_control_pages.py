"""``/control``: the owner's dashboard, and the page behind each thing on it (fork-owned).

The first page is to be read at a glance: is anything wrong, how the last 30 days went, what it
costs. Everything on it is a link. A bar of a day opens that day (``/control/dia``), a name opens
its page, a tile opens its list. The Webapp and the panel show it in a frame, under their own menu
entry (``plugins/control``).

Read-only but for the button that opens a customer's panel (``bl_control_panel.py``), local files only and no
JavaScript. It stays behind the panel's login: never add it to
the dashboard-auth public allowlist.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, NamedTuple, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from agent.redact import redact_sensitive_text
from cron.fork_ext.run_days import DAY_ZONE, ledger, stores
from hermes_cli import bl_control as c
from hermes_cli import bl_control_charts as charts
from hermes_cli import bl_control_days as days
from hermes_cli import bl_control_deploy as deploy
from hermes_cli import bl_control_instructions as instructions
from hermes_cli import bl_control_metrics as metrics
from hermes_cli import bl_control_panel as panel
from hermes_cli import bl_control_settings as settings
from hermes_cli import bl_offboarding as off
from hermes_cli import bl_site_ops
from hermes_cli.bl_status import (
    _HEADERS,
    STALE_SWEEP_SECONDS,
    _age,
    _e,
    _iso_ts,
    _load_sweep,
    _time,
    open_orders,
)
from hermes_cli.profile_env import load_env_file
from hermes_cli.web_server_surface import surface
from hermes_constants import get_hermes_home

router = APIRouter()
router.include_router(settings.router)
router.include_router(deploy.router)
router.include_router(metrics.router)
router.include_router(panel.router)

PATH = "/control"
SITES_PATH = f"{PATH}/webs"
SPEND_PATH = f"{PATH}/gasto"
DAY_PATH = f"{PATH}/dia"
MAX_RUNS_A_DAY = 400
AGENT_RUNS = 30
_RESULTS = {
    "completed": ("ok", "Bien"), "failed": ("bad", "Falló"), "unknown": ("bad", "Se cortó"),
    "missed": ("warn", "No llegó a salir"), "cancelled": ("", "Cancelada"),
    "running": ("ok", "Trabajando"), "claimed": ("", "En cola"),
}


class Facts(NamedTuple):
    now: float
    home: Path
    sweep: dict
    agents: list[c.Agent]
    unreadable: list[str]
    history: days.History  # by store
    by_group: days.History
    customers: list[c.Customer]

    def name(self, profile: str) -> str:
        """The customer behind a group, else the group's own name."""
        if profile in c.GROUP_NAMES:
            return c.GROUP_NAMES[profile]
        found = next((x for x in self.customers if x.profile == profile), None)
        return str(found.env.get("CUSTOMER_NAME") or profile) if found else profile.capitalize()

    def of(self, profile: str) -> list[c.Agent]:
        return [a for a in self.agents if a.group == profile]

    def find(self, store: str, job_id: str) -> Optional[c.Agent]:
        return next((a for a in self.agents if a.profile == store and str(a.job.get("id") or "") == job_id), None)

    def group_of(self, store: str, job_id: str) -> str:
        """A job that is gone has no name left to go by, so it stays with its store."""
        agent = self.find(store, job_id)
        return agent.group if agent else c.store_group(store)

    def problems(self, profile: str) -> list[str]:
        """The group's stores that could not be read."""
        return [s for s in c.group_stores(profile) if s in self.unreadable + self.history.unreadable]


def facts(now: float, home: Path) -> Facts:
    found, unreadable = c.agents(home, now)
    history = days.load(home, now)
    names = [name for name, _folder in stores(home)]
    groups = dict.fromkeys([c.OWN, *(c.store_group(name) for name in names if name != c.MAIN), c.MAIN])
    f = Facts(now, home, _load_sweep(home), found, unreadable, history, history, c.customers(home))
    by_group = days.grouped(history, {g: c.group_stores(g) for g in groups}, f.group_of)
    # The main store's two groups are always there; an empty one only takes room.
    shown = {g: runs for g, runs in by_group.runs.items()
             if g not in (c.MAIN, c.OWN) or f.of(g) or any(runs.values()) or f.problems(g)}
    return f._replace(by_group=by_group._replace(runs=shown))


def _back(href: str, words: str) -> str:
    return f'<p class="back"><a href="{_e(href)}">← {_e(words)}</a></p>'


def _day_href(day: date, profile: str = "") -> str:
    return f"{DAY_PATH}?{urlencode({'fecha': day.isoformat(), **({'perfil': profile} if profile else {})})}"


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


# ── the first page: is anything wrong ───────────────────────────────────────

class Todo(NamedTuple):
    kind: str
    words: str
    href: str


def _incidents(sweep: dict) -> int:
    found = sweep.get("incidents")
    return len(found) if isinstance(found, list) else 0


def _watcher(f: Facts) -> tuple[Optional[float], bool]:
    """When the watcher last looked, and whether that is recent enough to trust."""
    at = _iso_ts(f.sweep.get("at"))
    return at, at is not None and f.now - at <= STALE_SWEEP_SECONDS


def _leaving() -> Optional[int]:
    try:
        return len(off.load()["cases"])
    except RuntimeError:
        return None


def _keys(sweep: dict) -> list[dict]:
    records = sweep.get("openrouter")
    return [r for r in records if isinstance(r, dict)] if isinstance(records, list) else []


def _todo(f: Facts, leaving: Optional[int]) -> list[Todo]:
    at, fresh = _watcher(f)
    found = []
    if not fresh:
        seen = f"no pasa desde {_time(at)} ({_age(f.now - at)})" if at else "todavía no ha pasado"
        found.append(Todo("bad", f"El vigilante {seen}, así que puede haber fallos sin ver", "/estado"))
    if count := _incidents(f.sweep):
        found.append(Todo("bad", _plural(count, "incidencia abierta", "incidencias abiertas"), "/estado"))
    for profile in dict.fromkeys(f.unreadable + f.history.unreadable):
        found.append(Todo("bad", f"No he podido leer los agentes de {profile}", c.AGENTS_PATH))
    if count := len(c._failing(f.agents)):
        found.append(Todo("warn", _plural(count, "agente con problemas", "agentes con problemas"), c.AGENTS_PATH))
    spent = sum(bool(r.get("refused")) or (isinstance(r.get("limit_remaining"), (int, float)) and r["limit_remaining"] <= 0)
                for r in _keys(f.sweep))
    if spent:
        found.append(Todo("warn", _plural(spent, "clave de OpenRouter sin saldo o rechazada",
                                          "claves de OpenRouter sin saldo o rechazadas"), SPEND_PATH))
    if count := len(open_orders()):
        found.append(Todo("warn", _plural(count, "pedido pagado sin terminar", "pedidos pagados sin terminar"), "/estado"))
    if leaving is None:
        found.append(Todo("bad", "No he podido leer las bajas de clientes", "/bajas"))
    elif leaving:
        found.append(Todo("warn", _plural(leaving, "cliente dándose de baja", "clientes dándose de baja"), "/bajas"))
    return found


def _hero(f: Facts, todo: list[Todo]) -> str:
    kind = "bad" if any(t.kind == "bad" for t in todo) else "warn" if todo else "ok"
    title = "Todo en orden" if not todo else _plural(len(todo), "cosa que mirar", "cosas que mirar")
    at, _fresh = _watcher(f)
    seen = f"Última revisión del vigilante: {_time(at)}" if at else "El vigilante todavía no ha pasado"
    items = "".join(f'<li><a class="{t.kind}" href="{_e(t.href)}">{_e(t.words)}</a></li>' for t in todo)
    return (f'<div class="hero {kind}"><i>{"✓" if kind == "ok" else "!"}</i><div><b>{_e(title)}</b>{_e(seen)}</div></div>'
            + (f'<ul class="todo">{items}</ul>' if items else ""))


def _tiles(f: Facts, leaving: Optional[int]) -> str:
    active, failing = c._active(f.agents), c._failing(f.agents)
    paused = sum(a.state == "paused" for a in f.agents)
    _at, fresh = _watcher(f)
    count, orders = _incidents(f.sweep), len(open_orders())
    pool = bl_site_ops.status()
    free = int(pool.get("free") or 0)
    today = [r["usage_daily"] for r in _keys(f.sweep) if isinstance(r.get("usage_daily"), (int, float))]
    return '<div class="tiles">' + "".join((
        charts.tile(c.AGENTS_PATH, "Agentes activos", str(len(active)),
                    f"{len(failing)} con problemas · {paused} en pausa",
                    "bad" if failing or f.unreadable else "ok" if active else "",
                    charts.split((("var(--ok)", len(active) - len(failing)), ("var(--bad)", len(failing)),
                                  ("var(--idle)", paused)))),
        charts.tile("/estado", "Incidencias abiertas", str(count) if fresh or count else "Sin saber",
                    "del vigilante, cada hora" if fresh else "el vigilante no pasa",
                    "bad" if count or not fresh else "ok"),
        charts.tile("#clientes", "Clientes con agentes", str(len(f.customers)), "ver la lista"),
        charts.tile(metrics.PATH, "Métricas", "Ver", "visitas, pedidos, mensajes y redes"),
        charts.tile("/estado", "Pedidos sin terminar", str(orders), "pagados, falta el cliente", "warn" if orders else "ok"),
        charts.tile("/bajas", "Bajas en marcha", "No se lee" if leaving is None else str(leaving), "clientes que se van",
                    "bad" if leaving is None else "warn" if leaving else "ok"),
        charts.tile("/estado", "Webs libres", str(free), f"objetivo {bl_site_ops.POOL_TARGET_FREE}, para clientes nuevos",
                    "bad" if not free else "warn" if free < bl_site_ops.POOL_TARGET_FREE else "ok"),
        charts.tile(SPEND_PATH, "Gasto de hoy", c._money(sum(today)) if today else "Sin datos", "OpenRouter, todas las claves"),
        charts.tile(settings.PATH, "Interruptores", _switches_on(f.home), "encendidos"),
        _deploy_tile(f),
    )) + "</div>"


def _deploy_tile(f: Facts) -> str:
    value, note, kind = deploy.pending(f.home, f.now)
    return charts.tile(deploy.PATH, "Versión de Hermes", value, note, kind)


def _switches_on(home: Path) -> str:
    states = [kind for _name, _what, kind, _words in c.switches(home)]
    return f"{states.count('ok')} de {len(states)}"


# ── the bars ────────────────────────────────────────────────────────────────

def _share(value: Optional[float]) -> str:
    # Rounded down: 100 % is only for a month without a failure.
    return "sin ejecuciones" if value is None else f"{int(100 * value)} % bien"


def _profile_row(f: Facts, profile: str) -> str:
    share = "no se puede leer" if profile in f.by_group.unreadable else _share(days.run_share(f.by_group, profile))
    return charts.bar_row(f.name(profile), c.profile_href(profile), share, days.run_cells(f.by_group, profile),
                          lambda cell: _day_href(cell.day, profile))


def _site_note(cells: list[days.Cell]) -> str:
    seen = [x for x in cells if x.kind != "none"]
    wrong = sum(x.kind not in ("ok", "part") for x in seen)
    return "sin datos guardados" if not seen else (
        f"{_plural(wrong, 'día', 'días')} con fallos de {len(seen)}" if wrong else f"{_plural(len(seen), 'día', 'días')} sin fallos")


def _site_row(f: Facts, profile: str, own_page: bool = False) -> str:
    url = next((str(x.env.get("BL_SITE_URL") or "") for x in f.customers if x.profile == profile), "")
    cells = days.site_cells(f.history, f.home / "profiles" / profile, days.watched_as(f.history, url))
    return charts.bar_row(f"Web de {f.name(profile)}", "" if own_page else c.profile_href(profile), _site_note(cells), cells,
                          lambda cell: _day_href(cell.day))


def _plain_row(title: str, href: str, cells: list[days.Cell]) -> str:
    return charts.bar_row(title, href, _site_note(cells), cells, lambda cell: _day_href(cell.day))


def _panel(*groups: tuple[str, list[str]]) -> str:
    return ('<div class="panel">' + "".join(f"<h3>{_e(title)}</h3>{''.join(rows)}" for title, rows in groups if rows)
            + charts.LEGEND + "</div>")


def _section_days(f: Facts) -> str:
    rented = [x.profile for x in f.customers]
    names = list(f.by_group.runs)
    return (f"<h2>Los últimos {days.DAYS} días</h2>"
            '<p class="muted">Pulsa un día para ver qué pasó, o un nombre para abrir su página.</p>' + _panel(
                ("Agentes de clientes", [_profile_row(f, n) for n in names if n in rented]),
                ("Agentes de BigLobster", [_profile_row(f, n) for n in names if n not in rented]),
                ("Webs", [_site_row(f, n) for n in rented]
                 + [_plain_row("Todas las webs, cada hora", SITES_PATH,
                               days.watched_cells(f.history, days.watched_sites(f.history)))]),
                ("Vigilante", [_plain_row("Incidencias", "/estado", days.incident_cells(f.history))])))


def _failing_section(f: Facts) -> str:
    failing = c._failing(f.agents)
    return ("<h2>Agentes con problemas</h2>" + c._agent_table(failing)
            + f'<p><a href="{c.AGENTS_PATH}">Ver todos, cliente a cliente</a></p>') if failing else ""


def _spend_columns(f: Facts, key: Optional[str] = None) -> str:
    """Dollars a day, of every key or of one. The days nobody wrote down are hatched."""
    data = []
    for day in f.history.days:
        spent = days.spend_on(f.history, day)
        value = None if spent is None else sum(spent.values()) if key is None else spent.get(key)
        words = f"{days.day_words(day)}: " + ("sin datos guardados" if value is None else c._money(value))
        data.append(charts.Column(value, words, _day_href(day)))
    return charts.columns(data, f"hace {len(data)} días", "hoy", c._money)


def _section_spend(f: Facts) -> str:
    return (f'<h2>Gasto por día</h2><div class="panel">{_spend_columns(f)}'
            f'<p><a href="{SPEND_PATH}">Ver cada clave y su tope</a></p></div>')


def _section_switches(f: Facts) -> str:
    tiles = [charts.tile(f"{settings.PATH}#{name}", what, words, "", kind) for name, what, kind, words in c.switches(f.home)]
    return f'<h2>Interruptores</h2><div class="tiles">{"".join(tiles)}</div>'


# The page, top to bottom. Moving a section is moving its line.
SECTIONS: tuple[Callable[[Facts], str], ...] = (
    _section_days,
    _failing_section,
    _section_spend,
    _section_switches,
    lambda f: '<div id="clientes"></div>' + c.section_customers(f.home, f.now, f.agents),
    lambda f: c.section_services(f.home),
)


def render(now: float, home: Path) -> str:
    f = facts(now, home)
    leaving = _leaving()
    return c.document(PATH, "Control", now, _hero(f, _todo(f, leaving)) + _tiles(f, leaving)
                     + "".join(section(f) for section in SECTIONS))


# ── what is behind each thing ───────────────────────────────────────────────

def _paused(found: list[c.Agent]) -> str:
    items = "".join(f'<li><a href="{_e(c.agent_href(a))}">{_e(c.agent_name(a))}</a> {c._muted(a.job.get("paused_reason"))}</li>'
                    for a in found if a.state == "paused")
    return f"<details><summary>En pausa</summary><ul>{items}</ul></details>" if items else ""


def render_agents(now: float, home: Path, cron_href: str = "/cron") -> str:
    """Every agent under the customer it works for, then BigLobster's own."""
    f = facts(now, home)
    rented = [x.profile for x in f.customers]
    parts = [c._unreadable(f.unreadable)]
    for profile in rented + [n for n in f.by_group.runs if n not in rented and f.of(n)]:
        found = f.of(profile)
        parts.append(f"<h2>{_e(f.name(profile))}</h2>" + c._count(found) + f'<div class="panel">{_profile_row(f, profile)}</div>'
                     + c._agent_table(c._active(found)) + _paused(found))
    parts.append(_cron_link(cron_href))
    return c.document(c.AGENTS_PATH, "Agentes, cliente a cliente", now, "".join(parts))


def _cron_link(href: str) -> str:
    # A page of the app around the frame, so it opens in the whole window.
    return f'<p class="muted">Para pausarlos o cambiarlos: <a href="{href}" target="_top">tareas programadas</a>.</p>'


def render_profile(now: float, home: Path, profile: str) -> Optional[str]:
    f = facts(now, home)
    customer = next((x for x in f.customers if x.profile == profile), None)
    if customer is None and profile not in f.by_group.runs:
        return None
    found = f.of(profile)
    groups = [("Sus agentes, uno a uno", [
        charts.bar_row(c.agent_name(a), c.agent_href(a), _share(days.run_share(f.history, a.profile, str(a.job.get("id")))),
                       days.run_cells(f.history, a.profile, str(a.job.get("id"))), lambda cell: _day_href(cell.day, profile))
        for a in c._active(found)])]
    if customer:
        groups.insert(0, ("Su web", [_site_row(f, profile, own_page=True)]))
    body = (c._unreadable(f.problems(profile)) + c._count(found) + _panel(*groups)
            + c._agent_table(c._active(found)) + _paused(found))
    if customer:
        body = metrics.link(str(customer.env.get("BL_SITE_URL") or "")) + panel.section(home, customer) + body
        body += c.section_customers(home, now, f.agents, profile) + c.section_services(home, profile)
    return c.document("", f.name(profile), now, body, _back(PATH, "Control"))


def _length(seconds: Optional[float]) -> str:
    if seconds is None:
        return "—"
    return f"{seconds:.0f} s" if seconds < 60 else f"{seconds // 60:.0f} min {seconds % 60:.0f} s"


class Run(NamedTuple):
    job_id: str
    status: str
    at: float
    seconds: Optional[float]
    error: str


def _read_runs(store: Path, where: str, values: tuple[Any, ...], limit: int) -> Optional[list[Run]]:
    """Newest first; None when the ledger cannot be read. ``where`` is ours, never the reader's."""
    try:
        conn = ledger(store)
        if conn is None:
            return []
        with closing(conn):
            rows = conn.execute(
                "SELECT job_id, status, (julianday(claimed_at) - 2440587.5) * 86400, "
                "(julianday(finished_at) - julianday(started_at)) * 86400, error FROM executions "
                f"WHERE julianday(claimed_at) IS NOT NULL AND {where} ORDER BY julianday(claimed_at) DESC LIMIT ?",
                (*values, limit)).fetchall()
    except sqlite3.Error:
        c._log.warning("Could not read the runs of %s", store, exc_info=True)
        return None
    return [Run(str(job), str(status), at, seconds, str(error or "")) for job, status, at, seconds, error in rows]


def _run_state(run: Run) -> str:
    kind, words = _RESULTS.get(run.status, ("", run.status))
    text = redact_sensitive_text(run.error, force=True) if run.error else ""
    short = text[:c.MAX_ERROR_CHARS] + ("…" if len(text) > c.MAX_ERROR_CHARS else "")
    return c._tag(kind, words) + (f"<small>{_e(short)}</small>" if short else "")


def render_agent(now: float, home: Path, profile: str, job_id: str, cron_href: str = "/cron") -> Optional[str]:
    f = facts(now, home)
    agent = f.find(profile, job_id)
    if agent is None:
        return None
    runs = _read_runs(dict(stores(home))[profile], "job_id = ?", (job_id,), AGENT_RUNS)
    parts = []
    if agent.state == "paused":
        parts.append(f'<p class="box muted">En pausa. {_e(agent.job.get("paused_reason"))}</p>')
    share = _share(days.run_share(f.history, profile, job_id))
    parts.append(c._agent_table([agent], own_page=True) + _panel((f"Los últimos {days.DAYS} días", [
        charts.bar_row(f.name(agent.group), c.profile_href(agent.group), share, days.run_cells(f.history, profile, job_id),
                       lambda cell: _day_href(cell.day, agent.group))])))
    if runs is None:
        parts.append('<p class="box bad">No he podido leer sus ejecuciones.</p>')
    elif runs:
        ended = [r for r in reversed(runs) if r.seconds is not None]
        data = [charts.Column(r.seconds, f"{_time(r.at)}: {_length(r.seconds)}, {_RESULTS.get(r.status, ('', r.status))[1].lower()}",
                              _day_href(datetime.fromtimestamp(r.at, DAY_ZONE).date(), agent.group),
                              _RESULTS.get(r.status, ("", ""))[0]) for r in ended]
        if data:
            parts.append(f'<h2>Cuánto tarda</h2><div class="panel">'
                         f"{charts.columns(data, _time(ended[0].at), _time(ended[-1].at), _length)}</div>")
        parts.append("<h2>Últimas ejecuciones</h2>" + c._table(("Cuándo", "Resultado", "Duró"), [
            f"<tr><td>{_e(_time(r.at))}</td><td>{_run_state(r)}</td><td>{_e(_length(r.seconds))}</td></tr>" for r in runs]))
    else:
        parts.append('<p class="box muted">Todavía no ha trabajado.</p>')
    parts.append(_cron_link(cron_href))
    return c.document("", c.agent_name(agent), now, "".join(parts), _back(c.AGENTS_PATH, "Agentes"))


def render_instructions(now: float, home: Path, profile: str, job_id: str) -> Optional[str]:
    f = facts(now, home)
    agent = f.find(profile, job_id)
    if agent is None:
        return None
    sharing = sum(a.profile == profile and not a.job.get("no_agent") for a in f.agents)
    return c.document("", f"Instrucciones de {c.agent_name(agent)}", now, instructions.body(agent, dict(stores(home))[profile], sharing),
                     _back(c.agent_href(agent), c.agent_name(agent)))


def _day_runs(f: Facts, day: date, profile: str) -> str:
    start = datetime(day.year, day.month, day.day, tzinfo=DAY_ZONE)
    after = day + timedelta(days=1)
    end = datetime(after.year, after.month, after.day, tzinfo=DAY_ZONE)
    read = {store: _read_runs(folder, "julianday(claimed_at) >= julianday(?, 'unixepoch') AND julianday(claimed_at) < julianday(?, 'unixepoch')",
                              (start.timestamp(), end.timestamp()), MAX_RUNS_A_DAY) for store, folder in stores(f.home)}
    parts = []
    for group in f.by_group.runs:
        if profile and group != profile:
            continue
        title = f'<h3><a href="{_e(c.profile_href(group))}">{_e(f.name(group))}</a></h3>'
        members = [s for s in c.group_stores(group) if s in read]
        if any(read[s] is None for s in members):
            parts.append(title + '<p class="box bad">No he podido leer sus ejecuciones.</p>')
            continue
        runs = [r for s in members for r in read[s] or [] if f.group_of(s, r.job_id) == group]

        def who(job_id: str, members: list[str] = members) -> str:
            agent = next((a for s in members if (a := f.find(s, job_id))), None)
            return f'<a href="{_e(c.agent_href(agent))}">{_e(c.agent_name(agent))}</a>' if agent else "un agente que ya no existe"

        kept = f.by_group.runs[group].get(day)
        noted = sum(sum(t.values()) for t in (kept or {}).values())
        if noted > len(runs):
            # The ledger has dropped some of that day's runs: only the counts are left.
            rows = [f"<tr><td>{who(job)}</td><td>{tally['completed']} bien, {days.failed(tally)} mal</td></tr>"
                    for job, tally in sorted((kept or {}).items())]
            parts.append(title + c._table(("Agente", "Cómo fue"), rows))
        elif runs:
            rows = [f"<tr><td>{_e(_time(r.at))}</td><td>{who(r.job_id)}</td><td>{_run_state(r)}</td>"
                    f"<td>{_e(_length(r.seconds))}</td></tr>" for r in sorted(runs, key=lambda r: r.status not in ("failed", "unknown"))]
            table = c._table(("Cuándo", "Agente", "Resultado", "Duró"), rows)
            tally = Counter(r.status for r in runs)
            summary = f"{tally['completed']} bien, {days.failed(tally)} mal"
            parts.append(title + (table if profile or len(rows) <= 12 else
                                  f"<details><summary>{_e(summary)}</summary>{table}</details>"))
        elif kept is None:
            parts.append(title + '<p class="muted">Sin datos guardados de ese día.</p>')
        elif profile:
            parts.append(title + '<p class="muted">Ese día no trabajó ningún agente.</p>')
    return "<h2>Agentes</h2>" + ("".join(parts) or '<p class="muted">Ese día no trabajó ningún agente.</p>')


def _day_rest(f: Facts, day: date) -> str:
    """What the watcher wrote down, which is about the whole house."""
    incidents = days.incidents_on(f.history, day)
    if incidents is None:
        body = '<p class="muted">El vigilante no guardó nada ese día.</p>'
    elif incidents:
        body = c._table(("Incidencia", "Revisiones en que seguía"), [
            f"<tr><td>{_e(redact_sensitive_text(str(i.get('title') or ''), force=True))}{c._muted(i.get('kind'))}</td>"
            f"<td>{_e(i.get('sweeps'))}</td></tr>" for i in incidents])
    else:
        body = '<p class="box ok">Ninguna.</p>'
    sites = [_plain_cell(f, name, day) for name in days.watched_sites(f.history)]
    rows = [f"<tr><td>{_e(name)}</td><td>{c._tag(cell.kind, cell.words)}</td></tr>" for name, cell in sites if cell.kind != "none"]
    for customer in f.customers:
        cell = next(x for x in days.site_cells(f.history, f.home / "profiles" / customer.profile) if x.day == day)
        if cell.kind != "none":
            rows.append(f"<tr><td>{_e(f.name(customer.profile))}, revisión diaria</td><td>{c._tag(cell.kind, cell.words)}</td></tr>")
    spent = days.spend_on(f.history, day)
    money = "Sin datos guardados." if spent is None else c._money(sum(spent.values()))
    return ("<h2>Incidencias</h2>" + body + "<h2>Webs</h2>"
            + (c._table(("Web", "Cómo estuvo"), rows) if rows else '<p class="muted">Sin datos guardados de ese día.</p>')
            + f'<h2>Gasto</h2><p>{_e(money)} <a href="{SPEND_PATH}">Ver el gasto</a></p>')


def _plain_cell(f: Facts, name: str, day: date) -> tuple[str, days.Cell]:
    return name, next(x for x in days.watched_cells(f.history, [name]) if x.day == day)


def render_day(now: float, home: Path, day: date, profile: str = "") -> Optional[str]:
    f = facts(now, home)
    if day not in f.history.days or (profile and profile not in f.by_group.runs):
        return None
    before, after = day - timedelta(days=1), day + timedelta(days=1)
    pager = '<div class="pager">' + "".join(
        f'<a href="{_e(_day_href(d, profile))}">{_e(words)}</a>' if d in f.history.days else "<span></span>"
        for d, words in ((before, f"← {days.day_words(before)}"), (after, f"{days.day_words(after)} →"))) + "</div>"
    whole = f'<p><a href="{_e(_day_href(day))}">Ver ese día entero, de todos</a></p>' if profile else _day_rest(f, day)
    title = f"{days.day_words(day).capitalize()}" + (f" · {f.name(profile)}" if profile else "")
    return c.document("", title, now, pager + _day_runs(f, day, profile) + whole, _back(PATH, "Control"))


def render_sites(now: float, home: Path) -> str:
    f = facts(now, home)
    watched = days.watched_sites(f.history)
    groups = [("Webs de clientes", [_site_row(f, x.profile) for x in f.customers]),
              ("Todas, cada hora", [_plain_row(name, "", days.watched_cells(f.history, [name])) for name in watched])]
    note = "" if watched else ('<p class="box muted">La revisión de cada hora empieza a guardarse con esta versión: '
                               "sus barras se llenan desde la próxima pasada del vigilante.</p>")
    return c.document(SITES_PATH, "Webs", now, note + _panel(*groups))


def render_spend(now: float, home: Path) -> str:
    f = facts(now, home)
    keys = sorted({k for day in f.history.days for k in days.spend_on(f.history, day) or {}})
    each = "".join(f'<h3>{_e("principal" if k == "main" else k)}</h3>{_spend_columns(f, k)}' for k in keys) if len(keys) > 1 else ""
    return c.document(SPEND_PATH, "Gasto", now, (
        f'<h2>Por día, todas las claves</h2><div class="panel">{_spend_columns(f)}</div>'
        '<p class="muted">Lo que cuenta OpenRouter, por día UTC. Los días rayados son de antes de empezar a guardarlo.</p>'
        + c.section_spend(f.sweep) + (f'<h2>Clave a clave</h2><div class="panel">{each}</div>' if each else "")))


# ── routes ──────────────────────────────────────────────────────────────────
# Not async: they open every store's database, so FastAPI runs them off the event loop.

def _cron(request: Request) -> str:
    # The Webapp's routes live after the ``#``; the panel's are plain paths.
    return "/#/cron" if surface(request.app.state) == "webapp" else "/cron"


def _answer(page: Optional[str]) -> HTMLResponse:
    if page is None:
        page = c.document("", "No lo encuentro", time.time(), '<p class="box muted">Eso ya no está, o es de hace demasiado.</p>',
                         _back(PATH, "Control"))
        return HTMLResponse(page, status_code=404, headers=_HEADERS)
    return HTMLResponse(page, headers=_HEADERS)


@router.get(PATH)
def control() -> HTMLResponse:
    return _answer(render(time.time(), get_hermes_home()))


@router.get(c.AGENTS_PATH)
def control_agents(request: Request) -> HTMLResponse:
    return _answer(render_agents(time.time(), get_hermes_home(), _cron(request)))


@router.get(c.AGENT_PATH)
def control_agent(request: Request, perfil: str = "", id: str = "") -> HTMLResponse:
    return _answer(render_agent(time.time(), get_hermes_home(), perfil, id, _cron(request)))


@router.get(c.INSTRUCTIONS_PATH)
def control_instructions(perfil: str = "", id: str = "") -> HTMLResponse:
    return _answer(render_instructions(time.time(), get_hermes_home(), perfil, id))


@router.get(c.PROFILE_PATH)
def control_profile(nombre: str = "") -> HTMLResponse:
    return _answer(render_profile(time.time(), get_hermes_home(), nombre))


@router.get(DAY_PATH)
def control_day(fecha: str = "", perfil: str = "") -> HTMLResponse:
    try:
        day = date.fromisoformat(fecha)
    except ValueError:
        return _answer(None)
    return _answer(render_day(time.time(), get_hermes_home(), day, perfil))


@router.get(SITES_PATH)
def control_sites() -> HTMLResponse:
    return _answer(render_sites(time.time(), get_hermes_home()))


@router.get(SPEND_PATH)
def control_spend() -> HTMLResponse:
    return _answer(render_spend(time.time(), get_hermes_home()))
