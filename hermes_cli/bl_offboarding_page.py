"""``/bajas``: the owner's page for customers who leave (fork-owned).

Lists each cancelled customer with their date, offers the copy of their website, undoes a
cancellation, starts one by hand (a customer without an order here, or who wrote to cancel) and
holds the only button that deletes a customer's data (``hermes_cli/bl_offboarding.py``).

It stays behind the panel's login: never add it to the dashboard-auth public allowlist. Nothing
changes on a GET. A POST must come from this page (``Sec-Fetch-Site: same-origin``, which a page
cannot set, on top of the dashboard's own check), and deleting also needs the customer's profile
typed in full. No JavaScript; every dynamic value is escaped.
"""

from __future__ import annotations

import time
from typing import Optional
from urllib.parse import parse_qs, quote

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from hermes_cli import bl_offboarding as off
from hermes_cli import bl_purge
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_status import _HEADERS, _STYLE, _e, nav
from hermes_cli.web_server_surface import surface
from tools.bl_site_backup import archives

router = APIRouter()

PATH = "/bajas"
_MAX_FORM_BYTES = 4096
_FORM_STYLE = """
form{margin:.6rem 0}
label{display:block;margin:.4rem 0}
input[type=text],select{font:inherit;padding:.45rem .6rem;border:1px solid #b9b0a4;border-radius:6px;max-width:100%;box-sizing:border-box}
button,.button{font:inherit;display:inline-block;padding:.5rem .9rem;border-radius:6px;border:1px solid #6b645c;background:#fff;color:#1d1b19;text-decoration:none;cursor:pointer}
button.danger{background:#b91c1c;border-color:#b91c1c;color:#fff}
summary{cursor:pointer;margin:.6rem 0}
"""
_DONE = {
    "iniciada": "Baja iniciada: los agentes están apagados.",
    "deshecha": "Baja deshecha: los agentes vuelven a trabajar.",
    "borrando": "Borrado en marcha. Te aviso por Telegram cuando termine.",
}


def customers() -> list[str]:
    """The rentals that can be cancelled by hand: ``bl-…`` with a site, never the reference."""
    root = rental._hermes_home() / "profiles"
    out = []
    for home in sorted(root.iterdir()) if root.is_dir() else []:
        site = bl_purge.profile_site(home.name) if home.name.startswith("bl-") else ""
        if site and not bl_purge.is_reference(site):
            out.append(home.name)
    return out


def _copy(profile: str):
    """The newest backup of the customer's website, or None."""
    found = archives(rental._hermes_home() / bl_purge.BACKUPS_DIRNAME / profile) if profile else []
    return found[-1] if found else None


def _hidden(key: str) -> str:
    return f'<input type="hidden" name="baja" value="{_e(key)}">'


def _delete_form(key: str, label: str) -> str:
    return (f'<form method="post" action="{PATH}/borrar">{_hidden(key)}'
            f'<label>Para confirmar, escribe <code>{_e(key)}</code><br>'
            '<input type="text" name="confirmo" autocomplete="off" required></label>'
            f'<button class="danger">{_e(label)}</button></form>')


def _what(case: dict) -> str:
    """What the button deletes, and what it leaves for the owner."""
    target = bl_purge.target(case["profile"], case["orders"])
    items = ["Su perfil en Hermes: agentes, memoria, claves y contraseñas" if case["profile"] else "Los datos del pedido",
             *(["Las copias de su web y sus datos de Google"] if case["profile"] else []),
             *(f"La web alojada {i['site_url']}, con sus archivos y su base de datos" for i in target["instances"]),
             *(f"Su cuenta de chat (n.º {a}) y todas las conversaciones" for a in target["chat_accounts"]),
             *(["Su recepcionista, las grabaciones y las transcripciones"] if target["voice_flows"] else [])]
    hand = off.by_hand(target)
    return ("<p>Se borra:</p><ul>" + "".join(f"<li>{_e(i)}</li>" for i in items) + "</ul>"
            + ("<p>Queda para ti:</p><ul>" + "".join(f"<li>{_e(h)}</li>" for h in hand) + "</ul>" if hand else "")
            + '<p class="muted">Las facturas siguen en Stripe. Las copias generales del servidor que aún lo '
              "contengan caducan solas, como mucho en 30 días.</p>")


def _case(key: str, case: dict, now: float, cancelled: dict) -> str:
    out = [f'<div class="card"><strong>{_e(case["name"])}</strong> <small class="muted">{_e(key)}</small>'
           f'<p>Canceló el {_e(off._date(case["started_at"]))}. {_e(off._agents(len(case["paused"])).capitalize())}.</p>']
    if case["status"] == "deleting":
        left = sum(t["status"] != "done" for t in case["tasks"])
        out.append(f'<p class="box">Borrando. Quedan {left} pasos fuera de Hermes; cada uno tarda unos minutos.</p></div>')
        return "".join(out)
    if case["status"] == "failed":
        out.append(f'<p class="box bad">Se quedó a medias: {_e(case.get("error"))}</p>'
                   f'{_delete_form(key, "Reintentar lo que falta")}</div>')
        return "".join(out)
    back = off.returned(case, cancelled)
    if back:
        out.append(f'<p class="box warn">Ha vuelto con el pedido {_e(", ".join(back))}. Deshaz la baja.</p>')
    elif now >= case["delete_at"]:
        out.append('<p class="box warn">Han pasado los 30 días. Ya puedes borrar sus datos.</p>')
    else:
        out.append(f'<p class="box muted">Sus datos se guardan hasta el {_e(off._date(case["delete_at"]))}.</p>')
    copy = _copy(case["profile"])
    if copy:
        size = copy.stat().st_size / (1024 * 1024)
        out.append(f'<p><a class="button" href="{PATH}/copia?baja={quote(key)}">Descargar la copia de su web</a> '
                   f'<small class="muted">del {_e(off._date(copy.stat().st_mtime))}, {size:.1f} MB. Es para dársela '
                   "al cliente: lleva sus claves, así que mándasela por un enlace privado.</small></p>")
    elif case["profile"]:
        out.append('<p class="muted">No hay copia de su web en Hermes.</p>')
    out.append(f'<form method="post" action="{PATH}/deshacer">{_hidden(key)}<button>Deshacer la baja</button></form>')
    if not back:
        early = "" if now >= case["delete_at"] else (
            "<p>Aún no han pasado los 30 días. Bórralo antes solo si el cliente te lo ha pedido por escrito.</p>")
        out.append(f"<details{' open' if now >= case['delete_at'] else ''}><summary>Borrar sus datos</summary>{early}"
                   f'{_what(case)}{_delete_form(key, "Borrar para siempre")}</details>')
    out.append("</div>")
    return "".join(out)


def _start_form(leaving: dict) -> str:
    options = "".join(f"<option>{_e(name)}</option>" for name in customers() if name not in leaving)
    if not options:
        return '<p class="muted">No hay más clientes.</p>'
    return ('<p class="muted">Las cancelaciones de Stripe entran solas. Usa esto para un cliente dado de alta a mano. '
            "No cancela su suscripción en Stripe.</p>"
            f'<form method="post" action="{PATH}/iniciar"><label>Cliente<br><select name="perfil">{options}</select></label>'
            '<label><input type="checkbox" name="seguro" value="si" required> Apagar sus agentes ahora</label>'
            "<button>Iniciar la baja</button></form>")


def _log(entries: list) -> str:
    if not entries:
        return '<p class="muted">Todavía ninguno.</p>'
    out = []
    for e in reversed(entries[-50:]):
        text = (f"Hola:\n\nTe confirmamos que el {off._date(e['deleted_at'])} hemos borrado los datos que tratábamos por tu "
                "cuenta como encargados del tratamiento. Conservamos las facturas, porque la ley nos obliga, y las copias "
                "de seguridad generales que aún puedan contenerlos caducan solas en un máximo de 30 días.\n\nSi tus agentes "
                "trabajaban en una web tuya, ya puedes quitar el usuario o la contraseña de aplicación que nos diste.\n\nBigLobster")
        hand = "".join(f"<li>{_e(h)}</li>" for h in e.get("by_hand") or [])
        out.append(f'<div class="card"><strong>{_e(e["key"])}</strong> borrado el {_e(off._date(e["deleted_at"]))} '
                   f'<small class="muted">({_e(", ".join(e["what"]))})</small>'
                   + (f"<p>Quedaba para ti:</p><ul>{hand}</ul>" if hand else "")
                   + f"<details><summary>Texto para confirmárselo al cliente</summary><pre>{_e(text)}</pre></details></div>")
    return "".join(out)


def render(now: float, message: str = "", problem: str = "") -> str:
    state = off.load()
    cases = sorted(state["cases"].items(), key=lambda item: item[1]["delete_at"])
    return ('<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f"<title>Bajas de clientes</title><style>{_STYLE}{_FORM_STYLE}</style></head><body><main>"
            f"{nav(PATH)}<h1>Bajas de clientes</h1>"
            + (f'<p class="box ok">{_e(message)}</p>' if message else "")
            + (f'<p class="box bad">{_e(problem)}</p>' if problem else "")
            + "<h2>En curso</h2>"
            + ("".join(_case(key, case, now, state["cancelled"]) for key, case in cases) or '<p class="box ok">Ninguna.</p>')
            + "<h2>Dar de baja a un cliente</h2>" + _start_form(state["cases"])
            + "<h2>Clientes borrados</h2>" + _log(state["log"])
            + "</main></body></html>")


def _page(problem: str = "", message: str = "", status: int = 200) -> HTMLResponse:
    return HTMLResponse(render(time.time(), message, problem), status_code=status, headers=_HEADERS)


async def _form(request: Request) -> Optional[dict[str, str]]:
    """The form, or None when the request did not come from this page."""
    if request.headers.getlist("sec-fetch-site") != ["same-origin"]:
        return None
    raw = await request.body()
    if len(raw) > _MAX_FORM_BYTES:
        return None
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace")).items()}


def _back(done: str) -> Response:
    return RedirectResponse(f"{PATH}?hecho={done}", status_code=303, headers=_HEADERS)


_FOREIGN = "La petición no venía de esta página, así que no he hecho nada."


@router.get(PATH)
async def bajas(hecho: str = "") -> HTMLResponse:
    return _page(message=_DONE.get(hecho, ""))


@router.get(f"{PATH}/copia")
async def copia(baja: str = "") -> Response:
    case = off.load()["cases"].get(baja)
    path = _copy(case["profile"]) if case else None
    if path is None:
        return _page("No hay copia de esa web.", status=404)
    return FileResponse(path, media_type="application/gzip", filename=path.name, headers=_HEADERS)


@router.post(f"{PATH}/iniciar")
async def iniciar(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _page(_FOREIGN, status=403)
    profile = form.get("perfil", "")
    if form.get("seguro") != "si" or profile not in customers():
        return _page("Elige un cliente y marca la casilla.", status=400)
    try:
        await off.start(profile, by="owner")
    except bl_purge.Refused as exc:
        return _page(str(exc), status=409)
    return _back("iniciada")


@router.post(f"{PATH}/deshacer")
async def deshacer(request: Request) -> Response:
    form = await _form(request)
    if form is None:
        return _page(_FOREIGN, status=403)
    try:
        await off.undo(form.get("baja", ""))
    except off.NotNow as exc:
        return _page(str(exc), status=409)
    return _back("deshecha")


async def _delete(key: str) -> None:
    alerts = await off.work(key)
    if alerts:
        await off._tell("\n\n".join(alerts))


@router.post(f"{PATH}/borrar")
async def borrar(request: Request, background: BackgroundTasks) -> Response:
    form = await _form(request)
    if form is None:
        return _page(_FOREIGN, status=403)
    key = form.get("baja", "")
    try:
        await off.confirm(key, form.get("confirmo", ""))
    except (off.NotNow, bl_purge.Refused) as exc:
        return _page(str(exc), status=409)
    answer = _back("borrando")
    # The deletion itself always runs in the dashboard, which also runs the sweep: one process, so the
    # two never delete the same customer at once. Asked from the Webapp (the gateway), the sweep starts
    # it within 10 minutes.
    if surface(request.app.state) != "webapp":
        background.add_task(_delete, key)
    answer.background = background
    return answer
