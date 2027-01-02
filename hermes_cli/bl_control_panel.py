"""The button on a customer's page (``/control/perfil``) that opens their website's panel (fork-owned).

Brais asked for it (2027-01-02): the customer chooses the panel password and we do not know it, but their
agents sign in with it. Hermes signs in the same way, asks the site for a code that works once and for a
minute (``POST /api/auth/support-code``, bl-site-package 1.59.0) and opens ``/panel#soporte=<code>``. The
password is never shown, and the part after ``#`` is never sent to a server.

Every entry is written down before the code is asked for, in ``bl_panel_entries/<profile>.json``, outside
the profile, where the customer's own agents cannot touch it. An entry that cannot be written is not made.
``bl_purge.py`` deletes the file with the customer.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from hermes_cli import bl_control as c
from hermes_cli.bl_connect import chat, domain
from hermes_cli.bl_house_rules_page import _FOREIGN, _form
from hermes_cli.bl_offboarding_page import _FORM_STYLE
from hermes_cli.bl_status import _HEADERS, _e, _time
from hermes_constants import get_hermes_home
from utils import atomic_json_write

_log = logging.getLogger(__name__)
router = APIRouter()

PATH = "/control/entrar"
DIRNAME = "bl_panel_entries"
SHOWN = 10
_lock = threading.Lock()


def log_path(home: Path, profile: str) -> Path:
    return home / DIRNAME / f"{profile}.json"


def entries(home: Path, profile: str) -> list[dict[str, Any]]:
    """Newest first. RuntimeError when the file is there but unreadable, so it is never overwritten."""
    path = log_path(home, profile)
    try:
        found = json.loads(path.read_text(encoding="utf-8-sig"))["entries"]
        return [e for e in found if isinstance(e, dict)]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"{path} exists but could not be read") from exc


def _write_down(home: Path, profile: str, entry: dict[str, Any], *, first: bool) -> None:
    """Add ``entry``, or with ``first`` False put it in the place of the one with the same time."""
    with _lock:
        kept = entries(home, profile)
        if not first:
            kept = [e for e in kept if e.get("at") != entry["at"]]
        path = log_path(home, profile)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        atomic_json_write(path, {"entries": [entry, *kept]}, mode=0o600)


def offered(customer: c.Customer) -> bool:
    """Only our own sites have this panel, and only over https."""
    env = customer.env
    platform = str(env.get("SITE_PLATFORM") or "bl-site").strip().lower()
    return (platform == "bl-site" and bool(env.get("BL_SITE_PANEL_PASSWORD"))
            and urlsplit(str(env.get("BL_SITE_URL") or "")).scheme == "https")


def section(home: Path, customer: c.Customer) -> str:
    if not offered(customer):
        return ""
    try:
        past = entries(home, customer.profile)[:SHOWN]
    except RuntimeError:
        return '<h2>Su panel</h2><p class="box bad">No he podido leer el registro de entradas, así que ahora no se puede entrar.</p>'
    rows = [f"<tr><td>{_e(_time(e['at']))}</td><td>{_e(e.get('result') or 'Sin terminar')}</td></tr>"
            for e in past if isinstance(e.get("at"), (int, float))]
    return ("<h2>Su panel</h2>"
            f'<form method="post" action="{PATH}" target="_blank"><input type="hidden" name="perfil" value="{_e(customer.profile)}">'
            "<button>Entrar en su panel</button></form>"
            '<p class="muted">Se abre en otra pestaña, sin enseñarte su contraseña. Dura 2 horas y cada entrada queda apuntada aquí.</p>'
            + (c._table(("Cuándo", "Cómo fue"), rows) if rows else '<p class="muted">Todavía no has entrado.</p>'))


def support_code(profile: str, site_url: str) -> tuple[str, str, str]:
    """``(panel's site, code, problem)``; the problem is for the owner and never carries a password."""
    rec = {"profile": profile, "site_url": site_url}
    url = chat._site_url(rec)
    token, problem = chat._panel_token(rec, url, "")
    if token is None:
        _log.warning("Panel entry to %s: %s", profile, problem)
        return url, "", "Su web no ha aceptado la contraseña que usan los agentes, o no contesta."
    status, answer = domain._json_call("POST", f"{url}/api/auth/support-code", {}, {"Authorization": f"Bearer {token}"})
    code = answer.get("code") if isinstance(answer, dict) else None
    if status == 200 and isinstance(code, str) and code.replace("-", "").replace("_", "").isalnum():
        return url, code, ""
    if status == 404:
        return url, "", "Su web es anterior a la versión 1.59.0, que trae esta entrada. Hay que actualizarla primero."
    return url, "", f"Su web no ha dado la entrada (respuesta {status})."


def enter(home: Path, profile: str) -> tuple[str, str]:
    """``(address to open, problem)``, blocking. Written down before anything is asked of the site."""
    customer = next((x for x in c.customers(home) if x.profile == profile), None)
    if customer is None or not offered(customer):
        return "", "Ese cliente no tiene un panel al que entrar desde aquí."
    entry: dict[str, Any] = {"at": time.time(), "result": ""}
    try:
        _write_down(home, profile, entry, first=True)
    except (OSError, RuntimeError):
        _log.exception("Panel entry to %s could not be written down", profile)
        return "", "No he podido apuntar la entrada en el registro, así que no he entrado."
    url, code, problem = support_code(profile, str(customer.env["BL_SITE_URL"]))
    try:
        _write_down(home, profile, {**entry, "result": problem or "Entrada abierta"}, first=False)
    except (OSError, RuntimeError):  # the entry itself is already there, as «Sin terminar»
        _log.exception("The result of a panel entry to %s could not be written down", profile)
    return ("", problem) if problem else (f"{url}/panel#soporte={code}", "")


def _page(title: str, content: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(c.document("", title, time.time(), content, style=_FORM_STYLE), status_code=status, headers=_HEADERS)


@router.post(PATH)
async def entrar(request: Request) -> HTMLResponse:
    form = await _form(request)
    if form is None:
        return _page("No he entrado", f'<p class="box bad">{_FOREIGN}</p>', 403)
    address, problem = await run_in_threadpool(enter, get_hermes_home(), form.get("perfil", ""))
    if problem:
        return _page("No he entrado", f'<p class="box bad">{_e(problem)}</p>', 502)
    # Not a redirect: the page's own ``form-action 'self'`` would stop one that leaves Hermes.
    return _page("Abriendo su panel", f'<meta http-equiv="refresh" content="0;url={_e(address)}">'
                 f'<p>Si no se abre solo: <a class="button" href="{_e(address)}" rel="noreferrer">Abrir su panel</a></p>')
