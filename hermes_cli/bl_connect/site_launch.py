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
beside the panel passwords the webhook already keeps there) and ``pending.py`` retries it every
30 minutes for 48 hours, then has it refunded; ``scripts/bl_site_launch_retry.py <order_id>``
retries it at once. The customer's own domain is the next step, from the link on the done page and in
the panel e-mail (``domain.py``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import domain, flow, guides, password, pending, service_plan
from tools import maintenance_mail
from tools.site_adapters.writing_pace import clean_topics

_log = logging.getLogger(__name__)

LABEL = "Connect (Site Launch): order"
RETRY_HINT = "the connect page retries the order by itself (bl_connect/pending.py)"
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
    "old_site_url", "default_language", "site_languages", "site_style",
)
# The site's languages, asked on a screen of their own right after the sector: the main one
# (a radio) and the others (one checkbox each, ``lang_<code>``), sent to the first-run /setup
# (``bl_site_setup.site_languages``). Not asking meant every site came out in Spanish, and a
# customer who wanted German first had no way to say so (Smart Servicios, 2026-12-21).
LANGUAGE_FIELDS = ("default_language", "site_languages")
LANGUAGES = ("es", "de", "en", "fr")
# The site's look, on the screen after the languages, each with a preview
# (``hermes_cli/assets/bl_connect/estilos/<style>.webp``, the reference content rendered in that style).
SITE_STYLES = ("calida", "clasico", "editorial", "studio", "despacho")
# Optional, but asked next to the legal data instead of inside the collapsed block.
SHOWN_OPTIONAL = ("legal_email", "biz_phone")
# Addresses this server or an agent will fetch: public hosts only, like the site the
# WordPress path checks (the logo is downloaded here, by ``apply_site_template``).
URL_FIELDS = ("logo_url", "old_site_url")
_MAX_ANSWER = 300

# The questionnaire one question per screen (the connect page, Typeform's way): screen 0 is the
# welcome, then each required field and each shown optional one on a screen of its own, then the
# rest of the optional ones together. Every field is on exactly one screen (a test holds this).
SCREENS: tuple[tuple[str, ...], ...] = (
    (), ("company_name",), ("sector",), LANGUAGE_FIELDS, ("site_style",),
    *((key,) for key in (*REQUIRED_FIELDS, *SHOWN_OPTIONAL) if key not in ("company_name", "sector")),
    tuple(key for key in OPTIONAL_FIELDS
          if key not in SHOWN_OPTIONAL and key not in LANGUAGE_FIELDS and key != "site_style"),
)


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


def _with_languages(form: dict[str, str]) -> dict[str, str]:
    """A form that carries the language screen (``default_language``) with its checkboxes
    (``lang_es``…) folded into ``site_languages``: the other languages, in a fixed order.

    Stored answers already carry ``site_languages`` and no checkbox, so they pass through: folding
    them again at the final check would empty the list (auditor, PR 710)."""
    if "default_language" not in form or "site_languages" in form:
        return form
    default = str(form.get("default_language") or "").strip().lower()
    others = ",".join(c for c in LANGUAGES if c != default and form.get(f"lang_{c}"))
    return {**form, "site_languages": others}


def _clean(form: dict[str, str], keys) -> dict[str, str]:
    form = _with_languages(form)
    answers = {}
    for key in keys:
        value = " ".join(str(form.get(key) or "").split())[:_MAX_ANSWER]
        if value:
            answers[key] = value
    return answers


def _tidy(answers: dict[str, str], complete: bool) -> tuple[dict[str, str], Optional[str]]:
    """The answers in the form the site needs, and the code of the first one that has none."""
    from scripts.bl_site_answers import tidy  # health: allow PLC0415 -- as in check_questionnaire

    answers, problems = tidy(answers, complete)
    return answers, next(iter(problems.values()), None)


def _old_site_opens(url: str) -> bool:
    """Whether the customer's current site answers. Site Launch writes their pages from it, so a
    wrong address is asked again now. A site that refuses us (403, 503) exists, and passes."""
    found = flow.public_fetch(url)
    return found is not None and found[0] not in (404, 410)


def check_screen(screen: int, form: dict[str, str]) -> tuple[dict[str, str], Optional[str]]:
    """``(answers, problem)`` for one screen of ``SCREENS``: its filled fields, and a fixed code
    when it cannot move on (``q_required``, or the same e-mail and address codes as the whole
    questionnaire). The schema's own check still runs once, on the last screen."""
    keys = SCREENS[screen]
    answers, untidy = _tidy(_clean(form, keys), complete=False)
    if any(key in REQUIRED_FIELDS and key not in answers for key in keys):
        return answers, "q_required"
    if "notify_email" in answers and not maintenance_mail.valid_address(answers["notify_email"]):
        return answers, "questionnaire_email"
    if any(key in answers and not flow.host_is_public(answers[key]) for key in URL_FIELDS if key in keys):
        return answers, "questionnaire_url"
    if "site_style" in keys and answers.get("site_style", "calida") not in SITE_STYLES:
        return answers, "questionnaire_invalid"
    if "default_language" in keys and answers.get("default_language", "es") not in LANGUAGES:
        return answers, "questionnaire_invalid"
    return answers, untidy


def screen_for(problem: str, answers: dict[str, str]) -> int:
    """The screen to show for a problem the whole questionnaire found: the first required field
    left empty, the e-mail, or the field the schema refused (the sector, else the optional ones)."""
    from scripts.bl_site_setup import SECTORS  # health: allow PLC0415 -- as in check_questionnaire

    def screen_of(key: str) -> int:
        return next(i for i, keys in enumerate(SCREENS) if key in keys)

    if problem == "questionnaire_missing":
        return screen_of(next((k for k in REQUIRED_FIELDS if k not in answers), REQUIRED_FIELDS[0]))
    if problem == "questionnaire_email":
        return screen_of("notify_email")
    if problem == "questionnaire_legal_id":
        return screen_of("legal_id")
    if problem == "questionnaire_phone":
        return screen_of("biz_phone")
    if problem == "questionnaire_invalid" and answers.get("sector") not in SECTORS:
        return screen_of("sector")
    if problem == "questionnaire_invalid" and (
            answers.get("default_language", "es") not in LANGUAGES
            or any(c not in LANGUAGES for c in (answers.get("site_languages") or "es").split(","))):
        return screen_of("default_language")
    if problem == "questionnaire_invalid" and answers.get("site_style", "calida") not in SITE_STYLES:
        return screen_of("site_style")
    return len(SCREENS) - 1


def check_questionnaire(form: dict[str, str]) -> tuple[dict[str, str], Optional[str]]:
    """``(answers, problem)``: the filled fields, and a fixed code when they cannot be used.

    The schema's own validation decides (``validate_answers``), so the page and the webhook
    accept the same answers; the page is stricter only where it fetches: ``notify_email`` must
    be one plain address, and a logo or old-site address a public https host.
    """
    from scripts.bl_site_setup import SiteSetupError, validate_answers  # health: allow PLC0415 -- the provisioner's modules load only when a link is used, as in flow.unsupported_agents

    answers, untidy = _tidy(_clean(form, (*REQUIRED_FIELDS, *OPTIONAL_FIELDS)), complete=True)
    if any(key not in answers for key in REQUIRED_FIELDS):
        return answers, "questionnaire_missing"
    if not maintenance_mail.valid_address(answers["notify_email"]):
        return answers, "questionnaire_email"
    if any(key in answers and not flow.host_is_public(answers[key]) for key in URL_FIELDS):
        return answers, "questionnaire_url"
    if untidy:
        return answers, untidy
    try:
        answers = validate_answers(answers)
    except SiteSetupError:
        return answers, "questionnaire_invalid"
    if "old_site_url" in answers and not _old_site_opens(answers["old_site_url"]):
        return answers, "questionnaire_old_site"
    return answers, None


def _rental_order(order: dict, inputs: dict) -> rental.RentalOrder:
    questionnaire = inputs["questionnaire"]
    return rental.RentalOrder(
        order_id=order["order_id"], slug=order["slug"], client_name=order["client_name"],
        openrouter_key=inputs["openrouter_key"], agents=agents_for(order), questionnaire=questionnaire,
        old_site_url=questionnaire.get("old_site_url") or None, runs_per_week=inputs["runs_per_week"],
        publish_mode=inputs["publish_mode"], customer_lang="en" if order.get("lang") == "en" else "es",
        topics=clean_topics(inputs.get("topics")) or None,
        panel_password=inputs.get("panel_password") or None,  # the customer's own, from the first step
    )


async def provision(order: dict, inputs: dict, quiet: bool = False) -> dict[str, Any]:
    """Provision the free website and its agents through the webhook's own path.

    ``inputs``: ``questionnaire``, ``openrouter_key``, ``publish_mode``, ``runs_per_week`` and the
    ``panel_password`` the customer chose on the first step (absent in a session started before
    that step existed: the webhook then generates one, shown on the done page and e-mailed).
    Returns ``provision_order``'s outcome. A failure keeps the inputs in the order record for
    ``pending``'s automatic retries, and the CEO hears of it once, on the first (``quiet``: a
    retry, which never tells); a first success e-mails the panel (``outcome["emailed"]``).
    """
    try:
        rental_order = _rental_order(order, inputs)
    except ValueError as error:  # pydantic's ValidationError is one
        outcome: dict[str, Any] = {"status": "failed", "code": "invalid_order", "detail": str(error)}
    else:
        async with rental._state_lock:  # provision_order rewrites the record: pending's clock goes with it
            prior = rental._load_state(rental.ORDERS_FILENAME).get(order["order_id"]) or {}
        carried = {key: prior[key] for key in ("pending_since", "attempts", "last_try_at") if key in prior}
        outcome = await rental.provision_order(
            rental_order, record={"via": "connect", "site_launch": True, **carried}, label=LABEL, retry_hint=RETRY_HINT,
            payload_extra={"platform": "bl-site", "site_launch": True, "publish_mode": inputs["publish_mode"],
                           "runs_per_week": inputs["runs_per_week"],
                           "password_chosen": bool(inputs.get("panel_password"))},
            quiet_failures=True)
    if outcome["status"] == "failed":
        first = await pending.keep(order, inputs, outcome["code"], outcome["detail"])
        if first and not quiet:
            pending.first_failure(order, outcome["code"], outcome["detail"], "(Site Launch)")
    elif outcome["status"] == "provisioned" and not outcome.get("replay"):
        outcome["emailed"] = await asyncio.to_thread(send_panel_email, order, inputs["questionnaire"],
                                                     outcome["payload"], bool(inputs.get("panel_password")))
        # «Mi servicio» in the panel: what was contracted. Logged, never fatal.
        problem = await asyncio.to_thread(service_plan.push, order, outcome["payload"])
        if problem:
            _log.warning("%s %s: service_plan not written: %s", LABEL, order["order_id"], problem)
    return outcome


# ── the e-mail with the panel ───────────────────────────────────────────────

_EMAIL = {
    "es": ("Tu web de BigLobster está lista",
           "Hola, {name}:\n\n"
           "Tu web ya está en marcha: {site}\n\n"
           "Entra en tu panel para verla y cambiar lo que quieras:\n"
           "Panel: {panel}\n"
           "{password}\n"
           "En unos minutos tu agente escribe los textos de las "
           "páginas a partir de tus respuestas{then}.\n\n"
           "Guía de uso de tu web y su panel (PDF):\n{guide}\n\n"
           "{domain}"
           "Un saludo,\nBigLobster\n"),
    "en": ("Your BigLobster website is ready",
           "Hi {name},\n\n"
           "Your website is up and running: {site}\n\n"
           "Sign in to your panel to see it and change anything you like:\n"
           "Panel: {panel}\n"
           "{password}\n"
           "In a few minutes your agent writes the text of the pages "
           "from your answers{then}.\n\n"
           "User guide for your website and its panel (PDF):\n{guide}\n\n"
           "{domain}"
           "Best regards,\nBigLobster\n"),
}
# The password line. The customer chose it on the first step, so it is never in the e-mail: a
# password next to a login link to a brand-new address sent every one to spam (2026-12-21). Only a
# session started before that step existed still gets a generated one, sent as before.
_PASSWORD = {"es": ("Entra con la contraseña que elegiste al empezar. Si la olvidas, responde a este "
                    "correo y te ayudamos.\n"),
             "en": "Sign in with the password you chose at the start. If you forget it, reply to this e-mail.\n"}
# With the password page's link (password.py): a forgotten one is replaced from it, no human needed.
_PASSWORD_LINK = {"es": "Entra con la contraseña que elegiste al empezar. Si la olvidas, crea una nueva aquí:\n{link}\n",
                  "en": "Sign in with the password you chose at the start. If you forget it, create a new one here:\n{link}\n"}
_PASSWORD_SENT = {"es": "Contraseña: {password}\nGuarda este correo en un lugar seguro.\n",
                  "en": "Password: {password}\nKeep this e-mail somewhere safe.\n"}
# What follows the page texts in that e-mail: nothing for a website sold on its own.
_THEN = {"es": ", y después tus agentes empiezan a publicar", "en": ", and then your agents start publishing"}
# The link to put the website on the customer's own domain (domain.py).
_DOMAIN = {"es": "¿Quieres tu web en tu propio dominio (tuempresa.es)? Conéctalo aquí:\n{link}\n\n",
           "en": "Want your website on your own domain (yourcompany.com)? Connect it here:\n{link}\n\n"}


def send_panel_email(order: dict, questionnaire: dict, payload: dict, chosen: bool = False) -> Optional[str]:
    """E-mail the panel to ``notify_email``; the masked address when it left, else None (and the
    CEO hears it). ``chosen``: the customer chose the password, so the e-mail does not carry it."""
    lang = "en" if order.get("lang") == "en" else "es"
    subject, body = _EMAIL[lang]
    to = questionnaire.get("notify_email")
    if chosen:
        reset = password.link_for(order["order_id"], lang)
        password_line = _PASSWORD_LINK[lang].format(link=reset) if reset else _PASSWORD[lang]
    else:
        password_line = _PASSWORD_SENT[lang].format(password=payload["panel_password"])
    result = maintenance_mail.send(to, subject, body.format(
        name=order["client_name"], site=payload["site_url"], panel=payload["panel_url"],
        password=password_line,
        guide=guides.user_guide_url(lang), then="" if alone(order) else _THEN[lang],
        domain=_DOMAIN[lang].format(link=link) if (link := domain.link_for(order["order_id"], lang)) else ""))
    if result["sent"]:
        return result["to"]
    rental._notify_ceo(f"⚠️ {LABEL} {order['order_id']} ({order['client_name']}): the e-mail with the panel "
                       f"did not leave ({result['error']}: {result.get('detail') or ''}). The customer saw the "
                       f"panel on the page; send {payload['panel_url']} by hand"
                       + ("." if chosen else " with its password."))
    return None


# ── finishing a pending order at once (scripts/bl_site_launch_retry.py) ─────

async def retry(order_id: str) -> dict[str, Any]:
    """Retry a pending order now instead of at the sweep's next round (``pending.retry``)."""
    return await pending.retry(order_id)
