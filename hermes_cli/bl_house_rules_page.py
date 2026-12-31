"""``/reglas``: every assistant's rules, one folded row each, edited by the owner (fork-owned).

BigLobster's and Shoroban's are one free text, kept by ``bl_house_rules.py``. Every other customer's
are the seven questions of the connect flow: Hermes keeps them for a WordPress customer
(``bl_business_rules.py``) and the site's panel does for a bl-site one, so opening that row asks the
site. What every assistant shares is code, so its row is read-only. Only the open row is read (``?ver=``): a page view never signs in to every customer's site.

It sits behind the panel's login: never add it to the dashboard-auth public allowlist. Nothing
changes on a GET, and a POST must come from the page itself, as on ``/bajas``. A save over a text
someone changed meanwhile is refused. No JavaScript; every dynamic value is escaped, and no key of
the registry is ever shown.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, NamedTuple, Optional
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from hermes_cli import bl_business_rules, bl_chat_registry
from hermes_cli import bl_house_rules as rules
from hermes_cli import bl_purge
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import rules as connect_rules
from hermes_cli.bl_offboarding_page import _FORM_STYLE
from hermes_cli.bl_status import _HEADERS, _STYLE, _e, _time, nav

router = APIRouter()

PATH = "/reglas"
COMMON = "comunes"
# An accented letter is six bytes in a form, so this never cuts a text of MAX_CHARS.
_MAX_FORM_BYTES = rules.MAX_CHARS * 12
_PAGE_STYLE = """
textarea{font:.9rem/1.5 ui-monospace,Menlo,monospace;width:100%;box-sizing:border-box;padding:.7rem;border:1px solid #b9b0a4;border-radius:6px}
.fold{display:flex;gap:1rem;align-items:center;justify-content:space-between}
.fold b,.fold small{display:block}
.fold .button{flex:none}
.card label{margin-top:.9rem}
"""
_DONE = {
    "guardado": "Guardado. El chat y Ali lo usan en un minuto.",
    "restaurado": "Hecho. El chat y Ali vuelven al texto original en un minuto.",
    "cliente": "Guardado. Su asistente lo usa en unos minutos.",
}
_FOREIGN = "La petición no venía de esta página, así que no he guardado nada."
_GONE = "Ese asistente ya no está en la lista, así que no he guardado nada."
_INTRO = {
    rules.NAME: "Lo que el chat de biglobster.top, el WhatsApp y Ali saben de cómo vendemos. Los productos y los "
                "precios de la web les llegan aparte. Esto no cambia nada de los clientes.",
}
_INTRO_CUSTOMER = "Lo que su chat y Ali saben de cómo trabaja. Los datos y el catálogo de su web les llegan aparte."


class Shown(NamedTuple):
    """What a refused save puts back on the page: the owner's draft, and the base it was made on."""
    draft: Any  # the text, or a customer's seven answers
    base: str


# ── the texts the lead bot keeps as a file ──────────────────────────────────

def _hidden(key: str, base: str) -> str:
    return (f'<input type="hidden" name="quien" value="{_e(key)}">'
            f'<input type="hidden" name="base" value="{_e(base)}">')


def _house_note(name: str) -> str:
    try:
        state = rules.load(name)
    except RuntimeError:
        return "No se puede leer"
    return f"Editado aquí el {_time(state['updated_at'])}" if state.get("text") else "Texto original"


def _house_body(name: str, shown: Optional[Shown], site_wins: bool) -> str:
    try:
        state = rules.load(name)
    except RuntimeError:
        return ('<p class="box bad">No he podido leer el texto guardado. El chat y Ali siguen con el último que '
                "recibieron.</p>")
    try:
        source, text = rules.original(name), rules.current(state, name)
    except OSError:
        return '<p class="box bad">No he podido leer el texto original. El chat y Ali siguen con el último que recibieron.</p>'
    own = bool(state.get("text"))
    status = (f"Este texto se guardó aquí el {_e(_time(state['updated_at']))}." if own
              else "Es el texto original, el que viene de serie.")
    drift = own and state.get("source") != rules.digest(source)
    hidden = _hidden(name, shown.base if shown else rules.digest(text))
    versions = "".join(
        f'<details><summary>En uso hasta el {_e(_time(old["until"]))}</summary><pre>{_e(old["text"])}</pre></details>'
        for old in state.get("history") or [])
    return (f'<p class="muted">{_e(_INTRO.get(name, _INTRO_CUSTOMER))}</p>'
            + ('<p class="box warn">Este cliente ya tiene reglas escritas en el panel de su web, y son las que mandan. '
               "Lo que cambies aquí no se usa mientras las tenga.</p>" if site_wins else "")
            + f'<p class="box muted">{status}</p>'
            + ('<p class="box warn">El texto original ha cambiado después de tu última edición. Sigue mandando el tuyo; '
               "compáralos por si te interesa copiar algo.</p>" if drift else "")
            + f'<form method="post" action="{PATH}">{hidden}'
            f'<label>Texto de las reglas, máximo {rules.MAX_CHARS} caracteres (el guardado tiene {len(text)})<br>'
            f'<textarea name="texto" rows="32" required>\n{_e(shown.draft if shown else text)}</textarea></label>'
            "<button>Guardar</button></form>"
            + (f"<h3>Texto original</h3><details><summary>Verlo</summary><pre>{_e(source)}</pre></details>"
               f'<form method="post" action="{PATH}/original">{hidden}<button>Volver al texto original</button></form>' if own else "")
            + "<h3>Versiones anteriores</h3>"
            + (f'<p class="muted">Para recuperar una, cópiala en el cuadro y guarda. Se conservan las últimas {rules.MAX_VERSIONS}.</p>{versions}'
               if versions else '<p class="muted">Todavía ninguna.</p>'))


# ── what every assistant shares ─────────────────────────────────────────────

def _common_body() -> str:
    try:
        chat, voice = rules.common_chat(), rules.common_voice()
    except (OSError, ValueError):
        return '<p class="box bad">No he podido leer las reglas comunes.</p>'
    return ('<p class="muted">Valen para todos, BigLobster incluido, y se suman a las de cada uno.</p>'
            '<p class="box muted">Aquí solo se leen. Un cambio llega a todos los clientes a la vez, y el guion de Ali hay '
            "que probarlo con llamadas simuladas antes de publicarlo. Para cambiar algo, pídelo en el proyecto.</p>"
            f"<details><summary>Chat y WhatsApp</summary><pre>{_e(chat)}</pre></details>"
            "<details><summary>Ali, la recepcionista</summary>"
            '<p class="muted">Es el guion preparado. Cada línea de teléfono usa el último que se publicó en ella, que '
            f"puede ser anterior a este.</p><pre>{_e(voice)}</pre></details>")


# ── a customer's seven answers ──────────────────────────────────────────────

def _site(customer: dict) -> dict:
    # The panel password and the current address are read from the profile's own .env.
    return {"profile": customer["profile"], "site_url": customer["site_url"], "platform": customer["platform"],
            "panel_password": ""}


async def _answers(customer: dict) -> Optional[dict]:
    """The customer's rules, blank when they wrote none; None when their site cannot be read."""
    if customer["platform"] == "bl-site":
        return await asyncio.to_thread(connect_rules.site_rules, _site(customer))
    async with rental._state_lock:
        return bl_business_rules.load(customer["profile"]) or bl_business_rules.normalize({})


def _digest(answers: dict) -> str:
    return rules.digest(json.dumps(answers, sort_keys=True, ensure_ascii=False))


def _customer_body(customer: dict, answers: Optional[dict], shown: Optional[Shown]) -> str:
    if answers is None and shown is None:
        return '<p class="box bad">No he podido leer las reglas en su web. Prueba otra vez en unos minutos.</p>'
    where = ("las tiene en el panel de su web, en Mi sitio, Asistente de IA" if customer["platform"] == "bl-site"
             else "las cambia con el enlace que recibió por correo")
    blank = answers is not None and bl_business_rules.is_empty(answers)
    values, base = (shown.draft, shown.base) if shown else (answers, _digest(answers or {}))
    return (f'<p class="muted">Son las mismas que ve el cliente: {where}. Lo que guardes aquí le cambia las suyas.</p>'
            + ('<p class="box warn">Todavía no ha escrito ninguna. Su asistente responde solo con lo que dice su web.</p>'
               if blank else "")
            + f'<form method="post" action="{PATH}">{_hidden(customer["account"], base)}'
            f'{connect_rules.fields_html(values or {})}<button>Guardar</button></form>')


# ── the page ────────────────────────────────────────────────────────────────

async def _customers() -> Optional[list[dict]]:
    """The customers with an assistant; None when the registry cannot be read."""
    try:
        return await bl_chat_registry.assistants()
    except RuntimeError:
        return None


async def _site_wins(name: str) -> bool:
    """True when the customer's own site already publishes rules, which the bot prefers to ours."""
    profile = f"bl-{name}"
    url = bl_purge.profile_site(profile)
    if name == rules.NAME or not url:
        return False
    found = await _answers({"profile": profile, "site_url": url, "platform": "bl-site"})
    return found is not None and not bl_business_rules.is_empty(found)


def _row(key: str, name: str, note: str, body: Optional[str]) -> str:
    """One assistant: folded when ``body`` is None. The button is a link, so nothing needs JavaScript."""
    opened = body is not None
    href, label = (PATH, "Plegar") if opened else (f"{PATH}?ver={_e(key)}#r-{_e(key)}", "Desplegar")
    return (f'<section class="card" id="r-{_e(key)}"><div class="fold"><div><b>{_e(name)}</b><small>{_e(note)}</small></div>'
            f'<a class="button" href="{href}" aria-expanded="{"true" if opened else "false"}" '
            f'aria-label="{label} las reglas de {_e(name)}">{label}</a></div>{body or ""}</section>')


async def render(ver: str = "", message: str = "", problem: str = "", shown: Optional[Shown] = None) -> str:
    customers = await _customers()
    notes = ((f'<p class="box ok">{_e(message)}</p>' if message else "")
             + (f'<p class="box bad">{_e(problem)}</p>' if problem else ""))
    rows = [_row(COMMON, "Comunes a todos", "Solo lectura", notes + _common_body() if ver == COMMON else None)]
    for name, label in rules.NAMES.items():
        body = notes + _house_body(name, shown, await _site_wins(name)) if ver == name else None
        rows.append(_row(name, label, _house_note(name), body))
    for customer in customers or []:
        key = customer["account"]
        body = notes + _customer_body(customer, await _answers(customer), shown) if ver == key else None
        rows.append(_row(key, customer["name"], urlsplit(customer["site_url"]).netloc, body))
    known = ver == COMMON or ver in rules.NAMES or any(c["account"] == ver for c in customers or [])
    return ('<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f"<title>Reglas</title><style>{_STYLE}{_FORM_STYLE}{_PAGE_STYLE}</style></head><body><main>"
            f"{nav(PATH)}<h1>Reglas</h1>"
            '<p class="muted">Lo que el chat y la recepcionista de cada uno saben además de lo que dice su web.</p>'
            + ("" if known else notes)
            + ('<p class="box bad">No he podido leer la lista de clientes, así que aquí abajo faltan.</p>'
               if customers is None else "")
            + "".join(rows) + "</main></body></html>")


async def _page(status: int = 200, **kwargs) -> HTMLResponse:
    return HTMLResponse(await render(**kwargs), status_code=status, headers=_HEADERS)


async def _form(request: Request) -> Optional[dict[str, str]]:
    """The form, or None when the request did not come from this page."""
    if request.headers.getlist("sec-fetch-site") != ["same-origin"]:
        return None
    raw = await request.body()
    if len(raw) > _MAX_FORM_BYTES:
        return {"enorme": "1"}
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True).items()}


def _back(key: str, done: str) -> Response:
    return RedirectResponse(f"{PATH}?ver={key}&hecho={done}#r-{key}", status_code=303, headers=_HEADERS)


@router.get(PATH)
async def reglas(ver: str = "", hecho: str = "") -> HTMLResponse:
    return await _page(ver=ver, message=_DONE.get(hecho, ""))


@router.post(PATH)
async def guardar(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return await _page(403, problem=_FOREIGN)
    if form.get("enorme"):
        return await _page(413, problem=f"El texto pasa mucho del máximo de {rules.MAX_CHARS} caracteres. No he guardado nada.")
    key, base = form.get("quien", ""), form.get("base", "")
    if key not in rules.NAMES:
        return await _save_customer(key, base, form)
    draft = form.get("texto", "")
    try:
        await rules.store(rules.clean(draft), base, key)
    except rules.Refused as exc:
        # The owner's text stays in the box, and so does its base: saving again cannot skip the check.
        return await _page(400, ver=key, problem=str(exc), shown=Shown(draft, base))
    return _back(key, "guardado")


async def _save_customer(key: str, base: str, form: dict[str, str]) -> Response:
    customer = next((c for c in await _customers() or [] if c["account"] == key), None)
    if customer is None:
        return await _page(404, problem=_GONE)
    answers = bl_business_rules.normalize(form)  # an unchecked box is absent: False

    async def refused(problem: str) -> Response:
        return await _page(400, ver=key, problem=problem, shown=Shown(answers, base))

    now = await _answers(customer)
    if now is None:
        return await refused("No he podido leer las reglas que tiene en su web, así que no he guardado nada. Prueba en unos minutos.")
    if _digest(now) != base:
        return await refused(rules.CHANGED)
    if customer["platform"] == "bl-site":
        problem = await asyncio.to_thread(connect_rules.push_rules, _site(customer), answers)
        if problem:
            old = problem.startswith("old_site")
            return await refused("Su web necesita una actualización antes de poder guardar reglas." if old
                                 else "Su web no ha aceptado el cambio. Prueba en unos minutos.")
    else:
        await bl_business_rules.save(customer["profile"], answers)
    return _back(key, "cliente")


@router.post(f"{PATH}/original")
async def volver(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return await _page(403, problem=_FOREIGN)
    key = form.get("quien", "")
    if key not in rules.NAMES:
        return await _page(404, problem=_GONE)
    try:
        await rules.store(None, form.get("base", ""), key)
    except rules.Refused as exc:
        return await _page(409, ver=key, problem=str(exc))
    return _back(key, "restaurado")
