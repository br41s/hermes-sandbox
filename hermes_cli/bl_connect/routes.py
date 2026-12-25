"""The connect page's routes: ``/conectar`` and the two return addresses (fork-owned).

Public on purpose (``dashboard_auth/public_paths.py``): the customer has no dashboard login.
What protects it instead:

* **Nothing happens without a signed order link** (``order_link``). The link is swapped for
  an HttpOnly session cookie on the first visit and the token leaves the address bar.
* **Every form carries the session's CSRF token**; the cookie is ``SameSite=Lax`` so it still
  arrives on the top-level redirects back from WordPress and OpenRouter.
* **The WordPress return must carry this session's state** and name the site the customer
  typed; the OpenRouter return is bound by PKCE. A bl-site panel password is tried against
  the site the customer typed only, within the link's attempt cap.
* **A site that already has a profile gets the new agents added**, never a second profile;
  only the WordPress user its agents sign in as can add them.
* **Responses are uncacheable, unframeable and send no Referer**, and the CSP allows no
  script at all: the pages have none.
* **A paid order provisions once**: the rental webhook's own order file and lock decide it.

The Application Password arrives as query parameters on ``/conectar/wp`` (that is how
WordPress's authorize screen answers). This server logs no request lines (uvicorn at
``warning``), and the handler redirects at once so it does not stay in the address bar.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.background import BackgroundTask

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import (chat, domain, flow, google_access, hold, notices, order_link, pages, pending, rules, sessions,
                                   site_launch, voice, voice_page, whatsapp, whatsapp_page)
from tools.site_adapters.base import PUBLISH_MODES

router = APIRouter()

MAX_SITE_ATTEMPTS = 20
_MAX_FORM_BYTES = 8192
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": ("default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                                "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
}


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers=_SECURITY_HEADERS)


def back_to_connect(request: Request, order_id: str, guide: Optional[str] = None) -> Optional[str]:
    """Where «← Volver» leads from a page opened off the done page (the domain, the rules): back
    to this browser's connect page when its session is that order's and done; None otherwise
    (opened from an e-mail, or another order), since that page would only say the link expired."""
    session = sessions.load(request.cookies.get(sessions.COOKIE))
    if not session or str((session.get("order") or {}).get("order_id")) != str(order_id) or session.get("step") != "done":
        return None
    return f"/conectar?g={guide}" if guide and guide in pages.guide_keys(session) else "/conectar"


def _home(guide: Optional[str] = None, background: Optional[BackgroundTask] = None) -> RedirectResponse:
    """Back to the page; with ``guide``, to that service's screen (``guides.py``)."""
    target = f"/conectar?g={guide}" if guide and _GUIDE_KEY.fullmatch(guide) else "/conectar"
    return RedirectResponse(target, status_code=303, headers=_SECURITY_HEADERS, background=background)


logger = logging.getLogger(__name__)

# A launching page older than this lost its setup (a restart mid-way): back to the last step.
LAUNCH_GIVE_UP = 30 * 60


# A service's screen key as it may appear in a URL (``guides.ORDER``); anything else is ignored.
_GUIDE_KEY = re.compile(r"[a-z][a-z-]{1,30}")


def _expired(lang: str = "es", token: Optional[str] = None) -> HTMLResponse:
    """The expired page; for a link we signed whose date passed, with a button for a new one."""
    if token and order_link.renew(token, 0) is not None:
        return _html(pages.expired_renewable(token, lang), 403)
    return _html(pages.fixed_error("expired", lang), 403)


RENEW_DAYS = 14
RENEW_EVERY = 3600  # one new link an hour per order
_NEW_LINK_MAIL = {
    "es": ("Tu enlace nuevo para poner en marcha tu pedido",
           "Hola:\n\nAquí tienes un enlace nuevo para tu pedido. Sirve 14 días:\n\n{link}\n\nBigLobster\n"),
    "en": ("Your new link to set up your order",
           "Hi,\n\nHere is a new link for your order. It works for 14 days:\n\n{link}\n\nBigLobster\n"),
}


def _mail_new_link(email: str, lang: str, link: str) -> dict:
    from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only when a mail is due

    subject, body = _NEW_LINK_MAIL[lang]
    return maintenance_mail.send(email, subject, body.format(link=link))


@router.post("/conectar/nuevo-enlace")
async def renew_link(request: Request):
    """A new order link, e-mailed only to the order's own address, never shown on the page."""
    token = (await _form(request)).get("o", "")
    lang = order_link.peek_lang(token)
    renewed = order_link.renew(token, int(time.time()) + RENEW_DAYS * 86400)
    if renewed is None:
        return _expired(lang)
    payload = order_link.verify(renewed) or {}
    order_id = str(payload.get("order_id") or "")
    email = str(payload.get("email") or "") or notices.order_email(order_id)
    if not email:
        return _html(pages.fixed_error("expired", lang), 403)  # nowhere to send it: reply to the order e-mail
    if await notices.renewal_due(order_id, RENEW_EVERY):
        link = f"{flow.base_url()}/conectar?{urlencode({'o': renewed})}"
        sent = await asyncio.to_thread(_mail_new_link, email, lang, link)
        if not sent.get("sent"):
            rental._notify_ceo(f"⚠️ Connect: a new link for order {order_id} could not be e-mailed "
                               f"({sent.get('error')}). Mint one with scripts/bl_connect_link.py.")
    return _html(pages.error(pages.text(lang, "renewed_title"), pages.text(lang, "renewed_text"), lang))


async def _save(session_id: str, session: dict) -> None:
    async with sessions.lock:
        await asyncio.to_thread(sessions.save, session_id, session)
    hold.signups.touch()  # a customer is mid sign-up: the dashboard waits to restart (hold.py)


def _same(given: str, expected: str) -> bool:
    """Constant-time compare that does not raise on non-ASCII input (``compare_digest`` on str does)."""
    return secrets.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def _session(request: Request) -> tuple[Optional[str], Optional[dict]]:
    session_id = request.cookies.get(sessions.COOKIE)
    return session_id, sessions.load(session_id)


# ── GET /conectar ───────────────────────────────────────────────────────────

@router.get("/conectar")
async def connect_page(request: Request, o: Optional[str] = None, g: Optional[str] = None):
    if o is not None:
        signed = order_link.verify(o)
        if signed is None:
            return _expired(order_link.peek_lang(o), o)
        order, wants_chat = chat.split(signed)  # the chat is set up apart from the agents (chat.py)
        order, wants_voice = voice.split(order)  # and so is the phone receptionist (voice.py)
        launch = site_launch.is_site_launch(order)
        await notices.record(signed, o, opened=True)  # followed even when the shop's notice never came
        session_id, session = sessions.start(order)
        if wants_chat:
            session["chat"] = True
        if wants_voice:
            session["voice"] = True
        if launch:  # the free website: no site to type; the panel password first, then the questionnaire
            session.update(site_launch=True, step="password")
        await _refund_manual(order)
        if not await _resume(session) and await _set_aside(session, "bl-site" if launch else None):
            session["step"] = "unsupported"  # nothing here this page can set up: refunded, before any step
        await _save(session_id, session)
        response = _home(g)  # an e-mail may link straight to one service's screen
        response.set_cookie(sessions.COOKIE, session_id, max_age=sessions.MAX_AGE_SECONDS, path="/conectar",
                            httponly=True, samesite="lax", secure=flow.base_url().startswith("https://"))
        return response
    session_id, session = _session(request)
    if session_id is None or session is None:
        return _expired()
    notice = session.pop("notice", None)
    if session.get("step") == "launching" and (
            await _resume(session) or time.time() - int(session.get("launching_since") or 0) > LAUNCH_GIVE_UP):
        if session.get("step") == "launching":  # the process restarted under it: the claim stops a twin
            session.pop("launch_form", None)
            session.update(step="choices", notice="failed")
        session.pop("launching_since", None)
        notice = session.pop("notice", None)
        await _save(session_id, session)
    elif session.get("step") == "pending" and await _resume(session) and session.get("step") != "pending":
        await _save(session_id, session)  # pending.py finished it (or gave it up) since the last visit
    elif notice:  # left by a redirect: shown once, then forgotten
        await _save(session_id, session)
    done = session.get("done") or {}
    if session.get("step") == "done" and done.get("site_launch"):  # the website's own domain, next (domain.py)
        done = {**done, "domain_link": domain.link_for(session["order"]["order_id"], pages.lang_of(session["order"]))}
        session = {**session, "done": done}
    if session.get("step") == "done":  # «Dar permiso con Google» (google_access.py); None while it is off
        done = {**done, "google_link": google_access.link_for(str(session["order"]["order_id"]),
                                                              str(pages.lang_of(session["order"])))}
        session = {**session, "done": done}
    if session.get("chat") and session.get("step") in ("done", "pending"):  # read fresh: the runner moves it
        async with rental._state_lock:
            info = chat.facts(str(session["order"]["order_id"]))
        platform = "bl-site" if session.get("site_launch") else str((session.get("site") or {}).get("platform") or "")
        lang = str(pages.lang_of(session["order"]))
        chat_html = chat.page_html(info, lang, platform, pending=session.get("step") == "pending")
        chat_action = bool(info and info.get("status") != "live" and info.get("snippet") and platform != "bl-site")
        if session.get("step") == "done":  # the assistant's rules, next (rules.py)
            chat_html += rules.done_html(rules.link_for(str(session["order"]["order_id"]), lang), lang)
        session = {**session, "done": {**done, "chat_html": chat_html, "chat_action": chat_action}}
    if session.get("voice") and session.get("step") in ("done", "pending"):  # the receptionist, read fresh too
        order_id, order_waits = str(session["order"]["order_id"]), session.get("step") == "pending"
        if not order_waits:
            await voice.catch_up(order_id)  # a runner task done since the last sweep: settled now, not in 10 min
        async with rental._state_lock:
            voice_info = voice.facts(order_id)
        voice_html = voice_page.page_html(voice_info, str(pages.lang_of(session["order"])), str(session["csrf"]),
                                          pending=order_waits)
        voice_action = not order_waits and str((voice_info or {}).get("status") or "") in voice_page.NEEDS_CUSTOMER
        session = {**session, "done": {**(session.get("done") or {}), "voice_html": voice_html,
                                       "voice_action": voice_action,
                                       "refresh": voice_page.waiting(voice_info, order_waits)}}
    session = await _with_whatsapp(session)
    if session.get("step") == "pending":  # pending.py retries every 30 minutes: the page follows by itself
        session = {**session, "done": {**(session.get("done") or {}), "refresh": True}}
    if g and session.get("step") == "done":  # one service's screen; pages checks it is one of this order's
        session = {**session, "guide": g}
    return _html(pages.render(session, notice))


async def _with_whatsapp(session: dict) -> dict:
    """The customer's WhatsApp number, under the chat (or the receptionist, without a chat)."""
    if session.get("step") != "done" or not (session.get("chat") or session.get("voice")):
        return session
    order_id, lang, done = str(session["order"]["order_id"]), str(pages.lang_of(session["order"])), session.get("done") or {}
    for alert in await whatsapp.sweep(only=order_id):  # a task done since the last sweep: settled now
        await asyncio.to_thread(rental._notify_ceo, alert)
    async with rental._state_lock:
        info = whatsapp.facts(order_id)
    where = "chat" if session.get("chat") else "voice"
    done = {**done, f"{where}_html": done.get(f"{where}_html", "") + whatsapp_page.page_html(
        info, lang, str(session["csrf"]), where), "refresh": bool(done.get("refresh")) or whatsapp_page.waiting(info)}
    if where == "chat" and session.get("voice"):
        done["voice_html"] = done.get("voice_html", "") + whatsapp_page.pointer(info, lang)
    return {**session, "done": done}


# ── POST /conectar ──────────────────────────────────────────────────────────

async def _form(request: Request) -> dict[str, str]:
    raw = await request.body()
    if len(raw) > _MAX_FORM_BYTES:
        return {}
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace")).items()}


def _count_attempt(session: dict) -> bool:
    """One more try with this link (a site typed, a panel password sent); False past the cap."""
    session["attempts"] = session.get("attempts", 0) + 1
    return session["attempts"] <= MAX_SITE_ATTEMPTS


async def _action_site(session: dict, form: dict) -> Optional[str]:
    if session.get("step") != "site":
        return None
    if not _count_attempt(session):
        return "too_many"
    typed = (form.get("url") or "").strip()[:300]
    found = await asyncio.to_thread(flow.detect_site, typed)
    session["site"] = {"typed": typed, "url": found["site_url"], "platform": found["platform"]}
    if found["problem"] or found["platform"] not in flow.CONNECTABLE:
        return found["problem"]
    if await _resume(session) or await _existing_profile(session):
        return None
    if await _set_aside(session, found["platform"]):  # nothing this site can run: refunded, before any step
        session["step"] = "unsupported"
        return None
    if found["platform"] == "bl-site":
        session["site"]["panel"] = True
        return None
    state = secrets.token_urlsafe(24)
    session["site"].update(authorize=found["authorize"], state=state,
                           authorize_link=flow.wordpress_authorize_link(found["authorize"], state))
    return None


async def _action_panel(session: dict, form: dict) -> Optional[str]:
    site = session.get("site") or {}
    if session.get("step") != "site" or not site.get("panel"):
        return None
    if not _count_attempt(session):
        return "too_many"
    password = (form.get("panel_password") or "")[:201]  # one past the cap: refused, never truncated
    problem = await asyncio.to_thread(flow.check_bl_site, site["url"], password)
    if problem == "panel_check_failed":  # the customer tries again; the CEO hears why it may not pass
        rental._notify_ceo(f"⚠️ Connect: order {session['order']['order_id']} ({session['order']['client_name']}) "
                           f"could not check the panel password of bl-site {site['url']} (no 200 or 401 from "
                           "/api/auth/login: Turnstile or an error). The page asks the customer to try again.")
    if problem:
        return problem
    session.update(panel_password=password, publish_modes=list(PUBLISH_MODES))
    _after_site_proof(session)
    return None


def _after_site_proof(session: dict) -> None:
    """The step after the customer proved the site is theirs: OpenRouter, or for a site whose
    profile is getting more agents (``add_to``), straight past it: that profile has its key."""
    add_to = session["site"].get("add_to")
    needs_key = bool(add_to) and (session.get("chat") or session.get("voice")) and not flow.profile_has_key(
        add_to, "OPENROUTER_API_KEY")
    if add_to and not needs_key:
        session["step"] = "choices"
        return
    verifier, challenge = flow.pkce_pair()
    session.update(step="openrouter", pkce_verifier=verifier, openrouter_link=flow.openrouter_link(challenge))


PASSWORD_MIN, PASSWORD_MAX = 10, 200  # the site itself refuses under 8 (bl-site-package /api/setup)


async def _action_password(session: dict, form: dict) -> Optional[str]:
    """The first step of a Site Launch: the customer chooses the panel password. The website is
    set up with it and Hermes keeps it for the agents, so no e-mail ever carries it."""
    if session.get("step") != "password":
        return None
    password = str(form.get("password") or "")[:PASSWORD_MAX + 1]  # one past the cap: refused, never truncated
    if len(password) > PASSWORD_MAX:
        return "password_long"
    if len(password) < PASSWORD_MIN or not password.strip():
        return "password_short"
    if not secrets.compare_digest(password.encode("utf-8"), str(form.get("password2") or "").encode("utf-8")):
        return "password_mismatch"
    session.update(launch_password=password, step="questionnaire")
    return None


async def _action_questionnaire(session: dict, form: dict) -> Optional[str]:
    """The whole questionnaire in one post (the page before one question per screen, a tab left
    open over a deploy): kept, and on a problem the page shows that problem's screen."""
    if session.get("step") != "questionnaire":
        return None
    answers, problem = await asyncio.to_thread(site_launch.check_questionnaire, form)
    session["questionnaire"] = answers
    if problem:
        session["q_screen"] = site_launch.screen_for(problem, answers)
        return problem
    _accept_questionnaire(session, answers)
    return None


async def _action_q_step(session: dict, form: dict) -> Optional[str]:
    """One screen of the questionnaire: keep its answers, then forward (checked) or back (not)."""
    if session.get("step") != "questionnaire":
        return None
    screens = site_launch.SCREENS
    raw = str(form.get("screen") or "")
    if not raw.isdigit() or int(raw) >= len(screens):
        return None
    screen = int(raw)
    values, problem = await asyncio.to_thread(site_launch.check_screen, screen, form)
    answers = {k: v for k, v in (session.get("questionnaire") or {}).items() if k not in screens[screen]}
    session["questionnaire"] = {**answers, **values}
    if form.get("dir") == "back":
        session["q_screen"] = max(0, screen - 1)
        return None
    session["q_screen"] = screen
    if problem:
        return problem
    if screen + 1 < len(screens):
        session["q_screen"] = screen + 1
        return None
    final, problem = await asyncio.to_thread(site_launch.check_questionnaire, session["questionnaire"])
    session["questionnaire"] = final
    if problem:
        session["q_screen"] = site_launch.screen_for(problem, final)
        return problem
    _accept_questionnaire(session, final)
    return None


def _accept_questionnaire(session: dict, answers: dict) -> None:
    session.pop("q_screen", None)
    # Every later e-mail of this order (chat, receptionist, a pending site, the reports) goes to the
    # address the customer typed here, not the buyer's from the link: one inbox, the one they chose.
    session["order"] = {**session["order"], "contact_email": answers["notify_email"]}
    verifier, challenge = flow.pkce_pair()
    session.update(step="openrouter", publish_modes=list(PUBLISH_MODES), pkce_verifier=verifier,
                   openrouter_link=flow.openrouter_link(challenge))


async def _action_restart(session: dict, _form: dict) -> Optional[str]:
    if session.get("step") not in ("site", "openrouter"):
        return None
    for key in ("site", "wp", "panel_password", "pkce_verifier", "openrouter_link", "publish_modes"):
        session.pop(key, None)
    session["step"] = "questionnaire" if session.get("site_launch") else "site"
    return None


async def _action_finish(session: dict, form: dict) -> Optional[str]:
    """«Poner en marcha»: the page answers at once with the launching page, and the setup runs
    after the response (``_launch``). A Site Launch takes minutes (a pool instance, its setup, a
    profile and its agents); held inside the request, a proxy cut it with a 502 (2026-12-20)."""
    if session.get("step") != "choices":
        return None
    session["launch_form"] = {key: str(form.get(key) or "")[:10] for key in ("publish_mode", "runs_per_week")}
    session["topics"] = str(form.get("topics") or "")[:600]
    session.update(step="launching", launching_since=int(time.time()), launch_queued=True)
    return None


async def _launch(session_id: str) -> None:
    """Run the setup ``_action_finish`` queued, on the stored session, and store where it ended."""
    session = sessions.load(session_id)
    if session is None or session.get("step") != "launching":
        return
    form = session.pop("launch_form", None) or {}
    session.pop("launching_since", None)
    session["step"] = "choices"
    try:
        # Creating the profile installs plugins and publishes a new dependency generation: the
        # dashboard must not restart under the setup that caused it (hold.py).
        async with hold.signups.during():
            notice = await _finish_now(session, form)
    except Exception:  # never leave the customer on a page that refreshes forever
        logger.exception("connect: the setup of order %s failed", session["order"].get("order_id"))
        notice = "failed"  # the claim keeps a second press from provisioning twice
    if notice:
        session["notice"] = notice
    await _save(session_id, session)


async def _finish_now(session: dict, form: dict) -> Optional[str]:
    if session.get("step") != "choices":
        return None
    mode = form.get("publish_mode") if form.get("publish_mode") in PUBLISH_MODES else "draft"
    if mode not in (session.get("publish_modes") or PUBLISH_MODES):
        mode = "draft"
    try:
        runs = min(7, max(1, int(form.get("runs_per_week") or 2)))
    except ValueError:
        runs = 2
    runs = max(runs, min(7, pages.writers(session["order"])))  # the site's total covers every writer
    # A profile that already had agents keeps its own key; only one with none was asked for one.
    chat_key = session.get("openrouter_key") if (session.get("site") or {}).get("add_to") else None
    notice = await _provision(session, mode, runs)
    if notice is None and session.get("chat") and session.get("step") in ("done", "pending"):
        await chat.request(session["order"], chat_key)
    if notice is None and session.get("voice") and session.get("step") in ("done", "pending"):
        await voice.request(session["order"], chat_key)
    return notice


async def _action_voice_number(session: dict, form: dict) -> Optional[str]:
    if not session.get("voice") or session.get("step") not in ("done",):
        return None
    error = await voice.set_number(str(session["order"]["order_id"]), form.get("number_kind", ""),
                                   form.get("number", "")[:40])
    return f"voice_{error}" if error else None


async def _action_voice_test(session: dict, _form: dict) -> Optional[str]:
    if not session.get("voice") or session.get("step") not in ("done",):
        return None
    error = await voice.request_test(str(session["order"]["order_id"]))
    return "voice_not_ready" if error == "not_ready" else None


async def _action_whatsapp(session: dict, form: dict) -> Optional[str]:
    if session.get("step") != "done" or not (session.get("chat") or session.get("voice")):
        return None
    error = await whatsapp.connect(str(session["order"]["order_id"]), form.get("phone_number_id", "")[:40],
                                   form.get("waba_id", "")[:40], form.get("whatsapp_token", "")[:700])
    return f"whatsapp_{error}" if error else None


_ACTIONS = {"site": _action_site, "panel": _action_panel, "password": _action_password,
            "questionnaire": _action_questionnaire,
            "q_step": _action_q_step, "restart": _action_restart,
            "finish": _action_finish, "voice_number": _action_voice_number, "voice_test": _action_voice_test,
            "whatsapp": _action_whatsapp}


@router.post("/conectar")
async def connect_submit(request: Request):
    session_id, session = _session(request)
    if session is None:
        return _expired()
    form = await _form(request)
    action = _ACTIONS.get(form.get("action", ""))
    if action is None or not _same(form.get("csrf", ""), session["csrf"]):
        return _html(pages.fixed_error("form", pages.lang_of(session.get("order"))), 400)
    notice = await action(session, form)
    if notice:
        session["notice"] = notice
    queued = session.pop("launch_queued", False)  # this press started it, not a repeat of it
    await _save(session_id, session)
    # «Poner en marcha» runs after the response is sent, so no proxy waits for it (_launch).
    background = BackgroundTask(_launch, session_id) if queued else None
    return _home(form.get("g") or None, background)  # a form on a service's screen comes back to it


# ── the look previews ───────────────────────────────────────────────────────

# Under hermes_cli/assets/, which package-data already ships (assets/**/*), so a sealed install
# keeps them too.
_STYLE_DIR = Path(__file__).resolve().parent.parent / "assets" / "bl_connect" / "estilos"


@router.get("/conectar/estilo/{name}.webp")
async def style_preview(name: str):
    """One look's preview for the questionnaire (``_STYLE_DIR``/<style>.webp): served from here, so
    the page's CSP (``img-src 'self'``) needs nothing. Only the five fixed names."""
    if name not in site_launch.SITE_STYLES:
        return Response(status_code=404)
    return Response((_STYLE_DIR / f"{name}.webp").read_bytes(), media_type="image/webp",
                    headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})


# ── the two return addresses ────────────────────────────────────────────────

@router.get("/conectar/wp")
async def wordpress_return(request: Request):
    session_id, session = _session(request)
    site = (session or {}).get("site") or {}
    params = request.query_params
    if session is None or not site.get("state") or not _same(params.get("s", ""), site["state"]):
        return _expired()
    if params.get("success") == "false" or not params.get("password"):
        session["notice"] = "rejected"
    elif not flow.same_site(params.get("site_url", ""), site["url"]):
        session["notice"] = "wrong_site"
        session.pop("site", None)
    else:
        session["notice"] = await _accept_wordpress(session, params.get("user_login", ""), params["password"])
    await _save(session_id, session)
    return _home()


async def _accept_wordpress(session: dict, user: str, password: str) -> Optional[str]:
    problems, modes = await asyncio.to_thread(flow.check_wordpress, session["site"]["url"], user[:120], password[:200])
    if problems:
        return problems[0]
    session.update(wp={"user": user[:120], "password": password[:200]}, publish_modes=modes)
    session["site"].pop("state", None)  # one approval per state
    _after_site_proof(session)
    return None


@router.get("/conectar/openrouter")
async def openrouter_return(request: Request, code: Optional[str] = None):
    session_id, session = _session(request)
    if session is None or session.get("step") != "openrouter" or not session.get("pkce_verifier"):
        return _expired()
    key = await asyncio.to_thread(flow.redeem_openrouter_code, code, session["pkce_verifier"]) if code else None
    problem, detail = await asyncio.to_thread(flow.check_openrouter_key, key) if key else (None, "")
    if key and problem == "invalid_api_key":  # a key that cannot call the model: connect again
        logger.info("connect: a new OpenRouter key was refused: %s", _redacted(detail))
        session["notice"] = _back_to_openrouter(session)
    elif key:
        # A spending limit or no credit keeps the key: the customer raises it in OpenRouter and
        # carries on; «Poner en marcha» checks again. Another connection would mint another key
        # under the same limit.
        session.update(step="choices", openrouter_key=key)
        session.pop("pkce_verifier", None)
        if problem:
            session["notice"] = problem
    else:
        session["notice"] = "openrouter_failed"
    await _save(session_id, session)
    return _home()


# ── provisioning ────────────────────────────────────────────────────────────

async def _claim_order(order_id: str) -> Optional[str]:
    """Mark the order in progress, or say why it cannot be: ``done`` or ``in_progress``."""
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        prior = orders.get(order_id) or {}
        if prior.get("status") == "provisioned":
            return "done"
        if _claimed_now(prior):
            return "in_progress"
        orders[order_id] = {"status": "in_progress", "started_at": int(time.time()), "via": "connect"}
        rental._save_state(rental.ORDERS_FILENAME, orders)
    return None


def _claimed_now(record: dict) -> bool:
    """Whether a provisioning run holds this order (the claim ``_claim_order`` makes), not stale."""
    return (record.get("status") == "in_progress"
            and time.time() - record.get("started_at", 0) < rental.STALE_IN_PROGRESS_SECONDS)




async def _order_record(order_id: str) -> dict:
    async with rental._state_lock:
        return rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}


def _done_facts(record: dict) -> Optional[dict]:
    """The done page's facts for a provisioned order record, else None."""
    if record.get("status") != "provisioned":
        return None
    result = record.get("result") or {}
    facts = {"site_url": result.get("site_url", ""), "publish_mode": result.get("publish_mode", ""),
             "runs_per_week": result.get("runs_per_week"), "first_article": _first_article(result.get("jobs")),
             "platform": result.get("platform", "")}
    for key in ("chat_only", "voice_only", "dropped"):  # what the done page says beside the agents
        if result.get(key):
            facts[key] = result[key]
    if result.get("site_launch"):  # the free website: the page shows its panel again
        facts.update(site_launch=True, panel_url=result.get("panel_url", ""))
        if not result.get("password_chosen"):  # the customer chose it: the page never shows it again
            facts["panel_password"] = result.get("panel_password", "")
    return facts


async def _finished(order_id: str) -> Optional[dict]:
    """The done page's facts when the order is already provisioned, else None."""
    return _done_facts(await _order_record(order_id))


async def _resume(session: dict) -> bool:
    """Put a session whose order already ended, or waits on ``pending``'s retries, on that page.
    True when it did."""
    record = await _order_record(session["order"]["order_id"])
    done = _done_facts(record)
    if done is not None:  # the link opened again after it did its job, or a retry finished it
        for key in (*_SECRETS, "questionnaire"):
            session.pop(key, None)
        session.update(step="done", done={**(session.get("done") or {}), **done})
        return True
    if record.get("refund_due"):  # given up after 48 hours: the payment comes back
        session["step"] = "refund"
        return True
    if record.get("status") == "existing_profile":  # an order from before every add was automatic
        session.update(step="existing", existing={"site_url": record.get("site_url", "")})
        return True
    if record.get("pending"):  # failed on the page: pending.py retries it
        session["step"] = "pending"
        return True
    return False


async def _existing_profile(session: dict) -> bool:
    """Check the order against what its site already has; True when the page moved on.

    An order already provisioned (by this link in another browser) goes to the done page,
    silently: the profile is its own; one being provisioned right now says so and changes
    nothing. A site that already has a profile never gets a second one: the session is marked
    ``add_to`` that profile and goes on, and finishing adds the new agents to it
    (``flow.add_site_agents``), once the customer has proved the site is theirs.
    """
    record = await _order_record(session["order"]["order_id"])
    done = _done_facts(record)
    if done is not None:  # this order made that profile (another browser finished first): done, no notice
        session.update(step="done", done=done)
        for key in _SECRETS:
            session.pop(key, None)
        return True
    if _claimed_now(record):  # another browser is provisioning this order: its profile, not a duplicate
        session["notice"] = "in_progress"
        return True
    profile = await asyncio.to_thread(flow.profile_for_site, session["site"]["url"])
    if profile is not None and session["site"].get("add_to") != profile:
        session["site"]["add_to"] = profile
    return False


def _first_article(jobs: Optional[list]) -> bool:
    """Whether provisioning queued an article to be written right away."""
    return any(job.get("first_run_job_id") for job in jobs or [])


async def _record_order(order_id: str, entry: dict[str, Any]) -> None:
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        orders[order_id] = entry
        rental._save_state(rental.ORDERS_FILENAME, orders)


PLATFORM_LABELS = {"wordpress": "WordPress", "bl-site": "bl-site"}
# What the session holds between steps that the profile's .env holds afterwards.
_SECRETS = ("wp", "panel_password", "launch_password", "openrouter_key", "openrouter_link", "publish_modes")


async def _set_aside(session: dict, platform: Optional[str]) -> bool:
    """Take the ordered agents ``platform`` cannot run out of the order: refunded (the CEO is told
    once) and named on the last page. True when nothing is left for this page to set up."""
    order = session["order"]
    unsupported = flow.unsupported_agents(order["agents"], platform)
    if unsupported:
        session["order"] = {**order, "agents": [a for a in order["agents"] if a not in unsupported]}
        names = pages.readable(unsupported)
        session["unavailable"] = list(dict.fromkeys([*(session.get("unavailable") or []), *names]))
        if await notices.once(order["order_id"], "refund:" + ",".join(sorted(unsupported))):
            pending.refund_part(order, {agent: "unsupported" for agent in unsupported})
    left = session["order"]["agents"] or session.get("chat") or session.get("voice") or session.get("site_launch")
    return not left and bool(session.get("unavailable") or pages.manual_names(order))


async def _refund_manual(order: dict) -> None:
    """The order's ``manual`` agents (BigLobster's list of what this page does not set up) are
    refunded, never set up by hand: the CEO is told once."""
    names = pages.manual_names(order)
    if names and await notices.once(order["order_id"], "refund:manual"):
        pending.refund_part(order, {name: "manual" for name in names})


_KEY_SHAPE = re.compile(r"sk-or-[A-Za-z0-9_-]+")


def _redacted(detail: str) -> str:
    """OpenRouter's refusal, shortened, with anything shaped like a key taken out, for the order
    record and the log."""
    return _KEY_SHAPE.sub("sk-or-…", str(detail or ""))[:300]


async def _key_refused(session: dict, outcome: dict) -> Optional[str]:
    """The notice for a setup OpenRouter refused because of the customer's own key, recorded with
    OpenRouter's words; None for any other failure. ``invalid_api_key`` sends the customer to
    connect OpenRouter again; ``openrouter_budget`` (a spending limit or no credit) keeps the key
    and the page on «Poner en marcha», which retries with it."""
    code = outcome.get("code")
    if code not in ("invalid_api_key", "openrouter_budget"):
        return None
    order = session["order"]
    await _record_order(order["order_id"], {"status": "failed", "code": code, "via": "connect",
                                            "detail": _redacted(outcome.get("detail", "")),
                                            "failed_at": int(time.time()), "slug": order["slug"]})
    if code == "openrouter_budget":
        session["step"] = "choices"
        return code
    return _back_to_openrouter(session)


def _back_to_openrouter(session: dict) -> str:
    """The customer's new key does not work (no credit, or revoked): connect OpenRouter again."""
    verifier, challenge = flow.pkce_pair()
    session.pop("openrouter_key", None)
    session.update(step="openrouter", pkce_verifier=verifier, openrouter_link=flow.openrouter_link(challenge))
    return "invalid_api_key"


def _to_pending(session: dict) -> None:
    for key in (*_SECRETS, "questionnaire"):  # kept in the order record for the retries, not the browser's session
        session.pop(key, None)
    session["step"] = "pending"


async def _provision_site_launch(session: dict, mode: str, runs: int) -> Optional[str]:
    """The free website: a pool instance, ``site-setup`` and the agents, the webhook's own way."""
    order = session["order"]
    await _set_aside(session, "bl-site")  # only if the offer shrank after the link was opened
    order = session["order"]
    inputs = {"questionnaire": session["questionnaire"], "openrouter_key": session["openrouter_key"],
              "publish_mode": mode, "runs_per_week": runs, "topics": session.get("topics") or ""}
    if session.get("launch_password"):  # the customer's own (a session from before that step has none)
        inputs["panel_password"] = session["launch_password"]
    outcome = await site_launch.provision(order, inputs)
    if outcome["status"] == "in_progress":
        return "in_progress"
    if outcome["status"] == "failed":
        notice = await _key_refused(session, outcome)  # the customer's own key: theirs to fix here
        if notice:
            return notice
        _to_pending(session)
        return None
    done = _done_facts({"status": "provisioned", "result": outcome["payload"]}) or {}
    done["emailed_to"] = outcome.get("emailed")
    for key in (*_SECRETS, "questionnaire"):
        session.pop(key, None)
    session.update(step="done", done=done)
    return None


def _site_inputs(session: dict, mode: str, runs: int) -> dict:
    """What ``pending.finish_site`` needs, kept in the order record if it fails."""
    site = session["site"]
    return {"site": {key: site.get(key) for key in ("url", "platform", "add_to")}, "wp": session.get("wp"),
            "panel_password": session.get("panel_password"), "openrouter_key": session.get("openrouter_key"),
            "publish_mode": mode, "runs_per_week": runs, "topics": session.get("topics") or ""}


async def _provision(session: dict, mode: str, runs: int) -> Optional[str]:
    if session.get("site_launch"):
        return await _provision_site_launch(session, mode, runs)
    platform = session["site"].get("platform")
    if await _set_aside(session, platform):  # the offer shrank after the link was opened: nothing left
        session["step"] = "unsupported"
        return None
    order = session["order"]
    if await _existing_profile(session):  # the order moved on since the site step
        return None
    claimed = await _claim_order(order["order_id"])
    if claimed == "done":
        session.update(step="done", done=await _finished(order["order_id"]) or {})
        return None
    if claimed:
        return "in_progress"
    if not order["agents"] and session["site"].get("add_to"):  # the chat or the receptionist on a profile
        return await _chat_alone(session)
    inputs = _site_inputs(session, mode, runs)
    outcome = await pending.finish_site(order, inputs)
    if outcome["status"] == "refused":  # another WordPress user than the one the agents sign in as
        await _record_order(order["order_id"], {"status": "failed", "code": outcome["code"], "via": "connect",
                                                "failed_at": int(time.time()), "slug": order["slug"]})
        session.pop("wp", None)
        state = secrets.token_urlsafe(24)
        session["site"].update(state=state, authorize_link=flow.wordpress_authorize_link(
            session["site"].get("authorize", ""), state))
        session["step"] = "site"
        return "not_owner"
    if outcome["status"] == "failed":
        notice = None if session["site"].get("add_to") else await _key_refused(session, outcome)
        if notice:
            return notice
        if await pending.keep(order, inputs, outcome["code"], outcome["detail"]):
            label = PLATFORM_LABELS.get(platform, platform)
            pending.first_failure(order, outcome["code"], outcome["detail"], f"for {label} {session['site']['url']}")
        _to_pending(session)
        return None
    done = outcome["done"]
    if done.get("chat_only") and session.get("voice") and not session.get("chat"):
        done["voice_only"] = True
    for key in _SECRETS:  # the secrets now live in the profile's .env only
        session.pop(key, None)
    session.update(step="done", done=done)
    return None


async def _chat_alone(session: dict) -> Optional[str]:
    """An order of only the Chat Assistant or the AI receptionist (or both), for a site whose
    profile gets it (no agent is added). The order is claimed."""
    order, site = session["order"], session["site"]
    done = {"site_url": site["url"], "publish_mode": "", "runs_per_week": 0, "platform": site.get("platform")}
    if session.get("voice") and not session.get("chat"):
        done["voice_only"] = True
    await _record_order(order["order_id"], {
        "status": "provisioned", "provisioned_at": int(time.time()), "via": "connect",
        "result": {"order_id": order["order_id"], "profile": site["add_to"], "added_to_existing": True,
                   "chat_only": True, **done, "jobs": []}})
    for key in _SECRETS:
        session.pop(key, None)
    session.update(step="done", done={**done, "chat_only": True})
    return None
