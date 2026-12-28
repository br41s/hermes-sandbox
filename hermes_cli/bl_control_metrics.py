"""``/control/metricas``: what each project's web, shop, messages and networks brought in (fork-owned).

A project is our own site or a customer's. The figures are the files of ``bl_metrics``, collected a
few times a day; nothing is asked to anyone while the page is drawn. A figure nobody counts says why,
in words, and a day nobody counted is hatched: neither is ever a 0. Read-only, no JavaScript, behind
the panel's login like the rest of ``/control``.
"""

from __future__ import annotations

import time
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple, Optional
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from hermes_cli import bl_control as c
from hermes_cli import bl_control_charts as charts
from hermes_cli.bl_control_days import DAYS, day_words, local_day
from hermes_cli.bl_metrics import store
from hermes_cli.bl_metrics.collect import OWN_HOST
from hermes_cli.bl_purge import host_of
from hermes_cli.bl_status import _HEADERS, _e, _iso_ts, _time
from hermes_constants import get_hermes_home

router = APIRouter()
PATH = "/control/metricas"
STALE_SECONDS = 2 * 86400


class Metric(NamedTuple):
    title: str
    series: tuple[str, ...]  # added up
    sources: tuple[str, ...]  # any of them feeds it
    what: str
    own_missing: str  # why BigLobster has no figure
    missing: str  # why a customer has none


VISITS = Metric("Visitas a la web", ("visits",), ("visits",),
                "Cada vez que alguien llega a la web desde fuera. Las cuenta la propia web, sin cookies.",
                "la web aún no ha enviado cifras", "su web no tiene encendido el contador de visitas")
GOOGLE = Metric("Clics desde Google", ("google_clicks",), ("google",),
                "Quien llegó desde una búsqueda de Google. No son todas las visitas, y Google las da con unos 3 días de retraso.",
                "sin acceso a Search Console", "sin acceso a su Search Console")
_NO_PANEL = "su web no tiene nuestro panel"
ORDERS = Metric("Pedidos", ("orders",), ("site", "notices"), "Los recibidos, aunque luego se cancelen.",
                "falta el acceso al buzón", _NO_PANEL)
FORMS = Metric("Contactos por correo", ("forms",), ("site", "notices"), "Mensajes del formulario de contacto de la web.",
               "falta el acceso al buzón", _NO_PANEL)
CHATS = Metric("Chats", tuple(f"chats_{x}" for x in ("web", "whatsapp", "facebook", "instagram", "other")), ("chats",),
               "Conversaciones nuevas en el chat de la web, WhatsApp y las redes conectadas.",
               "el chat aún no ha enviado cifras", "sin nuestro chat, o aún no ha enviado cifras")
_NO_NETWORK = "sus redes no están conectadas"
NETWORKS = (
    Metric("Instagram, personas alcanzadas", ("instagram_reach",), ("meta",),
           "Cuentas distintas cada día. La suma cuenta otra vez a quien vuelve otro día.", "sin datos de Meta", _NO_NETWORK),
    Metric("Facebook, visualizaciones", ("facebook_views",), ("meta",), "De todo lo publicado en la página.", "sin datos de Meta", _NO_NETWORK),
    Metric("YouTube, visualizaciones", ("youtube_views",), ("youtube",), "De todo el canal, con unos 2 días de retraso.",
           "sin datos de YouTube", _NO_NETWORK),
)
WEB = (VISITS, GOOGLE, ORDERS, FORMS, CHATS)
_CHANNELS = (("web", "web"), ("whatsapp", "WhatsApp"), ("facebook", "Facebook"), ("instagram", "Instagram"), ("other", "otros"))
_NETWORK_NAMES = {"instagram": "Instagram", "facebook": "Facebook", "youtube": "YouTube"}


class Project(NamedTuple):
    host: str
    name: str
    data: dict
    broken: bool = False  # its file is there and cannot be read

    @property
    def own(self) -> bool:
        return self.host == OWN_HOST


class Total(NamedTuple):
    value: Optional[float]
    before: Optional[float]  # the same length of time just before; None unless every day of both is known
    days: int = 0  # how many of the period somebody counted


def projects(home: Path) -> list[Project]:
    """Ours first, then each customer by name. A customer whose settings cannot be read has no host."""
    found = [(OWN_HOST, "BigLobster")]
    found += sorted(((host_of(str(x.env.get("BL_SITE_URL") or "")), str(x.env.get("CUSTOMER_NAME") or x.profile))
                     for x in c.customers(home)), key=lambda pair: pair[1].lower())
    out = []
    for host, name in found:
        try:
            out.append(Project(host, name, store.load(home, host) if host else {}, not host))
        except (OSError, ValueError):
            out.append(Project(host, name, {}, True))
    return out


def by_day(project: Project, series: tuple[str, ...]) -> dict[date, float]:
    """The days somebody counted, the series added up."""
    found: dict[date, float] = {}
    for name in series:
        for day, value in project.data.get("series", {}).get(name, {}).items():
            when = date.fromisoformat(day)
            found[when] = found.get(when, 0) + value
    return found


def _window(last: date) -> list[date]:
    return [last - timedelta(days=n) for n in range(DAYS - 1, -1, -1)]


def total(project: Project, series: tuple[str, ...], today: date) -> Total:
    """The last ``DAYS`` days, up to the last one counted: Google and YouTube come late."""
    counted = by_day(project, series)
    last = max((day for day in counted if day <= today), default=None)
    if last is None or last < today - timedelta(days=DAYS):
        return Total(None, None)
    now, then = _window(last), _window(last - timedelta(days=DAYS))
    whole = all(day in counted for day in now + then)
    return Total(sum(counted.get(day, 0) for day in now), sum(counted[day] for day in then) if whole else None,
                 sum(day in counted for day in now))


def _number(value: float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def _money(value: float, sign: str) -> str:
    return f"{value:,.2f} {sign}".translate(str.maketrans(",.", ".,"))


def _compared(found: Total) -> str:
    if found.value is None or found.before is None:
        return ""
    if found.before < 10:  # a percentage of so few says nothing
        return f"antes {_number(found.before)}"
    change = round(100 * (found.value / found.before - 1))
    return f"{'+' if change > 0 else '−' if change < 0 else ''}{abs(change)} % · antes {_number(found.before)}"


def _covered(found: Total) -> str:
    return "" if found.days == DAYS else f"solo {found.days} {'día' if found.days == 1 else 'días'} con datos"


def _sources(project: Project, metric: Metric) -> list[dict]:
    noted = project.data.get("sources", {})
    return [noted[name] for name in metric.sources if name in noted]


def trouble(project: Project, metric: Metric, now: float) -> str:
    """Why the figure is missing or old; "" when its source answered lately."""
    if project.broken:
        return "no se pueden leer sus datos"
    noted = _sources(project, metric)
    if not noted:
        return metric.own_missing if project.own else metric.missing
    at = max((ts for ts in (_iso_ts(source.get("at")) for source in noted) if ts), default=None)
    error = next((str(source["error"]) for source in noted if source.get("error")), "")
    if error:
        return f"no se pudo leer ({error})" + (f"; lo último es del {_time(at)}" if at else "")
    if at is None or now - at > STALE_SECONDS:
        return f"sin actualizar desde el {_time(at)}" if at else "sin datos todavía"
    return ""


def sales(project: Project, today: date) -> str:
    """What the orders of the period add up to, in each currency."""
    parts = [(total(project, (name,), today).value, sign) for name, sign in (("sales_eur", "€"), ("sales_usd", "$"))]
    return " y ".join(_money(value, sign) for value, sign in parts if value)


def followers(project: Project) -> dict[str, int]:
    """Each network's last count."""
    found = project.data.get("followers", {})
    return {network: found[network][max(found[network])] for network in _NETWORK_NAMES if found.get(network)}


def href(host: str) -> str:
    return f"{PATH}?{urlencode({'proyecto': host})}"


def link(url: str) -> str:
    """From a customer's page to their figures."""
    host = host_of(url)
    return f'<p><a href="{_e(href(host))}">Ver sus métricas: visitas, pedidos, mensajes y redes</a></p>' if host else ""


# ── the pages ───────────────────────────────────────────────────────────────

def _tile(project: Project, metric: Metric, now: float) -> str:
    found, wrong = total(project, metric.series, local_day(now)), trouble(project, metric, now)
    where = f"{href(project.host)}#{metric.series[0]}"
    if found.value is None:
        waiting = bool(_sources(project, metric)) and not wrong
        return charts.tile(where, metric.title, "Sin datos", "sin datos en estos días" if waiting else wrong,
                           "warn" if _sources(project, metric) and wrong else "")
    notes = [sales(project, local_day(now)) if metric is ORDERS else "", _compared(found) or _covered(found), wrong]
    return charts.tile(where, metric.title, _number(found.value), " · ".join(n for n in notes if n), "warn" if wrong else "")


def _networks_tile(project: Project, now: float) -> str:
    count = followers(project)
    where = f"{href(project.host)}#redes"
    if not count:
        return charts.tile(where, "Redes sociales", "Sin datos", trouble(project, NETWORKS[0], now) or "sin datos todavía")
    return charts.tile(where, "Seguidores en redes", _number(sum(count.values())),
                       " · ".join(f"{_NETWORK_NAMES[network]} {_number(n)}" for network, n in count.items()))


def _project(project: Project, now: float) -> str:
    tiles = "".join(_tile(project, metric, now) for metric in WEB) + _networks_tile(project, now)
    name = f'<a href="{_e(href(project.host))}">{_e(project.name)}</a>' if project.host else _e(project.name)
    return f'<h2>{name} <small class="muted">{_e(project.host)}</small></h2><div class="tiles">{tiles}</div>'


def render(now: float, home: Path) -> str:
    found = projects(home)
    collected = any(project.data.get("sources") for project in found)
    intro = (f'<p class="muted">Los últimos {DAYS} días de cada proyecto, comparados con los {DAYS} anteriores. '
             "Pulsa una cifra para verla día a día. Se recogen cada 6 horas.</p>")
    if not collected:
        intro += '<p class="box muted">Aún no se ha recogido ninguna cifra. La primera recogida sale sola, en menos de una hora.</p>'
    return c.document(PATH, "Métricas", now, intro + "".join(_project(project, now) for project in found))


def _chart(project: Project, metric: Metric, now: float) -> str:
    today = local_day(now)
    counted, found, wrong = by_day(project, metric.series), total(project, metric.series, today), trouble(project, metric, now)
    title = f'<h2 id="{metric.series[0]}">{_e(metric.title)}</h2>'
    if found.value is None:
        words = wrong or "sin datos en estos días"
        return f'{title}<p class="box muted">Sin datos: {_e(words)}.</p>'
    data = []
    for day in _window(today):
        value = counted.get(day)
        words = f"{day_words(day)}: " + ("sin datos" if value is None else _number(value))
        data.append(charts.Column(value, words, f"/control/dia?{urlencode({'fecha': day.isoformat()})}"))
    notes = [f"<b>{_number(found.value)}</b> en {DAYS} días", _e(_compared(found) or _covered(found))]
    if metric is ORDERS and (sold := sales(project, today)):
        notes.insert(1, _e(sold))
    if metric is CHATS:
        parts = [(words, total(project, (f"chats_{name}",), today).value) for name, words in _CHANNELS]
        notes.append(_e(", ".join(f"{words} {_number(value)}" for words, value in parts if value)))
    if metric is GOOGLE and (seen := total(project, ("google_impressions",), today)).value is not None:
        notes.append(f"{_number(seen.value)} veces en los resultados")
    alert = f'<p class="box">Ojo: {_e(wrong)}.</p>' if wrong else ""
    return (f'{title}<div class="panel"><p>{" · ".join(n for n in notes if n)}</p>'
            f'{charts.columns(data, f"hace {DAYS} días", "hoy", _number)}'
            f'<p class="muted">{_e(metric.what)}</p></div>{alert}')


def _networks(project: Project, now: float) -> str:
    title = '<h1 id="redes" style="margin-top:2.5rem">Redes sociales</h1>'
    count = followers(project)
    if not any(_sources(project, metric) for metric in NETWORKS):
        why = NETWORKS[0].own_missing if project.own else _NO_NETWORK
        return f'{title}<p class="box muted">Sin datos: {_e(why)}.</p>'
    tiles = "".join(f'<div class="tile"><span>Seguidores en {_NETWORK_NAMES[network]}</span><b>{_number(n)}</b></div>'
                    for network, n in count.items())
    return title + (f'<div class="tiles">{tiles}</div>' if tiles else "") + "".join(_chart(project, metric, now) for metric in NETWORKS)


def render_project(now: float, home: Path, host: str) -> Optional[str]:
    project = next((p for p in projects(home) if p.host and p.host == host), None)
    if project is None:
        return None
    body = "".join(_chart(project, metric, now) for metric in WEB) + _networks(project, now)
    return c.document("", f"Métricas de {project.name}", now, body, f'<p class="back"><a href="{PATH}">← Métricas</a></p>')


@router.get(PATH)
def control_metrics(proyecto: str = "") -> HTMLResponse:
    now, home = time.time(), get_hermes_home()
    page = render_project(now, home, proyecto) if proyecto else render(now, home)
    if page is None:
        page = c.document("", "No lo encuentro", now, '<p class="box muted">Ese proyecto ya no está.</p>',
                          f'<p class="back"><a href="{PATH}">← Métricas</a></p>')
        return HTMLResponse(page, status_code=404, headers=_HEADERS)
    return HTMLResponse(page, headers=_HEADERS)
