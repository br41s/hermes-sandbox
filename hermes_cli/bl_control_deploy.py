"""``/control/desplegar``: the owner deploys Hermes, or goes back to the version before (fork-owned).

Hermes cannot restart itself, so this page only leaves a request in ``<home>/deploy/request.json``. A
root program on the server (``ops/hermes-deploy.py``, once a minute) checks it, deploys, tells the owner
on Telegram and writes what this page shows in ``status.json``. The checks that matter are there, not
here: anyone with a shell in Hermes can write that file.

Two pages, as on ``/control/ajustes``: choose, then confirm. Nothing happens on a GET. No JavaScript.
"""

from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from hermes_cli import bl_control as c
from hermes_cli.bl_house_rules_page import _FOREIGN, _form
from hermes_cli.bl_offboarding_page import _FORM_STYLE
from hermes_cli.bl_status import _HEADERS, _age, _e, _time
from hermes_constants import get_hermes_home
from utils import atomic_json_write

router = APIRouter()

PATH = "/control/desplegar"
CONFIRM = f"{PATH}/confirmar"
SEND = f"{PATH}/pedir"
SILENT_SECONDS = 600  # the program writes once a minute, and every 20 s while it waits
PICK_UP_SECONDS = 180
_SILENT = "El programa del servidor que despliega no contesta, así que ahora no se puede desplegar desde aquí."


def _read(home: Path, name: str) -> dict[str, Any]:
    try:
        data = json.loads((home / "deploy" / name).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _seconds(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) else 0.0


def alive(status: dict[str, Any], now: float) -> bool:
    return now - _seconds(status.get("checked_at")) <= SILENT_SECONDS


def _waiting(home: Path, status: dict[str, Any], now: float) -> bool:
    """A request the program has not picked up yet."""
    request = _read(home, "request.json")
    return (bool(request) and now - _seconds(request.get("at")) <= PICK_UP_SECONDS
            and request.get("id") != status.get("handled"))


def _busy(home: Path, status: dict[str, Any], now: float) -> str:
    if status.get("phase") in ("waiting", "deploying"):
        return str(status.get("words") or "Hay un despliegue en marcha.")
    return "Petición enviada. El servidor la recoge en menos de un minuto." if _waiting(home, status, now) else ""


def _offer(status: dict[str, Any]) -> dict[str, Any]:
    offer = status.get("offer")
    return offer if isinstance(offer, dict) and offer.get("sha") else {}


def _choice(status: dict[str, Any], action: str) -> str:
    """The version ``action`` would put, or ""."""
    if action == "deploy":
        return str(_offer(status)["sha"]) if _offer(status).get("published") else ""
    previous = str(status.get("previous") or "")
    return previous if action == "back" and previous != status.get("running") else ""


def _button(action: str, sha: str, words: str) -> str:
    return (f'<form method="post" action="{CONFIRM}"><input type="hidden" name="que" value="{action}">'
            f'<input type="hidden" name="version" value="{_e(sha)}"><button>{_e(words)}</button></form>')


def _news(status: dict[str, Any]) -> str:
    offer = _offer(status)
    if status.get("problem"):
        return f'<p class="box warn">{_e(status["problem"])}</p>'
    if not offer:
        return '<p class="box ok">No hay nada nuevo que desplegar.</p>'
    titles = [str(t) for t in offer.get("titles") or []]
    rest = int(_seconds(offer.get("count"))) - len(titles)
    return ("<h2>Listo para desplegar</h2><ul>" + "".join(f"<li>{_e(t)}</li>" for t in titles)
            + (f"<li>y {rest} más</li>" if rest > 0 else "") + "</ul>"
            + ("" if offer.get("published") else '<p class="box warn">La imagen aún se está construyendo. Tarda unos minutos.</p>'))


def body(home: Path, now: float, problem: str = "") -> str:
    status = _read(home, "status.json")
    parts = [f'<p class="box bad">{_e(problem)}</p>' if problem else ""]
    up, busy = alive(status, now), _busy(home, status, now)
    if busy and up:
        parts.append(f'<p class="box warn">{_e(busy)} Te aviso por Telegram al terminar. <a href="{PATH}">Actualizar</a></p>')
    found = status.get("last")
    last: dict[str, Any] = found if isinstance(found, dict) else {}
    if last.get("words") and not busy:
        parts.append(f'<p class="box {"ok" if last.get("ok") else "bad"}">{_e(last["words"])} '
                     f'<small>{_e(_time(_seconds(last.get("at"))))}</small></p>')
    if not up:
        seen = _seconds(status.get("checked_at"))
        parts.append(f'<p class="box bad">{_SILENT} {_e("Última señal: " + _age(now - seen) + "." if seen else "")}</p>')
    if status.get("running"):
        parts.append(f'<p>Hermes corre la versión <code>{_e(status["running"])}</code>.</p>')
    if up:
        parts.append(_news(status))
    if up and not busy:
        if sha := _choice(status, "deploy"):
            parts.append(_button("deploy", sha, "Desplegar"))
        if sha := _choice(status, "back"):
            parts.append(f'<h2>Si algo va mal</h2><p>La versión anterior es la <code>{_e(sha)}</code>.</p>'
                         + _button("back", sha, "Volver a la anterior"))
    return "".join(parts)


def _page(content: str, title: str = "Despliegues", status: int = 200) -> HTMLResponse:
    return HTMLResponse(c.document(PATH, title, time.time(), content, style=_FORM_STYLE), status_code=status, headers=_HEADERS)


def _refused(problem: str, status: int) -> HTMLResponse:
    return _page(body(get_hermes_home(), time.time(), problem), status=status)


def _checked(form: dict[str, str]) -> str:
    """Why this cannot be asked for now, or ""."""
    home, now = get_hermes_home(), time.time()
    status = _read(home, "status.json")
    if not alive(status, now):
        return _SILENT
    if _busy(home, status, now):
        return "Ya hay un despliegue en marcha."
    if not form.get("version") or form["version"] != _choice(status, form.get("que", "")):
        return "Hay otra versión desde que abriste la página. Míralo otra vez antes de seguir."
    return ""


@router.get(PATH)
def desplegar() -> HTMLResponse:
    return _page(body(get_hermes_home(), time.time()))


@router.post(CONFIRM)
async def confirmar(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _refused(_FOREIGN, 403)
    if problem := _checked(form):
        return _refused(problem, 409)
    back = form["que"] == "back"
    what = "Vuelve a la versión" if back else "Pasa a la versión"
    return _page(
        f'<div class="panel"><p>{what} <b><code>{_e(form["version"][:9])}</code></b>. Hermes, Telegram y esta página se paran unos '
        "minutos. Los mensajes que lleguen mientras tanto se contestan después.</p>"
        f'<form method="post" action="{SEND}"><input type="hidden" name="que" value="{_e(form["que"])}">'
        f'<input type="hidden" name="version" value="{_e(form["version"])}">'
        '<label><input type="checkbox" name="cortar" value="1"> No esperar a los agentes que estén trabajando: cortar lo que hagan</label>'
        f'<button>{"Sí, volver" if back else "Sí, desplegar"}</button> <a href="{PATH}">Dejarlo</a></form></div>',
        "Confirmar la vuelta" if back else "Confirmar el despliegue")


@router.post(SEND)
async def pedir(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _refused(_FOREIGN, 403)
    if problem := _checked(form):
        return _refused(problem, 409)
    folder = get_hermes_home() / "deploy"
    folder.mkdir(mode=0o700, exist_ok=True)
    atomic_json_write(folder / "request.json", {
        "id": secrets.token_hex(16), "action": form["que"], "sha": form["version"], "cut": form.get("cortar") == "1",
        "at": int(time.time())}, mode=0o600)
    return RedirectResponse(PATH, status_code=303, headers=_HEADERS)


def pending(home: Path, now: float) -> tuple[str, str, str]:
    """For the tile on ``/control``: its value, its note and its colour."""
    status = _read(home, "status.json")
    if not status:
        return "Sin preparar", "falta el programa del servidor", ""
    if not alive(status, now):
        return "Sin saber", "el servidor no contesta", "bad"
    if _busy(home, status, now):
        return "En marcha", "un despliegue", "warn"
    count = int(_seconds(_offer(status).get("count")))
    return (str(count), "cambios sin desplegar", "") if count else ("Al día", "nada que desplegar", "ok")
