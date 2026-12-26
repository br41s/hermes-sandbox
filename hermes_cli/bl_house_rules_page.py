"""``/reglas``: the page where the owner edits BigLobster's own rules (fork-owned).

It sits behind the panel's login: never add it to the dashboard-auth public allowlist. Nothing
changes on a GET, and a POST must come from the page itself, as on ``/bajas``. The text is kept by
``bl_house_rules.py``. No JavaScript; every dynamic value is escaped.
"""

from __future__ import annotations

from typing import Optional
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from hermes_cli import bl_house_rules as rules
from hermes_cli.bl_offboarding_page import _FORM_STYLE, _HEADERS
from hermes_cli.bl_status import _STYLE, _e, _time, nav

router = APIRouter()

PATH = "/reglas"
# An accented letter is six bytes in a form, so this never cuts a text of MAX_CHARS.
_MAX_FORM_BYTES = rules.MAX_CHARS * 12
_PAGE_STYLE = """
textarea{font:.9rem/1.5 ui-monospace,Menlo,monospace;width:100%;box-sizing:border-box;padding:.7rem;border:1px solid #b9b0a4;border-radius:6px}
"""
_DONE = {
    "guardado": "Guardado. El chat y Ali lo usan en un minuto.",
    "restaurado": "Hecho. El chat y Ali vuelven al texto original en un minuto.",
}
_FOREIGN = "La petición no venía de esta página, así que no he guardado nada."


def render(message: str = "", problem: str = "", draft: Optional[str] = None, base: str = "") -> str:
    state = rules.load()
    source, text = rules.original(), rules.current(state)
    own = bool(state.get("text"))
    status = (f"Este texto se guardó aquí el {_e(_time(state['updated_at']))}." if own
              else "Es el texto original, el que viene con el asistente.")
    drift = own and state.get("source") != rules.digest(source)
    hidden = f'<input type="hidden" name="base" value="{_e(base or rules.digest(text))}">'
    versions = "".join(
        f'<details><summary>En uso hasta el {_e(_time(old["until"]))}</summary><pre>{_e(old["text"])}</pre></details>'
        for old in state.get("history") or [])
    return ('<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f"<title>Reglas de BigLobster</title><style>{_STYLE}{_FORM_STYLE}{_PAGE_STYLE}</style></head><body><main>"
            f"{nav(PATH)}<h1>Reglas de BigLobster</h1>"
            '<p class="muted">Lo que el chat de biglobster.top, el WhatsApp y Ali saben de cómo vendemos. Los productos y '
            "los precios de la web les llegan aparte. Esto no cambia nada de los clientes.</p>"
            + (f'<p class="box ok">{_e(message)}</p>' if message else "")
            + (f'<p class="box bad">{_e(problem)}</p>' if problem else "")
            + f'<p class="box muted">{status}</p>'
            + ('<p class="box warn">El texto original ha cambiado después de tu última edición. Sigue mandando el tuyo; '
               "compáralos por si te interesa copiar algo.</p>" if drift else "")
            + f'<form method="post" action="{PATH}">{hidden}'
            f'<label>Texto de las reglas, máximo {rules.MAX_CHARS} caracteres (el guardado tiene {len(text)})<br>'
            f'<textarea name="texto" rows="32" required>\n{_e(text if draft is None else draft)}</textarea></label>'
            "<button>Guardar</button></form>"
            + (f"<h2>Texto original</h2><details><summary>Verlo</summary><pre>{_e(source)}</pre></details>"
               f'<form method="post" action="{PATH}/original">{hidden}<button>Volver al texto original</button></form>' if own else "")
            + "<h2>Versiones anteriores</h2>"
            + (f'<p class="muted">Para recuperar una, cópiala en el cuadro y guarda. Se conservan las últimas {rules.MAX_VERSIONS}.</p>{versions}'
               if versions else '<p class="muted">Todavía ninguna.</p>')
            + "</main></body></html>")


def _page(status: int = 200, **kwargs) -> HTMLResponse:
    return HTMLResponse(render(**kwargs), status_code=status, headers=_HEADERS)


async def _form(request: Request) -> Optional[dict[str, str]]:
    """The form, or None when the request did not come from this page."""
    if request.headers.getlist("sec-fetch-site") != ["same-origin"]:
        return None
    raw = await request.body()
    if len(raw) > _MAX_FORM_BYTES:
        return {"texto": "", "base": "", "enorme": "1"}
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace"), keep_blank_values=True).items()}


def _back(done: str) -> Response:
    return RedirectResponse(f"{PATH}?hecho={done}", status_code=303, headers=_HEADERS)


@router.get(PATH)
async def reglas(hecho: str = "") -> HTMLResponse:
    return _page(message=_DONE.get(hecho, ""))


@router.post(PATH)
async def guardar(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _page(403, problem=_FOREIGN)
    if form.get("enorme"):
        return _page(413, problem=f"El texto pasa mucho del máximo de {rules.MAX_CHARS} caracteres. No he guardado nada.")
    draft, base = form.get("texto", ""), form.get("base", "")
    try:
        await rules.store(rules.clean(draft), base)
    except rules.Refused as exc:
        # The owner's text stays in the box, and so does its base: saving again cannot skip the check.
        return _page(400, problem=str(exc), draft=draft, base=base)
    return _back("guardado")


@router.post(f"{PATH}/original")
async def volver(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _page(403, problem=_FOREIGN)
    try:
        await rules.store(None, form.get("base", ""))
    except rules.Refused as exc:
        return _page(409, problem=str(exc))
    return _back("restaurado")
