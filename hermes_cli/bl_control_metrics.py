"""``/control/metricas``: what each project's web, shop, messages and networks brought in (fork-owned).

A project is our own site or a customer's. The figures are the files of ``bl_metrics``, collected a
few times a day; nothing is asked to anyone while the page is drawn. A figure nobody counts says why,
in words, and a day nobody counted is hatched: neither is ever a 0. Read-only, no JavaScript, behind
the panel's login like the rest of ``/control``. One project's own page is ``bl_control_project.py``.
"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from hermes_cli import bl_control as c
from hermes_cli import bl_control_charts as charts
from hermes_cli import bl_control_project as one
from hermes_cli.bl_control_days import DAYS, local_day
from hermes_cli.bl_metrics import figures as f
from hermes_cli.bl_purge import host_of
from hermes_cli.bl_status import _HEADERS, _e
from hermes_constants import get_hermes_home

router = APIRouter()
PATH = one.PATH


def link(url: str) -> str:
    """From a customer's page to their figures."""
    host = host_of(url)
    return f'<p><a href="{_e(one.href(host))}">Ver sus métricas: visitas, pedidos, mensajes y redes</a></p>' if host else ""


def _tile(project: f.Project, metric: f.Metric, now: float) -> str:
    period = f.lately(local_day(now))
    found, wrong = f.total(project, metric.series, period), f.trouble(project, metric, now)
    where = f"{one.href(project.host)}#{metric.series[0]}"
    if found.value is None:
        waiting = bool(f.noted(project, metric)) and not wrong
        return charts.tile(where, metric.title, "Sin datos", "sin datos en estos días" if waiting else wrong,
                           "warn" if f.noted(project, metric) and wrong and wrong not in (metric.own_missing, metric.missing) else "")
    notes = [f.sales(project, period) if metric is f.ORDERS else "", f.compared(found, metric.say) or f.covered(found), wrong]
    kind = "warn" if wrong or (metric is f.DOWN and found.value) else ""
    return charts.tile(where, metric.title, metric.say(found.value), " · ".join(n for n in notes if n), kind)


def _networks_tile(project: f.Project, now: float) -> str:
    count = f.followers(project)
    where = f"{one.href(project.host)}#redes"
    if not count:
        return charts.tile(where, "Redes sociales", "Sin datos", f.trouble(project, f.NETWORKS[0], now) or "sin datos todavía")
    return charts.tile(where, "Seguidores en redes", f.number(sum(count.values())),
                       " · ".join(f"{f.NETWORK_NAMES[network]} {f.number(n)}" for network, n in count.items()))


def _project(project: f.Project, now: float) -> str:
    first = (f.VISITS, f.GOOGLE, f.ORDERS, f.FORMS, f.CHATS)
    tiles = ("".join(_tile(project, metric, now) for metric in first) + _networks_tile(project, now)
             + "".join(_tile(project, metric, now) for metric in (f.ARTICLES, f.SPEND, f.DOWN)))
    name = f'<a href="{_e(one.href(project.host))}">{_e(project.name)}</a>' if project.host else _e(project.name)
    return f'<h2>{name} <small class="muted">{_e(project.host)}</small></h2><div class="tiles">{tiles}</div>'


def render(now: float, home: Path) -> str:
    found = f.projects(home)
    collected = any(project.data.get("sources") for project in found)
    intro = (f'<p class="muted">Los últimos {DAYS} días de cada proyecto, comparados con los {DAYS} anteriores. '
             "Pulsa una cifra para verla día a día, o el nombre del proyecto para ver todo lo suyo, también mes a mes. "
             "Se recogen cada 6 horas.</p>")
    if not collected:
        intro += '<p class="box muted">Aún no se ha recogido ninguna cifra. La primera recogida sale sola, en menos de una hora.</p>'
    return c.document(PATH, "Métricas", now, intro + "".join(_project(project, now) for project in found))


@router.get(PATH)
def control_metrics(proyecto: str = "", mes: str = "", vista: str = "") -> HTMLResponse:
    now, home = time.time(), get_hermes_home()
    page = one.render(now, home, proyecto, mes, vista) if proyecto else render(now, home)
    if page is None:
        page = c.document("", "No lo encuentro", now, '<p class="box muted">Ese proyecto o ese mes no está.</p>',
                          f'<p class="back"><a href="{PATH}">← Métricas</a></p>')
        return HTMLResponse(page, status_code=404, headers=_HEADERS)
    return HTMLResponse(page, headers=_HEADERS)
