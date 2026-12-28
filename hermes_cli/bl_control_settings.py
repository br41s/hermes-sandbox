"""``/control/ajustes``: the switches, the limits and the models, and changing them (fork-owned).

A change takes two pages: choose the value, then confirm it. Nothing changes on a GET, and a POST
must come from the page itself, as on ``/reglas``. No JavaScript. ``bl_owner_settings.py`` holds what
may be changed and keeps the history; everything else on the page is only shown.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from hermes_cli import bl_control as c
from hermes_cli import bl_owner_settings as own
from hermes_cli.bl_house_rules_page import _FOREIGN, _form
from hermes_cli.bl_offboarding_page import _FORM_STYLE
from hermes_cli.bl_status import _HEADERS, _e, _time
from hermes_cli.profile_env import load_env_file
from hermes_constants import get_hermes_home

router = APIRouter()

PATH = "/control/ajustes"
CONFIRM = f"{PATH}/confirmar"
SAVE = f"{PATH}/guardar"
ENVIRONMENT = "coolify"  # the choice that gives a setting back to the environment
_LIMITS = {name: (what, default) for name, what, default in c.LIMITS}
_SWITCHES = {name: (what, read, scoped) for name, what, read, scoped in c.SWITCHES}
_WHAT = {name: what for name, what, *_rest in c.SWITCHES + c.LIMITS}

# What moving a switch does, said before it is confirmed. The windows come from the code that acts on it:
# LIVE_CATCHUP_DAYS in studio_tool.py, the ledger in social/inbox.py, MAIL_FROM_DAY in seo_onsite.py.
EFFECTS: dict[str, dict[str, str]] = {
    "SHORTS_PUBLISH_MODE": {
        "live": "Los shorts diarios se publican solos y los de Flow cuando los apruebas. También salen los que se quedaron "
                "preparados en los últimos 3 días y los de Flow ya aprobados. En Facebook e Instagram, solo si su "
                "interruptor está encendido.",
        "shadow": "Deja de publicarse cualquier short, en todas las redes. Se siguen preparando y te llegan para que los veas."},
    "META_PUBLISH_MODE": {
        "live": "Los shorts y las entradas del Diario salen también en Facebook e Instagram.",
        "shadow": "No sale nada nuevo en Facebook ni en Instagram. YouTube sigue igual."},
    "SOCIAL_REPLY_MODE": {
        "live": "Contesta en público en Facebook e Instagram, hasta el límite de cada día. También a los comentarios que "
                "dejó en borrador mientras estaba en pruebas.",
        "shadow": "Deja de contestar. Sigue preparando las respuestas, pero nadie las ve."},
    "SOCIAL_DM_MODE": {
        "live": "Quien comente la palabra clave recibe un mensaje privado. También quien la comentó en los últimos 7 días "
                "y solo tiene un borrador.",
        "shadow": "Deja de enviar mensajes privados. Sigue preparándolos, pero no salen."},
    "SEO_CUSTOMER_MAIL": {
        "on": "Cada cliente con el agente SEO recibe un correo al mes, desde el día 5. El del mes pasado sale la próxima "
              "vez que trabaje el agente, si el cliente aún no lo ha recibido.",
        "preview": "Los clientes no reciben nada. El correo de cada uno te llega solo a ti.",
        "off": "No se envía a nadie, tampoco a ti."},
    "BL_WHATSAPP_CONNECT": {
        "on": "Todos los clientes con chat o recepcionista ven cómo conectar su WhatsApp, también para las llamadas. "
              "Antes conviene haber probado una llamada real con un pedido nuestro.",
        "messages": "Todos los clientes con chat ven cómo conectar los mensajes de su WhatsApp. Las llamadas no se ofrecen a nadie.",
        "off": "Ningún cliente puede conectar su WhatsApp. Los que ya lo tienen conectado siguen igual."},
    "GSC_CUSTOMER_SIGNIN": {
        "on": "Los clientes ven el botón de Google. Enciéndelo solo si Google ya ha verificado nuestra aplicación: hasta "
              "entonces les sale el aviso de «aplicación sin verificar».",
        "off": "Los clientes ven los pasos para dar el acceso a mano."},
}


def _outside(home: Path, name: str) -> str:
    """The value without what was chosen here."""
    scoped = name in _LIMITS or _SWITCHES[name][2]
    return c._setting(load_env_file(home / ".env"), name, scoped) or (_LIMITS[name][1] if name in _LIMITS else "")


def _in_force(home: Path, name: str) -> str:
    return own.value(name, home) or _outside(home, name)


def _words(name: str, value: str) -> str:
    """As the page says it: a switch in the words of the code that reads it, set or not."""
    return _SWITCHES[name][1](value)[1] if name in _SWITCHES else own.words(name, value)


def _field(name: str, value: Any) -> str:
    return f'<input type="hidden" name="{name}" value="{_e(value)}">'


def _chooser(home: Path, name: str) -> str:
    chosen, outside, now = own.value(name, home), _outside(home, name), _words(name, _in_force(home, name))
    options = "".join(f'<option value="{_e(o.value)}"{" selected" if _words(name, o.value) == now else ""}>{_e(o.words)}</option>'
                      for o in own.SETTINGS[name])
    if chosen is not None:
        options += f'<option value="{ENVIRONMENT}">El de antes: {_e(_words(name, outside))}</option>'
    return (f'<form method="post" action="{CONFIRM}">{_field("nombre", name)}{_field("base", chosen or "")}'
            f'<select name="valor" aria-label="Valor nuevo">{options}</select> <button>Seguir</button> '
            f'<a href="{PATH}#{_e(name)}">Dejarlo</a></form>')


def _action(home: Path, name: str, changing: str) -> str:
    if name not in own.SETTINGS:
        return '<small class="muted">Fijo</small>'
    if name == changing:
        return _chooser(home, name)
    return (f'<a class="button" href="{PATH}?cambiar={_e(name)}#{_e(name)}" aria-label="Cambiar: {_e(_WHAT[name])}">Cambiar</a>')


def _row(home: Path, name: str, changing: str, value: str, origin: str) -> str:
    """``value`` is already HTML."""
    return (f'<tr id="{_e(name)}"><td>{_e(_WHAT[name])}<small><code>{_e(name)}</code></small></td>'
            f"<td>{value}{c._muted(origin)}</td><td>{_action(home, name, changing)}</td></tr>")


def _switches(home: Path, changing: str) -> str:
    rows = [_row(home, name, changing, c._tag(kind, words), "cambiado aquí" if own.value(name, home) is not None else "")
            for name, _what, kind, words in c.switches(home)]
    return ("<h2>Interruptores</h2>" + c._table(("Qué hace", "Cómo está", ""), rows)
            + '<p class="muted">Antes de confirmar un cambio verás qué va a pasar. Vale desde ese momento, sin reiniciar Hermes.</p>')


def _limits(home: Path, changing: str) -> str:
    rows = []
    for name in _LIMITS:
        origin = ("cambiado aquí" if own.value(name, home) is not None
                  else "" if c._setting(load_env_file(home / ".env"), name) else "el de fábrica")
        rows.append(_row(home, name, changing, _e(own.words(name, _in_force(home, name))), origin))
    return ("<h2>Límites y ajustes</h2>" + c._table(("Qué es", "Valor", ""), rows)
            + '<p class="muted">Un cambio vale desde la siguiente vez que trabaja el agente, sin reiniciar Hermes.</p>')


def _history(home: Path) -> str:
    try:
        entries = [e for e in own.load(home).get("history", []) if isinstance(e, dict)]
    except RuntimeError:
        return ('<p class="box bad">No he podido leer los cambios guardados aquí. Mientras tanto los interruptores están apagados y '
                'los límites son los de Coolify.</p>')
    rows = [f"<tr><td>{_e(_time(e['at']))}</td><td>{_e(_WHAT.get(e.get('name'), e.get('name')))}</td>"
            f"<td>{_e(_words(str(e.get('name')), str(e.get('before'))))}</td>"
            f"<td>{_e('El de antes de cambiarlo aquí' if e.get('after') is None else _words(str(e.get('name')), str(e['after'])))}</td></tr>"
            for e in entries if isinstance(e.get("at"), (int, float))]
    return "<h2>Cambios hechos aquí</h2>" + (
        c._table(("Cuándo", "Qué", "Antes", "Después"), rows) if rows else '<p class="muted">Todavía ninguno.</p>')


def body(home: Path, changing: str = "", message: str = "", problem: str = "") -> str:
    return ((f'<p class="box ok">{_e(message)}</p>' if message else "") + (f'<p class="box bad">{_e(problem)}</p>' if problem else "")
            + _switches(home, changing) + _limits(home, changing) + _history(home) + c.section_models(home) + c.ELSEWHERE)


def _page(content: str, title: str = "Ajustes", status: int = 200) -> HTMLResponse:
    return HTMLResponse(c.document(PATH, title, time.time(), content, style=_FORM_STYLE), status_code=status, headers=_HEADERS)


@router.get(PATH)
def ajustes(cambiar: str = "", hecho: str = "") -> HTMLResponse:
    done = f"Guardado: {_WHAT[hecho]}. Vale desde ahora." if hecho in own.SETTINGS else ""
    return _page(body(get_hermes_home(), cambiar, done))


def _effect(name: str, value: str) -> str:
    text = EFFECTS.get(name, {}).get(value.lower() or own.QUIET.get(name, ""), "")
    return f'<p class="box warn">{_e(text)}</p>' if text else ""


def _refused(problem: str, status: int) -> HTMLResponse:
    return _page(body(get_hermes_home(), problem=problem), status=status)


@router.post(CONFIRM)
async def confirmar(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _refused(_FOREIGN, 403)
    name, new = form.get("nombre", ""), form.get("valor", "")
    if name not in own.SETTINGS or new not in {ENVIRONMENT, *(o.value for o in own.SETTINGS[name])}:
        return _refused("Ese valor no es de los que se pueden elegir, así que no he cambiado nada.", 400)
    home = get_hermes_home()
    before, after = _in_force(home, name), _outside(home, name) if new == ENVIRONMENT else new
    if new != ENVIRONMENT and _words(name, before) == _words(name, after):
        return _refused("Ya tenía ese valor, así que no he cambiado nada.", 400)
    return _page(
        f'<div class="panel"><h2>{_e(_WHAT[name])}</h2><p>Pasa de <b>{_e(_words(name, before))}</b> a '
        f"<b>{_e(_words(name, after))}</b>.</p>{_effect(name, after)}"
        f'<form method="post" action="{SAVE}">{_field("nombre", name)}{_field("valor", new)}{_field("base", form.get("base", ""))}'
        f'<button>Sí, cambiarlo</button> <a href="{PATH}#{_e(name)}">Dejarlo como está</a></form></div>', "Confirmar el cambio")


@router.post(SAVE)
async def guardar(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _refused(_FOREIGN, 403)
    name, new, home = form.get("nombre", ""), form.get("valor", ""), get_hermes_home()
    try:
        before = _in_force(home, name) if name in own.SETTINGS else ""
        own.save(name, None if new == ENVIRONMENT else new, form.get("base", ""), before, home)
    except own.Refused as exc:
        return _refused(str(exc), 409)
    return RedirectResponse(f"{PATH}?hecho={name}#{name}", status_code=303, headers=_HEADERS)
