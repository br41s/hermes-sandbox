"""The figures of ``/control/metricas`` over a stretch of days, and how they are said (fork-owned).

Reads the files of ``bl_metrics`` and draws nothing: the pages are ``bl_control_metrics.py`` and
``bl_control_project.py``. A total never hides that days are missing, and what nobody counted is None.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple, Optional

from hermes_cli import bl_control as c
from hermes_cli.bl_control_days import DAYS
from hermes_cli.bl_metrics import store
from hermes_cli.bl_purge import host_of
from hermes_cli.bl_status import _iso_ts, _time

STALE_SECONDS = 2 * 86400
MIN_VISITS = 30  # fewer make a "per 100 visits" that means nothing
MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def number(value: float) -> str:
    return f"{value:,.0f}".replace(",", ".")


def decimal(value: float) -> str:
    return f"{value:.1f}".replace(".", ",").removesuffix(",0")


def money(value: float, sign: str) -> str:
    return f"{value:,.2f} {sign}".translate(str.maketrans(",.", ".,"))


def dollars(value: float) -> str:
    return money(value, "$")


class Metric(NamedTuple):
    title: str
    series: tuple[str, ...]  # added up
    sources: tuple[str, ...]  # any of them feeds it
    what: str
    own_missing: str  # why BigLobster has no figure
    missing: str  # why a customer has none
    say: Callable[[float], str] = number


VISITS = Metric("Visitas a la web", ("visits",), ("visits",),
                "Cada vez que alguien llega a la web desde fuera. Las cuenta la propia web, sin cookies.",
                "la web aún no ha enviado cifras", "su web no tiene encendido el contador de visitas")
GOOGLE = Metric("Clics desde Google", ("google_clicks",), ("google",),
                "Quien llegó desde una búsqueda de Google. No son todas las visitas, y Google las da con unos 3 días de retraso.",
                "sin acceso a Search Console", "sin acceso a su Search Console")
_NO_PANEL = "su web no tiene nuestro panel"
ORDERS = Metric("Pedidos", ("orders",), ("site", "notices"), "Los recibidos, aunque luego se cancelen.",
                "falta el acceso al buzón", _NO_PANEL)
SALES = tuple(ORDERS._replace(title=f"Ventas en {sign}", series=(name,), say=say)
              for sign, name, say in (("€", "sales_eur", lambda value: money(value, "€")), ("$", "sales_usd", dollars)))
FORMS = Metric("Contactos por correo", ("forms",), ("site", "notices"), "Mensajes del formulario de contacto de la web.",
               "falta el acceso al buzón", _NO_PANEL)
CHATS = Metric("Chats", tuple(f"chats_{x}" for x in ("web", "whatsapp", "facebook", "instagram", "other")), ("chats",),
               "Conversaciones nuevas en el chat de la web, WhatsApp y las redes conectadas.",
               "el chat aún no ha enviado cifras", "sin nuestro chat, o aún no ha enviado cifras")
NO_NETWORK = "sus redes no están conectadas"
NETWORKS = (
    Metric("Instagram, personas alcanzadas", ("instagram_reach",), ("meta",),
           "Cuentas distintas cada día. La suma cuenta otra vez a quien vuelve otro día.", "sin datos de Meta", NO_NETWORK),
    Metric("Facebook, visualizaciones", ("facebook_views",), ("meta",), "De todo lo publicado en la página.", "sin datos de Meta", NO_NETWORK),
    Metric("YouTube, visualizaciones", ("youtube_views",), ("youtube",), "De todo el canal, con unos 2 días de retraso.",
           "sin datos de YouTube", NO_NETWORK),
)
ARTICLES = Metric("Artículos publicados", ("articles",), ("articles",), "Los del blog. En la web de un cliente las traducciones no cuentan.",
                  "aún no se ha leído", _NO_PANEL)
SPEND = Metric("Gasto en IA", ("ai_spend",), ("watch",), "Lo que cobra OpenRouter por día UTC, en las claves del proyecto.",
               "aún no se ha leído", "su clave no consta en OpenRouter", dollars)
DOWN = Metric("Caídas de la web", ("web_down",), ("watch",), "Se mira la web cada hora; se cuenta cada vez que no contestó.",
              "aún no se ha leído", "su web no se mira cada hora")
CHANNELS = (("web", "web"), ("whatsapp", "WhatsApp"), ("facebook", "Facebook"), ("instagram", "Instagram"), ("other", "otros"))
NETWORK_NAMES = {"instagram": "Instagram", "facebook": "Facebook", "youtube": "YouTube"}


class Project(NamedTuple):
    host: str
    name: str
    data: dict
    broken: bool = False  # its file is there and cannot be read

    @property
    def own(self) -> bool:
        return self.host == store.OWN_HOST


class Total(NamedTuple):
    value: Optional[float]
    before: Optional[float]  # the same length of time just before; None unless every day of both is known
    days: int = 0  # how many of the period somebody counted
    asked: int = 0  # of how many


def projects(home: Path) -> list[Project]:
    """Ours first, then each customer by name. A customer whose settings cannot be read has no host."""
    found = [(store.OWN_HOST, "BigLobster")]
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


def days_of(first: date, last: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


class Period(NamedTuple):
    """What a page looks at: the last ``DAYS`` days, or a month."""

    first: date
    last: date  # never after today
    month: str = ""  # "2026-12"

    @property
    def words(self) -> str:
        return month_words(self.month) if self.month else f"{DAYS} días"


def month_words(month: str) -> str:
    return f"{MONTHS[int(month[5:]) - 1]} de {month[:4]}"


def lately(today: date) -> Period:
    return Period(today - timedelta(days=DAYS - 1), today)


def of_month(month: str, today: date) -> Optional[Period]:
    """None for something that is not a month, or is still to come."""
    try:
        first = date.fromisoformat(f"{month}-01")
    except ValueError:
        return None
    after = (first + timedelta(days=32)).replace(day=1)
    return Period(first, min(today, after - timedelta(days=1)), f"{first:%Y-%m}") if first <= today else None


def before(month: Period) -> Period:
    last = month.first - timedelta(days=1)
    return Period(last.replace(day=1), last, f"{last:%Y-%m}")


def total(project: Project, series: tuple[str, ...], period: Period) -> Total:
    """The period added up. The last ``DAYS`` days end on the last one counted: Google and YouTube come late."""
    counted = by_day(project, series)
    if period.month:
        now, then = days_of(period.first, period.last), days_of(*before(period)[:2])
        whole = (period.last + timedelta(days=1)).day == 1
        if not any(day in counted for day in now):
            return Total(None, None)
    else:
        last = max((day for day in counted if day <= period.last), default=None)
        if last is None or last < period.first - timedelta(days=1):
            return Total(None, None)
        now, whole = days_of(last - timedelta(days=DAYS - 1), last), True
        then = [day - timedelta(days=DAYS) for day in now]
    whole = whole and all(day in counted for day in now + then)
    return Total(sum(counted.get(day, 0) for day in now), sum(counted[day] for day in then) if whole else None,
                 sum(day in counted for day in now), len(now))


def per(project: Project, over: str, under: str, period: Period, least: float = 1) -> Optional[float]:
    """One series divided by another, only on the days both were counted; None with less than ``least`` below."""
    above, below = by_day(project, (over,)), by_day(project, (under,))
    days = [day for day in days_of(period.first, period.last) if day in above and day in below]
    amount = sum(below[day] for day in days)
    return sum(above[day] for day in days) / amount if amount >= least else None


def table(project: Project, name: str, period: Period) -> Optional[list[list]]:
    """What the period was made of, the most first: ``[[label, figure, …], …]``; None when nobody counted it."""
    kept = project.data.get("tables", {}).get(name, {})
    if (rows := kept.get(period.month or store.RECENT)) is not None:
        return rows
    first, last = period.first.isoformat(), period.last.isoformat()
    days = [by_label for day, by_label in project.data.get("daily", {}).get(name, {}).items() if first <= day <= last]
    return store.add_up(days) if days else None


def compared(found: Total, say: Callable[[float], str] = number) -> str:
    if found.value is None or found.before is None:
        return ""
    if found.before < 10:  # a percentage of so few says nothing
        return f"antes {say(found.before)}"
    change = round(100 * (found.value / found.before - 1))
    return f"{'+' if change > 0 else '−' if change < 0 else ''}{abs(change)} % · antes {say(found.before)}"


def covered(found: Total) -> str:
    return "" if found.days == found.asked else f"solo {found.days} {'día' if found.days == 1 else 'días'} con datos"


def noted(project: Project, metric: Metric) -> list[dict]:
    known = project.data.get("sources", {})
    return [known[name] for name in metric.sources if name in known]


def trouble(project: Project, metric: Metric, now: float) -> str:
    """Why the figure is missing or old; "" when its source answered lately."""
    if project.broken:
        return "no se pueden leer sus datos"
    found = noted(project, metric)
    if not found:
        return metric.own_missing if project.own else metric.missing
    at = max((ts for ts in (_iso_ts(source.get("at")) for source in found) if ts), default=None)
    error = next((str(source["error"]) for source in found if source.get("error")), "")
    if error:
        return f"no se pudo leer ({error})" + (f"; lo último es del {_time(at)}" if at else "")
    if metric.sources == ("watch",) and not by_day(project, metric.series):  # the watcher answers, but not about this
        return metric.own_missing if project.own else metric.missing
    if at is None or now - at > STALE_SECONDS:
        return f"sin actualizar desde el {_time(at)}" if at else "sin datos todavía"
    return ""


def sales(project: Project, period: Period) -> str:
    """What the orders of the period add up to, in each currency."""
    parts = [(total(project, (name,), period).value, sign) for name, sign in (("sales_eur", "€"), ("sales_usd", "$"))]
    return " y ".join(money(value, sign) for value, sign in parts if value)


def average_order(project: Project, period: Period) -> str:
    """Only with one currency: two cannot be averaged together."""
    sold = [(total(project, (name,), period).value, sign) for name, sign in (("sales_eur", "€"), ("sales_usd", "$"))]
    sold, orders = [(value, sign) for value, sign in sold if value], total(project, ("orders",), period).value
    return money(sold[0][0] / orders, sold[0][1]) if len(sold) == 1 and orders else ""


def followers(project: Project) -> dict[str, int]:
    """Each network's last count."""
    found = project.data.get("followers", {})
    return {network: found[network][max(found[network])] for network in NETWORK_NAMES if found.get(network)}


def clicks_of_articles(project: Project, period: Optional[Period] = None) -> Optional[dict[str, int]]:
    """``{path: clicks from Google}`` in the period, or in every month kept. None when Google was not read."""
    kept = project.data.get("tables", {}).get("google_articles")
    if not kept:
        return None
    wanted: Iterable[str] = [period.month or store.RECENT] if period else [name for name in kept if name != store.RECENT]
    found: dict[str, int] = {}
    for name in wanted:
        for path, clicks, *_rest in kept.get(name, []):
            found[path] = found.get(path, 0) + clicks
    return found


def months(project: Project, today: date) -> list[str]:
    """Every month with some daily figure, oldest first and without holes."""
    first = min((day[:7] for by_day in project.data.get("series", {}).values() for day in by_day), default="")
    found = []
    while first and first <= f"{today:%Y-%m}":
        found.append(first)
        first = f"{(date.fromisoformat(f'{first}-01') + timedelta(days=32)):%Y-%m}"
    return found
