"""«Dar permiso con Google»: read-only Search Console access by signing in (fork-owned).

Asking a site's owner to add our service account by hand is awkward, and BigLobster's own
owner cannot do it on sites they only have access to. Signing in needs neither:

* **BigLobster's owner** opens a one-hour link printed by ``scripts/search_console_owner_link.py``;
  the weekly watch then reads every site that account can see. Opened again with another
  account, it adds that one: the sites of both are read.
* **A customer** presses the button on their done page (``search_console.card``); only the
  property of their own order's site is ever read, whatever else their account holds.

The button needs ``GSC_CUSTOMER_SIGNIN=on``, on ``/control/ajustes`` or in the service env. Leave it off until Google has verified the
OAuth client: before that a customer meets the «unverified app» screen.

What protects these two public addresses (``dashboard_auth/public_paths.py``):

* the start needs a link this server signed (``order_link.mint_google``), so nobody can
  offer their own account as the owner's;
* the state Google returns is signed too and names the PKCE verifier's hash; the verifier
  lives only in this browser's HttpOnly cookie, so a return from another browser is refused.

Nothing here logs a code or a token.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from html import escape
from typing import Optional
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from hermes_cli import bl_owner_settings
from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, order_link, pages
from hermes_cli.bl_connect.domain import _HEADERS, _html
from hermes_cli.bl_connect.flow import base_url, pkce_pair
from tools import search_console_access as access

router = APIRouter()
logger = logging.getLogger(__name__)

PATH = "/conectar/google"
RETURN_PATH = "/conectar/google/vuelta"
COOKIE = "bl_google"
LINK_SECONDS = 24 * 3600
OWNER_LINK_SECONDS = 3600
SIGN_IN_SECONDS = 15 * 60

_T = {
    "es": {
        "ok": ("Permiso guardado", "Ya podemos ver cómo aparece {host} en Google. Solo lectura: no podemos "
                                   "cambiar nada, y puedes retirarlo cuando quieras en tu cuenta de Google."),
        "owner": ("Permiso guardado", "El aviso de los lunes leerá estas webs con tus cuentas de Google: {hosts}."),
        "owner_none": ("Esta cuenta no ve ninguna web",
                       "No hemos guardado nada. Abre el enlace otra vez y entra con la cuenta que usas en Search Console."),
        "no_property": ("Tu web no está en esa cuenta",
                        "La cuenta de Google con la que has entrado no tiene {host} en Search Console. No hemos "
                        "guardado nada. Prueba con otra cuenta, o hazlo más adelante: tus agentes trabajan igual."),
        "denied": ("No se ha dado el permiso",
                   "No hemos guardado nada. Si fue sin querer, vuelve a intentarlo. Tus agentes trabajan igual."),
        "failed": ("No ha salido bien", "Google no ha completado el permiso. Vuelve a intentarlo en unos minutos."),
    },
    "en": {
        "ok": ("Permission saved", "We can now see how {host} appears in Google. Read-only: we can't change "
                                   "anything, and you can withdraw it whenever you like in your Google account."),
        "owner": ("Permission saved", "Monday's alert will read these sites with your Google accounts: {hosts}."),
        "owner_none": ("This account sees no websites",
                       "We saved nothing. Open the link again and sign in with the account you use in Search Console."),
        "no_property": ("Your website isn't in that account",
                        "The Google account you signed in with doesn't have {host} in Search Console. We saved "
                        "nothing. Try another account, or do it later: your agents work just the same."),
        "denied": ("Permission not given",
                   "We saved nothing. If that was a mistake, try again. Your agents work just the same."),
        "failed": ("That didn't work", "Google didn't complete the permission. Please try again in a few minutes."),
    },
}


def customers_enabled() -> bool:
    return access.configured() and bl_owner_settings.service_value("GSC_CUSTOMER_SIGNIN").lower() == "on"


def link_for(order_id: str, lang: str = "es") -> Optional[str]:
    """The button's address for one order; None while customers cannot sign in."""
    if not customers_enabled():
        return None
    return _link({"order_id": order_id, "lang": lang}, LINK_SECONDS)


def owner_link() -> str:
    """The one-hour link for BigLobster's owner."""
    link = _link({"owner": True, "lang": "es"}, OWNER_LINK_SECONDS) if access.configured() else None
    if link is None:
        raise RuntimeError(f"Set GSC_OAUTH_CLIENT_ID, GSC_OAUTH_CLIENT_SECRET and {order_link.SECRET_ENV_VAR} first.")
    return link


def _link(who: dict, seconds: int) -> Optional[str]:
    try:
        token = order_link.mint_google({**who, "exp": int(time.time()) + seconds})
    except RuntimeError:
        return None
    return f"{base_url()}{PATH}?{urlencode({'o': token})}"


def _allowed(who: Optional[dict]) -> bool:
    return bool(who) and (access.configured() if who.get("owner") is True else customers_enabled())


def _hash(verifier: str) -> str:
    return hashlib.sha256(b"state." + verifier.encode("utf-8")).hexdigest()


def _expired(token: Optional[str]) -> Response:
    return _html(pages.fixed_error("expired", order_link.peek_lang(token)), 403)


@router.get(PATH)
async def start(o: Optional[str] = None):
    who = order_link.verify_google(o)
    if who is None or not _allowed(who):
        return _expired(o)
    verifier, challenge = pkce_pair()
    state = order_link.mint_google_state({**who, "bind": _hash(verifier), "exp": int(time.time()) + SIGN_IN_SECONDS})
    answer = RedirectResponse(access.authorize_url(f"{base_url()}{RETURN_PATH}", state, challenge), status_code=303,
                              headers=_HEADERS)
    answer.set_cookie(COOKIE, verifier, max_age=SIGN_IN_SECONDS, path=PATH, httponly=True, samesite="lax",
                      secure=base_url().startswith("https://"))
    return answer


@router.get(RETURN_PATH)
async def google_return(request: Request, state: Optional[str] = None, code: Optional[str] = None):
    who = order_link.verify_google_state(state)
    verifier = request.cookies.get(COOKIE) or ""
    if who is None or not _allowed(who) or who.get("bind") != _hash(verifier):
        return _expired(state)
    if code:
        try:
            kind, facts = await (_owner if who.get("owner") is True else _customer)(who, code, verifier)
        except access.AccessError as error:
            logger.info("search console sign-in: %s", error)
            kind, facts = ("denied" if str(error) == "not_granted" else "failed"), {}
        except (requests.RequestException, RuntimeError, OSError, ValueError, KeyError) as error:
            logger.warning("search console sign-in failed: %s", type(error).__name__)
            kind, facts = "failed", {}
    else:  # the person pressed Cancel
        kind, facts = "denied", {}
    answer = _page(request, who, kind, facts)
    answer.delete_cookie(COOKIE, path=PATH)
    return answer


async def _sign_in(code: str, verifier: str) -> tuple[str, dict[str, str]]:
    """``(refresh token, {host: property})`` of the account that just signed in."""
    def run():
        refresh, google = access.redeem(code, verifier, f"{base_url()}{RETURN_PATH}")
        return refresh, access.properties(google)
    return await asyncio.to_thread(run)


async def _owner(_who: dict, code: str, verifier: str) -> tuple[str, dict]:
    refresh, found = await _sign_in(code, verifier)
    if not found:
        return "owner_none", {}
    hosts = await asyncio.to_thread(access.save_owner, rental._hermes_home(), refresh, set(found))
    return "owner", {"hosts": ", ".join(sorted(hosts))}


async def _customer(who: dict, code: str, verifier: str) -> tuple[str, dict]:
    host = await order_host(str(who["order_id"]))
    if not host:
        return "failed", {}
    refresh, found = await _sign_in(code, verifier)
    if host not in found:
        return "no_property", {"host": host}
    await asyncio.to_thread(access.save, rental._hermes_home(), host, refresh)
    return "ok", {"host": host}


async def order_host(order_id: str) -> str:
    """The host of a provisioned order's site, or ""."""
    async with rental._state_lock:
        site = chat._order_profile(order_id)
    return access.host_of(chat._site_url(site)) if site else ""


def _page(request: Request, who: dict, kind: str, facts: dict) -> Response:
    from hermes_cli.bl_connect.routes import back_to_connect  # health: allow PLC0415 -- routes imports this module

    lang = "en" if who.get("lang") == "en" else "es"
    title, text = _T[lang][kind]
    back = None if who.get("owner") is True else back_to_connect(request, str(who["order_id"]))
    body = f'<div class="card"><p>{escape(text.format(**facts))}</p></div>'
    return _html(pages._page(title, body, lang=lang, back=back, check=kind in ("ok", "owner")))
