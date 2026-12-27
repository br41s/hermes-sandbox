"""``/control/ajustes``: the switches, the limits and the models, and changing a limit (fork-owned).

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


def _outside(home: Path, name: str) -> str:
    """The value without what was chosen here."""
    return c._setting(load_env_file(home / ".env"), name) or _LIMITS[name][1]


def _in_force(home: Path, name: str) -> str:
    return own.value(name, home) or _outside(home, name)


def _field(name: str, value: Any) -> str:
    return f'<input type="hidden" name="{name}" value="{_e(value)}">'


def _chooser(home: Path, name: str) -> str:
    chosen, outside, now = own.value(name, home), _outside(home, name), _in_force(home, name)
    options = "".join(f'<option value="{_e(o.value)}"{" selected" if o.value == now else ""}>{_e(o.words)}</option>'
                      for o in own.SETTINGS[name])
    if chosen is not None:
        options += f'<option value="{ENVIRONMENT}">El de antes: {_e(own.words(name, outside))}</option>'
    return (f'<form method="post" action="{CONFIRM}">{_field("nombre", name)}{_field("base", chosen or "")}'
            f'<select name="valor" aria-label="Valor nuevo">{options}</select> <button>Seguir</button> '
            f'<a href="{PATH}#{_e(name)}">Dejarlo</a></form>')


def _limits(home: Path, changing: str) -> str:
    rows = []
    for name, (what, _default) in _LIMITS.items():
        value, chosen = _in_force(home, name), own.value(name, home)
        origin = "cambiado aquí" if chosen is not None else "" if c._setting(load_env_file(home / ".env"), name) else "el de fábrica"
        if name not in own.SETTINGS:
            action = '<small class="muted">Fijo</small>'
        elif name == changing:
            action = _chooser(home, name)
        else:
            action = f'<a class="button" href="{PATH}?cambiar={_e(name)}#{_e(name)}" aria-label="Cambiar: {_e(what)}">Cambiar</a>'
        rows.append(f'<tr id="{_e(name)}"><td>{_e(what)}<small><code>{_e(name)}</code></small></td>'
                    f"<td>{_e(own.words(name, value))}{c._muted(origin)}</td><td>{action}</td></tr>")
    return ("<h2>Límites y ajustes</h2>" + c._table(("Qué es", "Valor", ""), rows)
            + '<p class="muted">Un cambio vale desde la siguiente vez que trabaja el agente, sin reiniciar Hermes.</p>')


def _history(home: Path) -> str:
    try:
        entries = [e for e in own.load(home).get("history", []) if isinstance(e, dict)]
    except RuntimeError:
        return ('<p class="box bad">No he podido leer los cambios guardados aquí. Mientras tanto valen los de Coolify.</p>')
    rows = [f"<tr><td>{_e(_time(e['at']))}</td><td>{_e(_LIMITS.get(e.get('name'), (e.get('name'),))[0])}</td>"
            f"<td>{_e(own.words(str(e.get('name')), str(e.get('before'))))}</td>"
            f"<td>{_e('El de antes de cambiarlo aquí' if e.get('after') is None else own.words(str(e.get('name')), str(e['after'])))}</td></tr>"
            for e in entries if isinstance(e.get("at"), (int, float))]
    return "<h2>Cambios hechos aquí</h2>" + (
        c._table(("Cuándo", "Qué", "Antes", "Después"), rows) if rows else '<p class="muted">Todavía ninguno.</p>')


def body(home: Path, changing: str = "", message: str = "", problem: str = "") -> str:
    return ((f'<p class="box ok">{_e(message)}</p>' if message else "") + (f'<p class="box bad">{_e(problem)}</p>' if problem else "")
            + c.section_switches(home) + _limits(home, changing) + _history(home) + c.section_models(home) + c.ELSEWHERE)


def _page(content: str, title: str = "Ajustes", status: int = 200) -> HTMLResponse:
    return HTMLResponse(c.document(PATH, title, time.time(), content, style=_FORM_STYLE), status_code=status, headers=_HEADERS)


@router.get(PATH)
def ajustes(cambiar: str = "", hecho: str = "") -> HTMLResponse:
    done = f"Guardado: {_LIMITS[hecho][0]}. Vale desde ahora." if hecho in own.SETTINGS else ""
    return _page(body(get_hermes_home(), cambiar, done))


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
    if new != ENVIRONMENT and before == after:
        return _refused("Ya tenía ese valor, así que no he cambiado nada.", 400)
    return _page(
        f'<div class="panel"><h2>{_e(_LIMITS[name][0])}</h2><p>Pasa de <b>{_e(own.words(name, before))}</b> a '
        f"<b>{_e(own.words(name, after))}</b>.</p>"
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
