"""Payment-confirmed provisioning webhook for BigLobster rentals.

This is the trigger ``AGENT_RENTAL_SETUP.md`` deferred until a payment gate
existed. BigLobster owns the Stripe integration; when an order is confirmed on
its side it POSTs the order here, HMAC-signed with a shared secret, and this
module calls ``scripts/provision_bl_client.provision()`` — the exact same code
path the CEO runs by hand. No human is in the per-order loop.

Design notes worth keeping in mind before changing anything here:

* **Deterministic, not agentic.** The existing webhook *adapter*
  (``gateway/platforms/webhook.py``) turns a payload into a prompt and lets a
  model act on it. That is the wrong shape for provisioning a paid order — a
  model that skips a step spends the buyer's money and creates half a tenant.
  This route calls the provisioning function directly.
* **Its own auth, like /api/delegate.** The path is on the dashboard-auth
  allowlist (``dashboard_auth/public_paths.py``) so BigLobster's server-to-server
  call is not bounced by the OAuth gate. The HMAC check below — not the
  allowlist — is the security boundary, and it is mandatory: with no secret
  configured, the route refuses every request rather than running open.
* **Idempotent on ``order_id``.** Stripe webhooks retry. A replay of an order
  that already provisioned returns the stored result instead of creating a
  second profile and a second set of cron jobs billed to the buyer's key.

See AGENT_RENTAL_SETUP.md for the request/response contract, which is written
so the BigLobster side can be wired against it without reading this file.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from tools.bl_site_client import USER_AGENT
from utils import atomic_replace

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

_log = logging.getLogger(__name__)

router = APIRouter()

# Shared secret with BigLobster's Stripe-side server. A credential, so it lives
# in .env (config.yaml is for behaviour, per AGENTS.md). Unset => route closed.
SECRET_ENV_VAR = "BL_RENTAL_WEBHOOK_SECRET"

SIGNATURE_HEADER = "x-bl-signature"
TIMESTAMP_HEADER = "x-bl-timestamp"

# Replay window for the signed timestamp. Wide enough for a slow Stripe->
# BigLobster->Hermes hop and modest clock skew, narrow enough that a captured
# request is not indefinitely replayable.
MAX_TIMESTAMP_SKEW_SECONDS = 300

# How long an order may sit "in_progress" before a retry is allowed to take it
# over. Provisioning takes seconds; anything past this is a crashed run, and a
# paid order must not be pinned by one.
STALE_IN_PROGRESS_SECONDS = 1800

# Durable state, both under HERMES_HOME and 0600 (they hold panel passwords and
# order details), written the same tempfile+chmod+atomic_replace way
# hermes_cli/webhook.py writes its subscription secrets.
ORDERS_FILENAME = "bl_rental_orders.json"
INSTANCES_FILENAME = "bl_site_instances.json"
_STATE_FILE_MODE = 0o600

class _StateLock:
    """An asyncio lock that also holds a file lock, for ``async with``.

    Two processes serve these handlers: the dashboard, and the gateway for the Webapp (the owner's
    ``/reglas`` and ``/bajas``). The asyncio lock orders one process's handlers; the file lock keeps
    the other from saving over what this one just read. It polls instead of blocking a thread, so a
    cancelled request can never leave the file locked. The system drops it if the process dies."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._fd: Optional[int] = None

    async def __aenter__(self) -> None:
        await self._lock.acquire()
        fd = None
        try:
            if fcntl is not None:
                home = _hermes_home()
                home.mkdir(parents=True, exist_ok=True)
                fd = os.open(home / STATE_LOCK_FILENAME, os.O_RDWR | os.O_CREAT, _STATE_FILE_MODE)
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        await asyncio.sleep(0.05)
            self._fd = fd
        except BaseException:
            if fd is not None:
                os.close(fd)
            self._lock.release()
            raise

    async def __aexit__(self, *_exc: object) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)  # closing it unlocks it
        self._lock.release()


# Guards the read-decide-write window on both files, which are the cross-restart record.
STATE_LOCK_FILENAME = ".bl_state.lock"
_state_lock = _StateLock()


# ---------------------------------------------------------------------------
# State files
# ---------------------------------------------------------------------------

def _hermes_home() -> Path:
    from hermes_constants import get_hermes_home

    return get_hermes_home()


def _load_state(filename: str) -> dict:
    path = _hermes_home() / filename
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        _log.exception("Could not read %s; treating as empty", path)
        return {}


def _save_state(filename: str, data: dict) -> None:
    path = _hermes_home() / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, _STATE_FILE_MODE)
        atomic_replace(tmp_path, path)
        os.chmod(path, _STATE_FILE_MODE)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def _verify_signature(raw_body: bytes, signature: str, timestamp: str, secret: str) -> Optional[str]:
    """Return None when the request is authentic, else a reason string.

    Signed content is ``<timestamp>.<raw body>``, so a captured body cannot be
    replayed outside the window with its original signature. Both the header
    comparison and the digest comparison are constant time.
    """
    if not signature or not timestamp:
        return "missing signature or timestamp header"
    try:
        sent_at = int(timestamp)
    except ValueError:
        return "timestamp header is not an integer unix time"
    if abs(time.time() - sent_at) > MAX_TIMESTAMP_SKEW_SECONDS:
        return "timestamp outside the replay window"

    expected = hmac.new(
        secret.encode(),
        timestamp.encode() + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    provided = signature.removeprefix("sha256=")
    if not hmac.compare_digest(provided.encode(), expected.encode()):
        return "signature mismatch"
    return None


# ---------------------------------------------------------------------------
# Instance pool
# ---------------------------------------------------------------------------
# A paid checkout cannot wait for someone to click through Zeabur, so blank
# bl-site-package instances are deployed AHEAD of demand and claimed here. That
# turns "deploy a site for this customer" (per-order human work, which is what
# makes something a custom project) into restocking inventory, which is not
# per-order and not per-customer.
#
# ~/.hermes/bl_site_instances.json:
#   {"instances": [{"site_url": "https://bl-blank-01.example.com",
#                   "status": "free"}]}

def _claim_instance(order_id: str) -> Optional[str]:
    state = _load_state(INSTANCES_FILENAME)
    instances = state.get("instances")
    if not isinstance(instances, list):
        return None
    for entry in instances:
        if isinstance(entry, dict) and entry.get("status") == "free" and entry.get("site_url"):
            entry["status"] = "claimed"
            entry["order_id"] = order_id
            entry["claimed_at"] = int(time.time())
            _save_state(INSTANCES_FILENAME, state)
            return entry["site_url"]
    return None


def _release_instance(site_url: str) -> None:
    """Hand a claimed instance back after a failed provision.

    Without this a transient failure would burn a blank instance per retry and
    silently drain the pool.
    """
    state = _load_state(INSTANCES_FILENAME)
    for entry in state.get("instances", []) or []:
        if isinstance(entry, dict) and entry.get("site_url") == site_url:
            entry["status"] = "free"
            entry.pop("order_id", None)
            entry.pop("claimed_at", None)
    _save_state(INSTANCES_FILENAME, state)


def _kept_instance(prior: Optional[dict], order_id: str) -> Optional[dict]:
    """``{"site_url", "panel_password"}`` of the pool instance an earlier attempt of this order
    set up and kept (see ``_after_failure``), else None. Only while the pool still lists it as
    claimed by this very order."""
    if not isinstance(prior, dict) or not prior.get("site_url") or not prior.get("panel_password"):
        return None
    for entry in _load_state(INSTANCES_FILENAME).get("instances", []) or []:
        if (isinstance(entry, dict) and entry.get("site_url") == prior["site_url"]
                and entry.get("status") == "claimed" and entry.get("order_id") == order_id):
            return {"site_url": prior["site_url"], "panel_password": prior["panel_password"]}
    return None


def _setup_status(site_url: str) -> Optional[dict]:
    """The instance's public ``/api/setup/status`` (``configured``, ``company_name``), or None
    when it cannot be read.

    Sent with our own User-Agent: Cloudflare answers 403 to urllib's default one, and a customer's
    domain behind it (the reference ``cliente.biglobster.top``, 2026-12-20) read as unreadable, so
    the pool's release gate never opened."""
    request = urllib.request.Request(f"{site_url.rstrip('/')}/api/setup/status",
                                     headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as resp:
            body = json.loads(resp.read(65536))
    except (OSError, ValueError):
        return None
    return body if isinstance(body, dict) and isinstance(body.get("configured"), bool) else None


def _after_failure(site_url: str, ours: bool) -> str:
    """What a failed order does with the pool instance it claimed: ``release``, ``keep`` or ``retire``.

    ``ours``: this order found it blank (or kept it from an earlier attempt), so any setup on it
    is this order's, under the password the order record holds. A configured instance refuses a
    second setup, so back in the pool as free it would fail every later order that claims it
    (s-b19yx7, canary 2026-12-16): ours, it stays claimed for the retry; anyone else's, or
    unreadable, it is no good without a human, and ``retire`` takes it out of the pool.
    """
    status = _setup_status(site_url)
    if status is None:
        return "retire"
    if status["configured"] is False:
        return "release"
    return "keep" if ours else "retire"


def _retire_instance(site_url: str, order_id: str, reason: str, *, status: str = "broken",
                     delete: bool = False) -> None:
    """Take a claimed instance out of the pool: neither free nor any order's (restock replaces it).

    ``broken`` is a real fault, for a person to look at. ``retired`` is one that worked and whose order
    was deleted; with ``delete``, ``bl_site_ops.cleanup_sweep`` has its app deleted and drops the entry.
    """
    state = _load_state(INSTANCES_FILENAME)
    for entry in state.get("instances", []) or []:
        if isinstance(entry, dict) and entry.get("site_url") == site_url:
            entry.update({"status": status, f"{status}_at": int(time.time()), f"{status}_reason": reason,
                          f"{status}_order_id": entry.pop("order_id", order_id)})
            if delete:
                entry["delete_app"] = True
            entry.pop("claimed_at", None)
    _save_state(INSTANCES_FILENAME, state)


def _free_instance_count() -> int:
    instances = _load_state(INSTANCES_FILENAME).get("instances") or []
    return sum(1 for e in instances if isinstance(e, dict) and e.get("status") == "free")


# ---------------------------------------------------------------------------
# CEO notification
# ---------------------------------------------------------------------------

def _quiet(text: str) -> None:
    """A CEO notice its caller sends itself, once: logged here, not sent."""
    _log.info("rental notice left to the caller: %s", text.splitlines()[0] if text else "")


def _notify_ceo(text: str) -> None:
    """Telegram ping to the home channel; an e-mail to ``OPERATOR_EMAIL`` when it does not go out.

    A paid order that fails must never fail *silently* — the buyer has been
    charged on the BigLobster side. ``send_message_tool`` reports a failed delivery in
    its JSON reply rather than raising, so the reply is read: anything but a delivery
    (an ``error`` key, an unreadable reply, an exception) sends the same text by e-mail
    through Website Maintenance's SMTP account (``tools/maintenance_mail.py``). Nothing
    here raises: the HTTP response is the authoritative signal to BigLobster.
    """
    error = None
    try:
        from gateway.outbound.send import send_message_tool  # health: allow PLC0415 -- gateway code only when a notice is sent

        reply = send_message_tool({"action": "send", "target": "telegram", "message": text})
        result = json.loads(reply) if isinstance(reply, str) else reply
        if not isinstance(result, dict):
            error = "unreadable reply"
        elif result.get("error"):
            error = str(result["error"])[:300]
    except Exception:
        _log.exception("Could not notify the CEO on Telegram")
        error = "an exception (traceback in agent.log)"
    if error is None:
        return
    _log.warning("CEO Telegram notice not delivered (%s); sending it by e-mail", error)
    try:
        from tools import maintenance_mail  # health: allow PLC0415 -- SMTP only on the fallback path

        subject = "Aviso de Hermes: " + (text.strip().splitlines() or [""])[0][:120]
        body = f"{text}\n\n(Este aviso no salió por Telegram: {error})"
        sent = maintenance_mail.send(maintenance_mail.settings()["operator"], subject, body)
        if not sent["sent"]:
            _log.error("CEO notice lost: Telegram failed (%s) and e-mail failed (%s %s)",
                       error, sent["error"], sent["detail"] or "")
    except (ImportError, OSError, ValueError):  # send() already turns SMTP failures into a result
        _log.exception("CEO notice lost: Telegram failed (%s) and the e-mail fallback raised", error)


# ---------------------------------------------------------------------------
# Request/response models
# ---------------------------------------------------------------------------

class RentalOrder(BaseModel):
    order_id: str
    slug: str
    client_name: str
    openrouter_key: str
    agents: list[str]
    questionnaire: dict[str, Any] | None = None
    # Optional — omit to claim a blank instance from the pool.
    site_url: Optional[str] = None
    # Optional — omit and one is generated and returned for BigLobster to send
    # to the buyer. Never logged.
    panel_password: Optional[str] = None
    # Optional: the buyer's own Pexels key. Social Shorts uses Mixkit's free footage
    # without one; with one it searches Pexels first.
    pexels_key: Optional[str] = None
    old_site_url: Optional[str] = None
    # Optional, provision()'s defaults when omitted (2 a week, live, Spanish). The connect
    # page's Site Launch passes what the customer chose; BigLobster's webhook need not.
    runs_per_week: Optional[int] = None
    publish_mode: Optional[str] = None
    customer_lang: Optional[str] = None
    # What the customer sells and wants to be found for (the connect page asks).
    topics: Optional[list[str]] = None


# Error code -> HTTP status. 4xx means "this order is wrong, a retry with the
# same body will fail the same way"; 5xx means "try again". Getting this split
# right is what keeps Stripe's retry schedule from hammering a doomed order.
_STATUS_BY_CODE = {
    "invalid_questionnaire": 400,
    "invalid_order": 400,
    "invalid_api_key": 400,
    "openrouter_budget": 400,
    "slug_collision": 409,
    "site_already_claimed": 409,
    "no_instance_available": 503,
    "site_unreachable": 502,
    "site_setup_failed": 502,
    "internal": 500,
}


def _error(code: str, detail: str, order_id: str, **extra: Any) -> JSONResponse:
    body = {"status": "failed", "code": code, "detail": detail, "order_id": order_id}
    body.update(extra)
    return JSONResponse(status_code=_STATUS_BY_CODE.get(code, 500), content=body)


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

@router.post("/api/bl/rental/provision")
async def post_bl_rental_provision(request: Request):
    # A request with no signature is refused before anything else, configured or not: the
    # public route answers an anonymous caller 401, never what this engine has set up.
    if not request.headers.get(SIGNATURE_HEADER) or not request.headers.get(TIMESTAMP_HEADER):
        return JSONResponse(status_code=401, content={
            "status": "failed", "code": "unauthorized", "detail": "missing signature or timestamp header"})
    secret = os.environ.get(SECRET_ENV_VAR, "").strip()
    if not secret:
        # Fail closed. An unauthenticated provisioning endpoint would let
        # anyone create profiles and cron jobs on this engine.
        _log.error("%s is not set — refusing rental provisioning requests", SECRET_ENV_VAR)
        return JSONResponse(
            status_code=503,
            content={"status": "failed", "code": "not_configured",
                     "detail": f"{SECRET_ENV_VAR} is not set on the Hermes engine."},
        )

    raw_body = await request.body()
    reason = _verify_signature(
        raw_body,
        request.headers.get(SIGNATURE_HEADER, ""),
        request.headers.get(TIMESTAMP_HEADER, ""),
        secret,
    )
    if reason:
        _log.warning("Rejected rental provisioning request: %s", reason)
        return JSONResponse(status_code=401, content={"status": "failed", "code": "unauthorized", "detail": reason})

    try:
        order = RentalOrder(**json.loads(raw_body.decode("utf-8")))
    except Exception as exc:
        return _error("invalid_order", f"Malformed order payload: {exc}", order_id="")

    outcome = await provision_order(order)
    if outcome["status"] == "in_progress":
        return JSONResponse(
            status_code=409,
            content={"status": "in_progress", "order_id": order.order_id,
                     "detail": "This order is already being provisioned."},
        )
    if outcome["status"] == "failed":
        return _error(outcome["code"], outcome["detail"], order.order_id)
    if outcome.get("replay"):
        result = dict(outcome["payload"])
        result["idempotent_replay"] = True
        return JSONResponse(status_code=200, content=result)
    return JSONResponse(status_code=200, content=outcome["payload"])


# What an automatic retry needs (``bl_connect/pending.py``): kept through the claim, or a restart in
# the middle of it would leave a paid order with nothing to retry from and nobody told.
_PENDING_KEYS = ("pending", "connect_order", "connect_inputs")


def stale_claim(record: dict, now: float) -> bool:
    """Whether the run that claimed this order is taken for dead (Hermes stopped in the middle)."""
    return (record.get("status") == "in_progress"
            and now - (record.get("started_at") or 0) >= STALE_IN_PROGRESS_SECONDS)


async def provision_order(order: RentalOrder, *, record: Optional[dict] = None,
                          payload_extra: Optional[dict] = None,
                          label: str = "BigLobster rental order",
                          retry_hint: str = "then BigLobster can replay the webhook",
                          quiet_failures: bool = False) -> dict[str, Any]:
    """Provision one paid order, once: the webhook's whole decision, shared with the connect
    page's Site Launch (``hermes_cli/bl_connect``) so both claim, provision, release and alert
    the same way.

    Returns ``{"status": "in_progress"}``, ``{"status": "failed", "code", "detail"}`` or
    ``{"status": "provisioned", "payload", "replay"}``. ``record`` is merged into every order
    record written (``via``), ``payload_extra`` into the stored and returned payload, and
    ``label`` starts every CEO notice about the order; ``retry_hint`` ends the empty-pool one.
    ``quiet_failures`` (the connect page's automatic retries, ``bl_connect/pending.py``) leaves
    out the empty-pool and failure notices, which that module sends once, not every 30 minutes;
    a pool instance retired on the way is still reported.
    """
    record = record or {}
    async with _state_lock:
        orders = _load_state(ORDERS_FILENAME)
        prior = orders.get(order.order_id)
        if prior:
            # Idempotency: a retried webhook must not double-provision.
            if prior.get("status") == "in_progress":
                # A crash mid-provision would otherwise pin a paid order at
                # "in progress" forever and 409 every retry. Anything older
                # than the stale window is treated as retryable — provision()
                # re-checks the slug and the template application is
                # idempotent, so a genuine straggler still can't double up.
                if not stale_claim(prior, time.time()):
                    return {"status": "in_progress"}
                _log.warning("Order %s was stuck in_progress since %s; retrying", order.order_id,
                             prior.get("started_at"))
            if prior.get("status") == "provisioned":
                return {"status": "provisioned", "payload": dict(prior["result"]), "replay": True}
            # A previously failed order is allowed to retry from scratch.

        # An instance an earlier attempt already set up is this order's: reuse it and its password.
        kept = None if order.site_url else _kept_instance(prior, order.order_id)
        site_url = order.site_url or (kept or {}).get("site_url") or _claim_instance(order.order_id)
        claimed_from_pool = site_url is not None and order.site_url is None
        if not site_url:
            (_quiet if quiet_failures else _notify_ceo)(
                f"⚠️ {label} {order.order_id} ({order.client_name}) could not be "
                "provisioned: the blank bl-site-package instance pool is empty. The buyer has "
                "paid. Deploy more blank instances and register them in "
                f"~/.hermes/{INSTANCES_FILENAME}, {retry_hint}."
            )
            return {"status": "failed", "code": "no_instance_available",
                    "detail": "No blank site instance is available to claim."}

        # A kept instance already holds its password: nothing else could sign in to it.
        panel_password = (kept or {}).get("panel_password") or order.panel_password or secrets.token_urlsafe(18)
        # The password is kept from the start (this file is 0600 and holds every panel password):
        # a crash past the site's setup must still leave a retry that can sign in.
        orders[order.order_id] = {"status": "in_progress", "started_at": int(time.time()),
                                  "slug": order.slug, "site_url": site_url, "panel_password": panel_password,
                                  **{key: prior[key] for key in _PENDING_KEYS if prior and key in prior}, **record}
        _save_state(ORDERS_FILENAME, orders)

    # A fresh claim must be blank: one set up before (a lost password, a hand edit) would refuse
    # this order's setup and sign-in. Out of the pool it goes, and the next one is claimed.
    ours = kept is not None
    while claimed_from_pool and not ours:
        status = await asyncio.get_running_loop().run_in_executor(None, _setup_status, site_url)
        if status is None or status["configured"] is False:
            ours = status is not None
            break
        async with _state_lock:
            _retire_instance(site_url, order.order_id, "set up before this order claimed it")
            retired, site_url = site_url, _claim_instance(order.order_id)
            orders = _load_state(ORDERS_FILENAME)
            if site_url:
                orders[order.order_id]["site_url"] = site_url
            else:
                orders[order.order_id] = {"status": "failed", "code": "no_instance_available",
                                          "detail": "No blank site instance is available to claim.",
                                          "failed_at": int(time.time()), "slug": order.slug, **record}
            _save_state(ORDERS_FILENAME, orders)
        _notify_ceo(f"⚠️ Pool instance {retired} was already set up when {label} {order.order_id} claimed it, so "
                    f"it is out of the pool (status broken in {INSTANCES_FILENAME}): reset it in Coolify, or "
                    "delete its entry." + ("" if site_url else f" No other blank instance is left: {retry_hint}."))
        if not site_url:
            return {"status": "failed", "code": "no_instance_available",
                    "detail": "No blank site instance is available to claim."}

    code, detail, result = await asyncio.get_running_loop().run_in_executor(
        None, _run_provision, order, site_url, panel_password
    )

    fate = "release"
    if code and claimed_from_pool:
        fate = await asyncio.get_running_loop().run_in_executor(None, _after_failure, site_url, ours)

    async with _state_lock:
        orders = _load_state(ORDERS_FILENAME)
        if code:
            failed = {"status": "failed", "code": code, "detail": detail,
                      "failed_at": int(time.time()), "slug": order.slug, **record}
            if claimed_from_pool and fate != "release":  # the retry (keep) or a human (retire) signs in with it
                failed.update(site_url=site_url, panel_password=panel_password)
            orders[order.order_id] = failed
            _save_state(ORDERS_FILENAME, orders)
            if claimed_from_pool and fate == "release":
                _release_instance(site_url)
            elif claimed_from_pool and fate == "retire":
                _retire_instance(site_url, order.order_id, code)
        else:
            payload = {
                "status": "provisioned",
                "order_id": order.order_id,
                "profile": result["profile"],
                "site_url": site_url,
                "panel_url": f"{site_url.rstrip('/')}/panel",
                "panel_password": panel_password,
                "jobs": result["jobs"],
                "site_setup": result.get("site_setup"),
                **(payload_extra or {}),
            }
            orders[order.order_id] = {"status": "provisioned", "provisioned_at": int(time.time()),
                                      "result": payload, **record}
            _save_state(ORDERS_FILENAME, orders)

    if code:
        (_quiet if quiet_failures else _notify_ceo)(
            f"⚠️ {label} {order.order_id} ({order.client_name}) FAILED to provision.\n"
            f"Code: {code}\n{detail}\n"
            + (f"The instance {site_url} was set up for this order and stays claimed for it: a retry "
               "reuses it with the same password.\n" if claimed_from_pool and fate == "keep" else "")
            + (f"The instance {site_url} is set up for someone else, or did not answer, so it is out of the "
               f"pool (status broken in {INSTANCES_FILENAME}): reset it in Coolify, or delete its entry. "
               "A retry claims another one.\n" if claimed_from_pool and fate == "retire" else "")
            + "The buyer has already paid — this needs a hand."
        )
        return {"status": "failed", "code": code, "detail": detail}

    model_note = ((result or {}).get("site_setup") or {}).get("site_model_note")
    if model_note:  # OpenRouter refused the site's own model on this key: translations and the panel agent
        _notify_ceo(f"⚠️ {label} {order.order_id} ({order.client_name}): the site's agent model was "
                    f"refused on the customer's OpenRouter key.\n{model_note}")
    remaining = _free_instance_count()
    if record.get("via") != "connect":  # a connect order's success is in the 09:00 digest (bl_connect/notices.py)
        _notify_ceo(
            f"✅ {label} {order.order_id} provisioned for {order.client_name}.\n"
            f"Profile: {result['profile']} · Site: {site_url} · Agents: {', '.join(order.agents)}\n"
            f"Blank instances left in the pool: {remaining}"
        )
    if remaining <= 2 and not os.environ.get("BL_OPS_RUNNER_SECRET", "").strip():  # else the runner restocks
        _notify_ceo(
            f"⚠️ Only {remaining} blank bl-site-package instance(s) left. Deploy more and add them "
            f"to ~/.hermes/{INSTANCES_FILENAME} before the pool runs dry — an empty pool bounces "
            "paid orders."
        )
    return {"status": "provisioned", "payload": payload, "replay": False}


def _run_provision(order: RentalOrder, site_url: str, panel_password: str):
    """Blocking provisioning call. Returns (error_code, detail, result).

    Runs in a threadpool: provision() does several seconds of synchronous
    network I/O (OpenRouter key + model checks, the site template
    application) and must not block the dashboard's event loop.
    """
    from scripts.bl_site_setup import SiteSetupError
    from scripts.provision_bl_client import DEFAULT_RUNS_PER_WEEK, KeyBudgetError, KeyValidationError, provision

    try:
        result = provision(
            slug=order.slug,
            client_name=order.client_name,
            site_url=site_url,
            panel_password=panel_password,
            openrouter_key=order.openrouter_key,
            agents=order.agents,
            # "local", like the hand-run path. A rented profile's .env carries
            # only that client's site credentials — no Telegram bot token — so
            # a "telegram" delivery target would resolve to nothing and the
            # job report would vanish. CEO visibility comes from _notify_ceo
            # below, which runs in the default profile that does have one.
            deliver="local",
            old_site_url=order.old_site_url,
            questionnaire=order.questionnaire,
            pexels_key=order.pexels_key,
            runs_per_week=order.runs_per_week or DEFAULT_RUNS_PER_WEEK,
            publish_mode=order.publish_mode or "live",
            customer_lang=order.customer_lang or "es",
            topics=order.topics,
        )
    except FileExistsError as exc:
        return "slug_collision", str(exc), None
    except KeyBudgetError as exc:  # the key works; its spending limit or credit does not
        return "openrouter_budget", str(exc), None
    except KeyValidationError as exc:
        return "invalid_api_key", str(exc), None
    except SiteSetupError as exc:
        return exc.code, str(exc), None
    except ValueError as exc:
        return "invalid_order", str(exc), None
    except Exception as exc:
        _log.exception("Rental provisioning crashed for order %s", order.order_id)
        return "internal", f"{type(exc).__name__}: {exc}", None
    return None, "", result
