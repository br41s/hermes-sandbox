"""The free-website offer on the connect page: Site Launch, self-serve (fork-owned).

An order link with ``site_launch: true`` (BigLobster's pack of yearly agents that comes with a
website) skips the site step: the customer answers the Site Launch questionnaire
(``scripts/bl_site_setup.py``'s fixed schema), connects OpenRouter, chooses how posts are
published, and the order is provisioned by the rental webhook's own code,
``bl_rental_webhook.provision_order``: a blank bl-site-package instance claimed from the pool,
a generated panel password, ``site-setup`` plus the ordered agents, the instance released and
the CEO pinged on any failure. Nothing here forks that path.

The customer has paid, so it is never silent. The panel address and password are shown on the
last page and e-mailed to the questionnaire's ``notify_email`` (``tools/maintenance_mail``).
An empty pool or a failed provision keeps what the customer gave in the order record (0600,
beside the panel passwords the webhook already keeps there), tells them we finish within 24
business hours, and ``scripts/bl_site_launch_retry.py <order_id>`` finishes it once the cause
is fixed. The customer's own domain is the next step, from the link on the done page and in
the panel e-mail (``domain.py``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import domain, flow
from tools import maintenance_mail

_log = logging.getLogger(__name__)

LABEL = "Connect (Site Launch): order"
RETRY_HINT = "then run scripts/bl_site_launch_retry.py <order_id> in the pod"
SITE_SETUP = "site-setup"

# The questionnaire fields, in the order the page asks them: what ``bl_site_setup`` requires,
# the legal data this page requires on top, then every optional one the schema accepts. A test
# holds this to that schema. The legal three are the page's rule, not the schema's: the site's
# aviso legal must name the holder, the NIF and the address (LSSI art. 10), nothing else fills
# them, and Website Maintenance found them empty on the first self-serve site (2026-12-18). The
# schema stays at three, so an answer set stored before this (a pending retry) still provisions.
LEGAL_FIELDS = ("legal_name", "legal_id", "legal_address")
REQUIRED_FIELDS = ("company_name", "sector", "notify_email", *LEGAL_FIELDS)
OPTIONAL_FIELDS = (
    "legal_email", "biz_phone",
    "logo_url", "whatsapp_number", "biz_type", "biz_street", "biz_city", "biz_postal_code",
    "biz_region", "biz_country", "biz_hours", "biz_price_range", "biz_facebook", "biz_instagram",
    "old_site_url",
)
# Optional, but asked next to the legal data instead of inside the collapsed block.
SHOWN_OPTIONAL = ("legal_email", "biz_phone")
# Addresses this server or an agent will fetch: public hosts only, like the site the
# WordPress path checks (the logo is downloaded here, by ``apply_site_template``).
URL_FIELDS = ("logo_url", "old_site_url")
_MAX_ANSWER = 300


def is_site_launch(order: Optional[dict]) -> bool:
    """Whether a verified order link is for the free website (``site_launch: true``)."""
    return isinstance(order, dict) and order.get("site_launch") is True


def alone(order: dict) -> bool:
    """A Site Launch sold on its own (BigLobster's ``agent-website-launch`` with no add-on): the
    website and ``site-setup``, no other agent. A valid order like any other (plan step 9)."""
    return is_site_launch(order) and not [a for a in order.get("agents") or [] if a != SITE_SETUP]


def agents_for(order: dict) -> list[str]:
    """What ``provision()`` gets: ``site-setup`` first, then the ordered agents."""
    return [SITE_SETUP, *[a for a in order["agents"] if a != SITE_SETUP]]


def check_questionnaire(form: dict[str, str]) -> tuple[dict[str, str], Optional[str]]:
    """``(answers, problem)``: the filled fields, and a fixed code when they cannot be used.

    The schema's own validation decides (``validate_answers``), so the page and the webhook
    accept the same answers; the page is stricter only where it fetches: ``notify_email`` must
    be one plain address, and a logo or old-site address a public https host.
    """
    from scripts.bl_site_setup import SiteSetupError, validate_answers  # health: allow PLC0415 -- the provisioner's modules load only when a link is used, as in flow.unsupported_agents

    answers = {}
    for key in (*REQUIRED_FIELDS, *OPTIONAL_FIELDS):
        value = " ".join(str(form.get(key) or "").split())[:_MAX_ANSWER]
        if value:
            answers[key] = value
    if any(key not in answers for key in REQUIRED_FIELDS):
        return answers, "questionnaire_missing"
    if not maintenance_mail.valid_address(answers["notify_email"]):
        return answers, "questionnaire_email"
    if any(key in answers and not flow.host_is_public(answers[key]) for key in URL_FIELDS):
        return answers, "questionnaire_url"
    try:
        return validate_answers(answers), None
    except SiteSetupError:
        return answers, "questionnaire_invalid"


def _rental_order(order: dict, inputs: dict) -> rental.RentalOrder:
    questionnaire = inputs["questionnaire"]
    return rental.RentalOrder(
        order_id=order["order_id"], slug=order["slug"], client_name=order["client_name"],
        openrouter_key=inputs["openrouter_key"], agents=agents_for(order), questionnaire=questionnaire,
        pexels_key=inputs.get("pexels_key") or None,
        old_site_url=questionnaire.get("old_site_url") or None, runs_per_week=inputs["runs_per_week"],
        publish_mode=inputs["publish_mode"], customer_lang="en" if order.get("lang") == "en" else "es",
    )


async def provision(order: dict, inputs: dict) -> dict[str, Any]:
    """Provision the free website and its agents through the webhook's own path.

    ``inputs``: ``questionnaire``, ``openrouter_key``, ``publish_mode``, ``runs_per_week`` and
    the optional ``pexels_key``. Returns ``provision_order``'s outcome; on a
    failure the inputs are kept in the order record (``pending``) for the retry script, and on
    a first success the panel is e-mailed (``outcome["emailed"]``).
    """
    try:
        rental_order = _rental_order(order, inputs)
    except ValueError as error:  # pydantic's ValidationError is one
        rental._notify_ceo(f"⚠️ {LABEL} {order['order_id']} ({order['client_name']}) could not be built: {error}")
        return {"status": "failed", "code": "invalid_order", "detail": str(error)}
    outcome = await rental.provision_order(
        rental_order, record={"via": "connect", "site_launch": True}, label=LABEL, retry_hint=RETRY_HINT,
        payload_extra={"platform": "bl-site", "site_launch": True, "publish_mode": inputs["publish_mode"],
                       "runs_per_week": inputs["runs_per_week"]})
    if outcome["status"] == "failed":
        await _keep_for_retry(order, inputs, outcome)
    elif outcome["status"] == "provisioned" and not outcome.get("replay"):
        outcome["emailed"] = await asyncio.to_thread(send_panel_email, order, inputs["questionnaire"],
                                                     outcome["payload"])
    return outcome


async def _keep_for_retry(order: dict, inputs: dict, outcome: dict) -> None:
    """Record the failed order with what the customer gave, so it can be finished without them."""
    async with rental._state_lock:
        orders = rental._load_state(rental.ORDERS_FILENAME)
        entry = orders.get(order["order_id"]) or {"status": "failed", "code": outcome["code"],
                                                  "detail": outcome["detail"], "failed_at": int(time.time()),
                                                  "slug": order["slug"], "via": "connect", "site_launch": True}
        if entry.get("status") == "provisioned":
            return
        entry.update(pending=True, connect_order=order, connect_inputs=inputs)
        orders[order["order_id"]] = entry
        rental._save_state(rental.ORDERS_FILENAME, orders)


# ── the e-mail with the panel ───────────────────────────────────────────────

_EMAIL = {
    "es": ("Tu web de BigLobster está lista",
           "Hola, {name}:\n\n"
           "Tu web ya está en marcha: {site}\n\n"
           "Entra en tu panel para verla y cambiar lo que quieras:\n"
           "Panel: {panel}\n"
           "Contraseña: {password}\n\n"
           "Guarda este correo en un lugar seguro. En unos minutos tu agente escribe los textos de las "
           "páginas a partir de tus respuestas{then}.\n\n"
           "{domain}"
           "Un saludo,\nBigLobster\n"),
    "en": ("Your BigLobster website is ready",
           "Hi {name},\n\n"
           "Your website is up and running: {site}\n\n"
           "Sign in to your panel to see it and change anything you like:\n"
           "Panel: {panel}\n"
           "Password: {password}\n\n"
           "Keep this e-mail somewhere safe. In a few minutes your agent writes the text of the pages "
           "from your answers{then}.\n\n"
           "{domain}"
           "Best regards,\nBigLobster\n"),
}
# What follows the page texts in that e-mail: nothing for a website sold on its own.
_THEN = {"es": ", y después tus agentes empiezan a publicar", "en": ", and then your agents start publishing"}
# The link to put the website on the customer's own domain (domain.py).
_DOMAIN = {"es": "¿Quieres tu web en tu propio dominio (tuempresa.es)? Conéctalo aquí:\n{link}\n\n",
           "en": "Want your website on your own domain (yourcompany.com)? Connect it here:\n{link}\n\n"}


def send_panel_email(order: dict, questionnaire: dict, payload: dict) -> Optional[str]:
    """E-mail the panel to ``notify_email``; the masked address when it left, else None (and the
    CEO hears it, so someone sends the password by hand)."""
    lang = "en" if order.get("lang") == "en" else "es"
    subject, body = _EMAIL[lang]
    to = questionnaire.get("notify_email")
    result = maintenance_mail.send(to, subject, body.format(
        name=order["client_name"], site=payload["site_url"], panel=payload["panel_url"],
        password=payload["panel_password"], then="" if alone(order) else _THEN[lang],
        domain=_DOMAIN[lang].format(link=link) if (link := domain.link_for(order["order_id"], lang)) else ""))
    if result["sent"]:
        return result["to"]
    rental._notify_ceo(f"⚠️ {LABEL} {order['order_id']} ({order['client_name']}): the e-mail with the panel "
                       f"password did not leave ({result['error']}: {result.get('detail') or ''}). The customer "
                       f"saw it on the page; send {payload['panel_url']} and its password by hand.")
    return None


# ── finishing a pending order (scripts/bl_site_launch_retry.py) ──────────────

async def retry(order_id: str) -> dict[str, Any]:
    """Provision a pending Site Launch order again from what the customer gave on the page."""
    async with rental._state_lock:
        entry = rental._load_state(rental.ORDERS_FILENAME).get(order_id) or {}
    if entry.get("status") == "provisioned":
        return {"status": "provisioned", "payload": entry.get("result") or {}, "replay": True}
    if not entry.get("pending") or not entry.get("connect_order") or not entry.get("connect_inputs"):
        return {"status": "failed", "code": "not_pending",
                "detail": f"{order_id} is not a pending Site Launch order from the connect page"}
    return await provision(entry["connect_order"], entry["connect_inputs"])
