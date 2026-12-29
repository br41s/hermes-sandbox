"""One project's page of ``/control/metricas``: the last 30 days, a month, or month by month (fork-owned).

The figures and their words are ``bl_metrics/figures.py``. Everything drawn here is escaped: the
addresses, searches and titles come from outside.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any, NamedTuple, Optional
from urllib.parse import unquote, urlencode, urlsplit

from hermes_cli import bl_control as c
from hermes_cli import bl_control_charts as charts
from hermes_cli.bl_control_days import DAYS, day_words, local_day
from hermes_cli.bl_metrics import figures as f
from hermes_cli.bl_status import _e

PATH = "/control/metricas"
FEW = 10  # rows of a table before «ver más»
MANY = 50
MAX_MONTHS = 36
MONTHLY = "meses"

_SOURCES = (("google", "Google"), ("search", "Otros buscadores"), ("ai", "Asistentes de IA"), ("social", "Redes sociales"),
            ("mail", "Correo"), ("web", "Otras webs"), ("direct", "Directo, o no se sabe"))
_DEVICES = (("mobile", "Móvil o tableta"), ("desktop", "Ordenador"))
_GOOGLE_DEVICES = {"DESKTOP": "Ordenador", "MOBILE": "Móvil", "TABLET": "Tableta"}
_COUNTRIES = {
    "esp": "España", "prt": "Portugal", "fra": "Francia", "deu": "Alemania", "ita": "Italia", "gbr": "Reino Unido", "irl": "Irlanda",
    "nld": "Países Bajos", "bel": "Bélgica", "che": "Suiza", "aut": "Austria", "pol": "Polonia", "swe": "Suecia", "nor": "Noruega",
    "dnk": "Dinamarca", "fin": "Finlandia", "rou": "Rumanía", "grc": "Grecia", "cze": "Chequia", "hun": "Hungría", "bgr": "Bulgaria",
    "ukr": "Ucrania", "rus": "Rusia", "tur": "Turquía", "mar": "Marruecos", "dza": "Argelia", "egy": "Egipto", "zaf": "Sudáfrica",
    "nga": "Nigeria", "usa": "Estados Unidos", "can": "Canadá", "mex": "México", "arg": "Argentina", "col": "Colombia", "chl": "Chile",
    "per": "Perú", "ecu": "Ecuador", "ven": "Venezuela", "ury": "Uruguay", "bol": "Bolivia", "cri": "Costa Rica", "gtm": "Guatemala",
    "dom": "República Dominicana", "bra": "Brasil", "ind": "India", "pak": "Pakistán", "bgd": "Bangladés", "tha": "Tailandia",
    "idn": "Indonesia", "phl": "Filipinas", "vnm": "Vietnam", "mys": "Malasia", "sgp": "Singapur", "chn": "China", "hkg": "Hong Kong",
    "jpn": "Japón", "kor": "Corea del Sur", "aus": "Australia", "nzl": "Nueva Zelanda", "are": "Emiratos Árabes Unidos", "isr": "Israel"}


class View(NamedTuple):
    project: f.Project
    now: float
    period: f.Period

    def total(self, name: str) -> Optional[float]:
        return f.total(self.project, (name,), self.period).value


def href(host: str, **more: str) -> str:
    return f"{PATH}?{urlencode({'proyecto': host, **more})}"


# ── the pieces ──────────────────────────────────────────────────────────────

def _group(anchor: str, title: str) -> str:
    return f'<h1 id="{anchor}" style="margin-top:2.5rem">{_e(title)}</h1>'


def _nothing(words: str) -> str:
    return f'<p class="box muted">Sin datos: {_e(words)}.</p>'


def _columns(view: View, counted: dict[date, float], say: Callable[[float], str]) -> str:
    today, data = local_day(view.now), []
    for day in f.days_of(view.period.first, view.period.last):
        value = counted.get(day)
        words = f"{day_words(day)}: " + ("sin datos" if value is None else say(value))
        kept = day > today - timedelta(days=DAYS)  # the page of a day goes no further back
        data.append(charts.Column(value, words, f"/control/dia?{urlencode({'fecha': day.isoformat()})}" if kept else "#"))
    month = view.period.month
    ends = (f"día {view.period.first.day}", f"día {view.period.last.day}") if month else (f"hace {DAYS} días", "hoy")
    return charts.columns(data, *ends, say)


def _chart(view: View, metric: f.Metric, *notes: str) -> str:
    """``notes`` are plain words said beside the total."""
    found, wrong = f.total(view.project, metric.series, view.period), f.trouble(view.project, metric, view.now)
    title = f'<h2 id="{metric.series[0]}">{_e(metric.title)}</h2>'
    if found.value is None:
        return title + _nothing(wrong or "nadie lo contó en estos días")
    said = [f"<b>{_e(metric.say(found.value))}</b> en {_e(view.period.words)}",
            *(_e(note) for note in (f.compared(found, metric.say) or f.covered(found), *notes) if note)]
    alert = f'<p class="box">Ojo: {_e(wrong)}.</p>' if wrong else ""
    return (f'{title}<div class="panel"><p>{" · ".join(said)}</p>{_columns(view, f.by_day(view.project, metric.series), metric.say)}'
            f'<p class="muted">{_e(metric.what)}</p></div>{alert}')


def _table(title: str, heads: Sequence[str], rows: Sequence[Sequence[str]], note: str = "") -> str:
    """``rows`` are cells already escaped. The first ones in sight, the rest behind a click."""
    def body(some: Sequence[Sequence[str]]) -> str:
        head = "".join(f"<th>{_e(h)}</th>" for h in heads)
        lines = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in some)
        return f'<div class="scroll"><table><tr>{head}</tr>{lines}</table></div>'

    rest = rows[FEW:MANY]
    more = f"<details><summary>Ver {len(rest)} más</summary>{body(rest)}</details>" if rest else ""
    return (f'<h3>{_e(title)}</h3>{body(rows[:FEW])}{more}' + (f'<p class="muted">{_e(note)}</p>' if note else ""))


def _shares(title: str, parts: Sequence[tuple[str, float]]) -> str:
    """A bar for each part, of the sum of them all."""
    whole = sum(value for _name, value in parts)
    rows = "".join(f'<div class="row"><header><b>{_e(name)}</b><span>{_e(f.number(value))} · {round(100 * value / whole)} %</span></header>'
                   f"{charts.meter(value / whole)}</div>" for name, value in sorted(parts, key=lambda part: -part[1]) if value)
    return f"<h3>{_e(title)}</h3>{rows}" if rows else ""


def _page_link(host: str, path: str) -> str:
    """To the page itself. What Google names of another host is written whole."""
    where = f"https://{host}{path}" if path.startswith("/") else f"https://{path}"
    return f'<a href="{_e(where)}" target="_blank" rel="noreferrer">{_e(unquote(path))}</a>'


# ── the groups ──────────────────────────────────────────────────────────────

def _web(view: View) -> str:
    project, period = view.project, view.period
    pages = f.per(project, "pageviews", "visits", period)
    seen = view.total("pageviews")
    html = _chart(view, f.VISITS, f"{f.number(seen)} páginas vistas" if seen else "",
                  f"{f.decimal(pages)} páginas por visita" if pages else "")
    parts = [_shares(title, [(words, view.total(f"{prefix}_{name}") or 0) for name, words in names])
             for title, prefix, names in (("De dónde llegan", "from", _SOURCES), ("Con qué", "device", _DEVICES))]
    if rows := f.table(project, "pages", period):
        parts.append(_table("Páginas más vistas", ("Página", "Veces"),
                            [(_page_link(project.host, path), _e(f.number(times))) for path, times in rows]))
    if any(parts):
        html += f'<div class="panel">{"".join(parts)}</div>'
    elif f.noted(project, f.VISITS):
        html += '<p class="muted">Las páginas más vistas, de dónde llegan y con qué aparato: aún sin contar en estos días.</p>'
    return html + _chart(view, f.DOWN, *_availability(view))


def _availability(view: View) -> list[str]:
    down = f.by_day(view.project, ("web_down",))
    bad = sum(1 for day in f.days_of(view.period.first, view.period.last) if down.get(day))
    share = f.per(view.project, "web_down", "web_checked", view.period)
    if share is None:
        return []
    up = f"contestó el {f.decimal(int(1000 * (1 - share)) / 10)} % de las veces"  # rounded down: 99,96 is not 100
    return [f"{bad} {'día' if bad == 1 else 'días'} con alguna caída", up]


def _google(view: View) -> str:
    project, period = view.project, view.period
    seen, clicked, rank = view.total("google_impressions"), f.per(project, "google_clicks", "google_impressions", period), \
        f.per(project, "google_rank", "google_impressions", period)
    html = _chart(view, f.GOOGLE, f"{f.number(seen)} veces en los resultados" if seen is not None else "",
                  f"pulsan el {f.decimal(100 * clicked)} %" if clicked is not None else "",
                  f"posición media {f.decimal(rank)}" if rank else "")

    def named(title: str, table: str, head: str, cell: Callable[[str], str], note: str = "") -> str:
        rows = f.table(project, table, period)
        return _table(title, (head, "Clics", "Veces visto", "% que pulsa", "Posición"),
                      [(cell(label), _e(f.number(clicks)), _e(f.number(times)), _e(f"{f.decimal(100 * clicks / times)} %" if times else "—"),
                        _e(f.decimal(place))) for label, clicks, times, place in rows], note) if rows else ""

    tables = (named("Búsquedas", "google_queries", "Lo que buscaron", _e, "Google se calla las búsquedas poco frecuentes, así que no suman el total.")
              + named("Páginas", "google_pages", "Página", lambda path: _page_link(project.host, path))
              + named("Países", "google_countries", "País", lambda code: _e(_COUNTRIES.get(code, code.upper())))
              + named("Aparatos", "google_devices", "Aparato", lambda name: _e(_GOOGLE_DEVICES.get(name, name))))
    failed = project.data.get("sources", {}).get("google_tables", {}).get("error")
    alert = f'<p class="box">Ojo: no se pudo leer todo el detalle de Google ({_e(failed)}).</p>' if failed else ""
    return html + (f'<div class="panel">{tables}</div>' if tables else "") + alert


def _hundred(view: View, name: str, what: str) -> str:
    share = f.per(view.project, name, "visits", view.period, f.MIN_VISITS)
    return "" if share is None else f"{f.decimal(100 * share)} {what} por cada 100 visitas"


def _sales(view: View) -> str:
    project, period = view.project, view.period
    average, cancelled = f.average_order(project, period), view.total("orders_cancelled")
    html = _chart(view, f.ORDERS, f.sales(project, period), f"{average} por pedido" if average else "",
                  f"cancelados: {f.number(cancelled)}" if cancelled else "", _hundred(view, "orders", "pedidos"))
    if rows := f.table(project, "products", period):
        html += '<div class="panel">' + _table(
            "Productos más pedidos", ("Producto", "Unidades", "Importe"),
            [(_e(name or "Sin nombre"), _e(f.number(units)), _e(f.money(cents / 100, "€"))) for name, units, cents in rows],
            "De los pedidos recibidos, aunque luego se cancelen. Importe sin envío.") + "</div>"
    by_channel = [(words, view.total(f"chats_{name}")) for name, words in f.CHANNELS]
    return (html + _chart(view, f.FORMS, _hundred(view, "forms", "contactos"))
            + _chart(view, f.CHATS, ", ".join(f"{words} {f.number(count)}" for words, count in by_channel if count)))


def _articles(view: View) -> str:
    project, period = view.project, view.period
    html = _chart(view, f.ARTICLES)
    known: dict[str, dict] = project.data.get("articles", {})
    if not known:
        return html
    now, ever = f.clicks_of_articles(project, period), f.clicks_of_articles(project)
    order = sorted(known, key=lambda path: (-(now or {}).get(path, 0), -(ever or {}).get(path, 0), known[path]["fecha"], path))
    rows = [(f'{_link_of(project.host, path, known[path]["titulo"])}', _e(_day(known[path]["fecha"])),
             "—" if now is None else _e(f.number(now.get(path, 0))), "—" if ever is None else _e(f.number(ever.get(path, 0)))) for path in order]
    silent = sum(1 for path in known if not (ever or {}).get(path))
    note = f"En total: {f.number(len(known))}" + (f"; {f.number(silent)} aún sin ningún clic desde Google" if ever is not None else "") + "."
    return html + '<div class="panel">' + _table(
        "Los que más clics traen de Google", ("Artículo", "Publicado", f"Clics en {period.words}", "Clics en total"), rows, note) + "</div>"


def _link_of(host: str, path: str, title: str) -> str:
    return f'<a href="{_e(f"https://{host}{path}")}" target="_blank" rel="noreferrer">{_e(title or path)}</a>'


def _day(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"


def _agents(view: View) -> str:
    note = ("Incluye los agentes comunes y otros proyectos que usan la misma clave." if view.project.own else "")
    found = view.total("ai_spend")
    days = f.total(view.project, ("ai_spend",), view.period).days
    return _articles(view) + _chart(view, f.SPEND, f"{f.dollars(found / days)} al día" if found and days else "", note)


def _networks(view: View) -> str:
    project, period = view.project, view.period
    title = _group("redes", "Redes sociales")
    if not any(f.noted(project, metric) for metric in f.NETWORKS):
        return title + _nothing(f.NETWORKS[0].own_missing if project.own else f.NO_NETWORK)
    instagram, facebook, youtube = f.NETWORKS
    seconds, share = f.per(project, "youtube_seconds", "youtube_views", period), f.per(project, "youtube_percent", "youtube_views", period)
    likes, minutes = view.total("youtube_likes"), view.total("youtube_minutes")
    return title + _followers(view) + _chart(view, instagram) + _chart(view, facebook) + _chart(
        view, youtube, f"{f.number(minutes)} minutos vistos" if minutes else "", f"{f.number(seconds)} segundos de media" if seconds else "",
        f"ven el {f.decimal(share)} % del vídeo" if share else "", f"{f.number(likes)} me gusta" if likes else "") + _posts(view)


def _followers(view: View) -> str:
    kept = {network: {date.fromisoformat(day): count for day, count in by_day.items()}
            for network, by_day in view.project.data.get("followers", {}).items() if network in f.NETWORK_NAMES and by_day}
    panels = ""
    for network, by_day in kept.items():
        days = [day for day in f.days_of(view.period.first, view.period.last) if day in by_day]
        if not days:
            continue
        change = int(by_day[days[-1]] - by_day[days[0]])
        words = (f"{'+' if change > 0 else '−' if change < 0 else ''}{f.number(abs(change))} desde el {days[0]:%d/%m}" if len(days) > 1
                 else "desde hoy se guarda su evolución")
        panels += (f'<h3>{f.NETWORK_NAMES[network]}</h3><p><b>{_e(f.number(by_day[days[-1]]))}</b> · {_e(words)}</p>'
                   f"{_columns(view, by_day, f.number)}")
    return f'<h2 id="seguidores">Seguidores</h2><div class="panel">{panels}</div>' if panels else ""


def _posts(view: View) -> str:
    """What was posted in the period, with what it has got up to now."""
    first, last = view.period.first.isoformat(), view.period.last.isoformat()
    posts = {link: row for link, row in view.project.data.get("posts", {}).items() if first <= str(row.get("fecha")) <= last}

    def figure(row: dict[str, Any], key: str) -> str:
        return "—" if row.get(key) is None else _e(f.number(row[key]))

    html = ""
    for network, name in f.NETWORK_NAMES.items():
        mine = sorted(((link, row) for link, row in posts.items() if row.get("red") == network),
                      key=lambda pair: (-(pair[1].get("vistas") or 0), str(pair[1]["fecha"])))
        if not mine:
            continue
        tube = network == "youtube"
        heads = ("Publicación", "Día", *(() if tube else ("Alcance",)), "Vistas", "Me gusta", "Compartidos",
                 *(("Segundos vistos", "% visto") if tube else ("Comentarios", "Guardados")))
        keys = (*(() if tube else ("alcance",)), "vistas", "likes", "compartidos", *(("segundos", "porcentaje") if tube else ("comentarios", "guardados")))
        rows = [(_post_link(link, row), _e(_day(str(row["fecha"]))), *(figure(row, key) for key in keys)) for link, row in mine]
        html += _table(name, heads, rows)
    return (f'<h2 id="publicaciones">Lo publicado</h2><div class="panel">{html}<p class="muted">Lo que lleva cada publicación hasta hoy. '
            "«—» es que la red no da ese dato.</p></div>") if html else ""


def _post_link(link: str, row: dict[str, Any]) -> str:
    words = _e(str(row.get("texto") or row.get("tipo") or "Ver"))
    return f'<a href="{_e(link)}" target="_blank" rel="noreferrer">{words}</a>' if urlsplit(link).scheme == "https" else words


# ── the pages ───────────────────────────────────────────────────────────────

def _menu(host: str, here: str, months: list[str]) -> str:
    """The two views, and the months beside the one in sight."""
    items = [("", "Últimos 30 días", href(host)), (MONTHLY, "Mes a mes", href(host, vista=MONTHLY))]
    if here in months:
        at = months.index(here)
        items += [(month, f.month_words(month).capitalize(), href(host, mes=month)) for month in months[max(0, at - 1):at + 2]]
    return "<nav>" + "".join(f"<b>{_e(words)}</b>" if key == here else f'<a href="{_e(where)}">{_e(words)}</a>'
                             for key, words, where in items) + "</nav>"


def _by_month(project: f.Project, now: float, months: list[str]) -> str:
    """Each figure, a column a month. A month with days nobody counted says so."""
    today, html = local_day(now), ""
    metrics = (f.VISITS, f.GOOGLE, f.ORDERS, *f.SALES, f.FORMS, f.CHATS, f.ARTICLES, *f.NETWORKS, f.SPEND, f.DOWN)
    for metric in metrics:
        data = []
        for month in months[-MAX_MONTHS:]:
            period = f.of_month(month, today)
            if period is None:  # never: ``months`` gives months that have begun
                continue
            found = f.total(project, metric.series, period)
            words = f"{f.month_words(month)}: " + ("sin datos" if found.value is None else metric.say(found.value))
            if found.value is not None and f.covered(found):
                words += f" ({f.covered(found)})"
            anchor = "orders" if metric in f.SALES else metric.series[0]
            data.append(charts.Column(found.value, words, f"{href(project.host, mes=month)}#{anchor}"))
        if any(column.value is not None for column in data):
            drawing = charts.columns(data, f.month_words(months[-MAX_MONTHS:][0]), f.month_words(months[-1]), metric.say)
            html += f'<h2>{_e(metric.title)}</h2><div class="panel">{drawing}</div>'
    return ('<p class="muted">Pulsa un mes para ver todo su detalle.</p>' + html) if html else _nothing("aún no hay ningún mes")


def render(now: float, home: Path, host: str, month: str = "", view: str = "") -> Optional[str]:
    """None when that project or that month is not there."""
    project = next((p for p in f.projects(home) if p.host and p.host == host), None)
    today = local_day(now)
    period = f.of_month(month, today) if month else f.lately(today)
    if project is None or period is None:
        return None
    months = f.months(project, today)
    menu = _menu(host, month or (MONTHLY if view == MONTHLY else ""), months)
    if view == MONTHLY and not month:
        body = _by_month(project, now, months)
    else:
        seen = View(project, now, period)
        groups = (("web", "La web"), ("google", "Google"), ("ventas", "Ventas y contactos"), ("redes", "Redes sociales"), ("agentes", "Contenido y agentes"))
        menu += '<p class="muted">Ir a: ' + " · ".join(f'<a href="#{anchor}">{words}</a>' for anchor, words in groups) + "</p>"
        body = (_group("web", "La web") + _web(seen) + _group("google", "Google") + _google(seen) + _group("ventas", "Ventas y contactos")
                + _sales(seen) + _networks(seen) + _group("agentes", "Contenido y agentes") + _agents(seen))
    return c.document("", f"Métricas de {project.name}", now, menu + body, f'<p class="back"><a href="{PATH}">← Métricas</a></p>')
