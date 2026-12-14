"""The connect page's routes: ``/conectar`` and the two return addresses (fork-owned).

Public on purpose (``dashboard_auth/public_paths.py``): the customer has no dashboard login.
What protects it instead:

* **Nothing happens without a signed order link** (``order_link``). The link is swapped for
  an HttpOnly session cookie on the first visit and the token leaves the address bar.
* **Every form carries the session's CSRF token**; the cookie is ``SameSite=Lax`` so it still
  arrives on the top-level redirects back from WordPress and OpenRouter.
* **The WordPress return must carry this session's state** and name the site the customer
  typed; the OpenRouter return is bound by PKCE.
* **Responses are uncacheable, unframeable and send no Referer**, and the CSP allows no
  script at all: the pages have none.
* **A paid order provisions once**: the rental webhook's own order file and lock decide it.

The Application Password arrives as query parameters on ``/conectar/wp`` (that is how
WordPress's authorize screen answers). This server logs no request lines (uvicorn at
``warning``), and the handler redirects at once so it does not stay in the address bar.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from typing import Any, Optional
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import flow, order_link, pages, sessions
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


def _home() -> RedirectResponse:
    return RedirectResponse("/conectar", status_code=303, headers=_SECURITY_HEADERS)


def _expired(lang: str = "es") -> HTMLResponse:
    return _html(pages.fixed_error("expired", lang), 403)


async def _save(session_id: str, session: dict) -> None:
    async with sessions.lock:
        await asyncio.to_thread(sessions.save, session_id, session)


def _same(given: str, expected: str) -> bool:
    """Constant-time compare that does not raise on non-ASCII input (``compare_digest`` on str does)."""
    return secrets.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def _session(request: Request) -> tuple[Optional[str], Optional[dict]]:
    session_id = request.cookies.get(sessions.COOKIE)
    return session_id, sessions.load(session_id)


# ── GET /conectar ───────────────────────────────────────────────────────────

@router.get("/conectar")
async def connect_page(request: Request, o: Optional[str] = None):
    if o is not None:
        order = order_link.verify(o)
        if order is None:
            return _expired(order_link.peek_lang(o))
        unsupported = flow.unsupported_agents(order["agents"])
        if unsupported:  # say so before the customer does any step, not after the last one
            _report_unsupported(order, unsupported)
            return _html(pages.unsupported_agents(unsupported, pages.lang_of(order)))
        session_id, session = sessions.start(order)
        if flow.needs_pexels(order["agents"]):
            session["needs_pexels"] = True
        done = await _finished(order["order_id"])
        if done is not None:  # the link opened again after it did its job
            session.update(step="done", done=done)
        await _save(session_id, session)
        response = _home()
        response.set_cookie(sessions.COOKIE, session_id, max_age=sessions.MAX_AGE_SECONDS, path="/conectar",
                            httponly=True, samesite="lax", secure=flow.base_url().startswith("https://"))
        return response
    session_id, session = _session(request)
    if session is None:
        return _expired()
    notice = session.pop("notice", None)
    if notice:  # left by a redirect: shown once, then forgotten
        await _save(session_id, session)
    return _html(pages.render(session, notice))


# ── POST /conectar ──────────────────────────────────────────────────────────

async def _form(request: Request) -> dict[str, str]:
    raw = await request.body()
    if len(raw) > _MAX_FORM_BYTES:
        return {}
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", errors="replace")).items()}


async def _action_site(session: dict, form: dict) -> Optional[str]:
    session["attempts"] = session.get("attempts", 0) + 1
    if session["attempts"] > MAX_SITE_ATTEMPTS:
        return "too_many"
    typed = (form.get("url") or "").strip()[:300]
    found = await asyncio.to_thread(flow.detect_site, typed)
    session["site"] = {"typed": typed, "url": found["site_url"], "platform": found["platform"]}
    if found["problem"]:
        return found["problem"]
    if found["platform"] == "wordpress":
        state = secrets.token_urlsafe(24)
        session["site"].update(authorize=found["authorize"], state=state,
                               authorize_link=flow.wordpress_authorize_link(found["authorize"], state))
    return None


async def _action_restart(session: dict, _form: dict) -> Optional[str]:
    session.pop("site", None)
    session["step"] = "site"
    return None


async def _action_pexels(session: dict, form: dict) -> Optional[str]:
    if session.get("step") != "pexels":
        return None
    key = (form.get("pexels_key") or "").strip()[:200]
    problem = await asyncio.to_thread(flow.check_pexels_key, key)
    if problem:
        return problem
    session.update(step="choices", pexels_key=key)
    return None


async def _action_finish(session: dict, form: dict) -> Optional[str]:
    if session.get("step") != "choices":
        return None
    if pages.needs_pexels(session) and not session.get("pexels_key"):
        session["step"] = "pexels"  # never provision Social Shorts without the key it needs
        return None
    mode = form.get("publish_mode") if form.get("publish_mode") in PUBLISH_MODES else "draft"
    if mode not in (session.get("publish_modes") or PUBLISH_MODES):
        mode = "draft"
    try:
        runs = min(7, max(1, int(form.get("runs_per_week") or 2)))
    except ValueError:
        runs = 2
    return await _provision(session, mode, runs, (form.get("fal_key") or "").strip()[:200] or None)


_ACTIONS = {"site": _action_site, "restart": _action_restart, "pexels": _action_pexels, "finish": _action_finish}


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
    await _save(session_id, session)
    return _home()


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
    verifier, challenge = flow.pkce_pair()
    session.update(step="openrouter", wp={"user": user[:120], "password": password[:200]}, publish_modes=modes,
                   pkce_verifier=verifier, openrouter_link=flow.openrouter_link(challenge))
    session["site"].pop("state", None)  # one approval per state
    return None


@router.get("/conectar/openrouter")
async def openrouter_return(request: Request, code: Optional[str] = None):
    session_id, session = _session(request)
    if session is None or session.get("step") != "openrouter" or not session.get("pkce_verifier"):
        return _expired()
    key = await asyncio.to_thread(flow.redeem_openrouter_code, code, session["pkce_verifier"]) if code else None
    if key:
        session.update(step="pexels" if pages.needs_pexels(session) else "choices", openrouter_key=key)
        session.pop("pkce_verifier", None)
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
        if prior.get("status") == "in_progress" and time.time() - prior.get("started_at", 0) < rental.STALE_IN_PROGRESS_SECONDS:
            return "in_progress"
        orders[order_id] = {"status": "in_progress", "started_at": int(time.time()), "via": "connect"}
        rental._save_state(rental.ORDERS_FILENAME, orders)
    return None


async def _finished(order_id: str) -> Optional[dict]:
    """The done page's facts when the order is already provisioned, else None."""
    async with rental._state_lock:
        prior = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    if prior.get("status") != "provisioned":
        return None
    result = prior.get("result") or {}
    return {"site_url": result.get("site_url", ""), "publish_mode": result.get("publish_mode", ""),
            "runs_per_week": result.get("runs_per_week"), "first_article": _first_article(result.get("jobs"))}


def _first_article(jobs: Optional[list]) -> bool:
    """Whether provisioning queued an article to be written right away."""
    return any(job.get("first_run_job_id") for job in jobs or [])


async def _record_order(order_id: str, entry: dict[str, Any]) -> None:
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        orders[order_id] = entry
        rental._save_state(rental.ORDERS_FILENAME, orders)


def _report_unsupported(order: dict, unsupported: list[str]) -> None:
    rental._notify_ceo(f"⚠️ Connect: order {order['order_id']} ({order['client_name']}) ordered agents a "
                       f"WordPress site cannot run yet: {', '.join(unsupported)}. Write to the customer.")


async def _provision(session: dict, mode: str, runs: int, fal_key: Optional[str]) -> Optional[str]:
    order = session["order"]
    unsupported = flow.unsupported_agents(order["agents"])
    if unsupported:  # only if the offer shrank after the link was opened
        _report_unsupported(order, unsupported)
        return "failed"
    claimed = await _claim_order(order["order_id"])
    if claimed == "done":
        session.update(step="done", done=await _finished(order["order_id"]) or {})
        return None
    if claimed:
        return "in_progress"
    code, detail, result = await asyncio.to_thread(flow.provision_wordpress, order, session, mode, runs, fal_key)
    if code:
        await _record_order(order["order_id"], {"status": "failed", "code": code, "detail": detail,
                                                "failed_at": int(time.time()), "slug": order["slug"], "via": "connect"})
        rental._notify_ceo(f"⚠️ Connect: order {order['order_id']} ({order['client_name']}, WordPress "
                           f"{session['site']['url']}) FAILED to provision.\nCode: {code}\n{detail}")
        return "invalid_api_key" if code == "invalid_api_key" else "failed"
    done = {"site_url": session["site"]["url"], "publish_mode": mode, "runs_per_week": runs}
    await _record_order(order["order_id"], {
        "status": "provisioned", "provisioned_at": int(time.time()), "via": "connect",
        "result": {"order_id": order["order_id"], "profile": result["profile"], "platform": "wordpress",
                   **done, "jobs": result["jobs"]}})
    done["first_article"] = _first_article(result["jobs"])
    rental._notify_ceo(f"✅ Connect: order {order['order_id']} provisioned for {order['client_name']} on WordPress "
                       f"{done['site_url']} ({mode}, {runs}/week). Profile: {result['profile']}")
    # The secrets now live in the profile's .env only.
    for key in ("wp", "openrouter_key", "openrouter_link", "publish_modes", "pexels_key"):
        session.pop(key, None)
    session.update(step="done", done=done)
    return None
