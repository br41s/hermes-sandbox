"""``geo_scout``: the rented Off-Site GEO Scout's memory and its e-mail to the customer (fork-owned).

Owner's decision, 2026-12-14: "Off-Site GEO Scout needs to deliver to the customer's email."
BigLobster's own scout (``offsite-geo/geo-scout.prompt``, the ``biglobster`` store) keeps its
ledger and exclusion list as files in its workdir and delivers to Telegram. A rental has
neither: its job delivers ``local`` only, and a tenant gets no terminal. So the customer lane
(``offsite-geo/customer-geo-scout.prompt``) keeps everything here, in the profile home, and the
tool, not the prompt, decides what reaches the customer:

* ``context`` — who the customer is (``CUSTOMER_NAME``, ``BL_SITE_URL``, ``CUSTOMER_LANG``), the
  local date (``MAINT_TZ``), what earlier runs already pitched, the platforms still cooling
  down, the operator's exclusion list, and whether this week's brief already went out.
* ``send_brief`` — refuses a target that is excluded, cooling down, already pitched or on the
  customer's own site, and text with letters of another alphabet in it
  (``tools/stray_script.py``); writes the e-mail from the agent's fields under fixed headings in the
  customer's language; sends it from BigLobster's account (``tools/maintenance_mail.py``,
  ``OPERATOR_EMAIL`` blind-copied) to the profile's report address (``MAINT_REPORT_EMAIL``,
  set from the order, never from the prompt); and stamps the send in the history *before*
  sending, as Website Maintenance does, so a retried run never mails the customer twice.

Files, all under ``<profile home>/geo_scout/``: ``ledger.json`` (pitches and communities),
``history.json`` (``customer_emails``) and ``exclusiones.md``, the operator's list, kept by
hand on the customer's request, in the line format BigLobster's own list uses.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from hermes_cli import config as hermes_config
from hermes_constants import get_hermes_home
from tools import maintenance_mail, maintenance_report, stray_script
from tools.registry import tool_error

TOOL = "geo_scout"
STATE_DIR = "geo_scout"
LEDGER_FILE = "ledger.json"
HISTORY_FILE = "history.json"
EXCLUSIONS_FILE = "exclusiones.md"
DEFAULT_TZ = "Europe/Madrid"
# A platform pitched in the last three weeks is off-limits (BigLobster's PLATFORM_COOLDOWN).
COOLDOWN_DAYS = 21
# The "community to join" section: once every four weekly runs, not every e-mail.
COMMUNITY_EVERY_DAYS = 28
LEDGER_KEEP = 200
# Never a target, whatever the operator's list says: Reddit cannot be opened from here to check
# a thread is still open, and these are login-walled, so answer engines cannot read them.
BUILT_IN_EXCLUSIONS = ("reddit.com", "redd.it", "facebook.com", "discord.com", "discord.gg",
                       "slack.com", "t.me", "whatsapp.com")
FIELD_LIMIT = 1500
ASSET_LIMIT = 6000
_EXCLUSION_LINE = re.compile(r"^\s*[-*]\s*([^|]+)\|\s*([^|]+)\|\s*([^|]*)\|?\s*(.*)$")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

OPPORTUNITY_FIELDS = ("query", "why_it_matters", "platform", "url", "last_activity", "account",
                      "how_to_post", "asset", "rules", "why_ai_cites")
COMMUNITY_FIELDS = ("name", "url", "who", "why", "rules", "how_to_join")

# The e-mail's fixed words. The agent writes the content of each section; the headings, the
# greeting and the closing are ours, so no internal note can stand where the owner reads.
TEXTS = {
    "es": {
        "subject": "{name}: dónde conseguir que te mencionen esta semana",
        "subject_nothing": "{name}: esta semana no hay una oportunidad que merezca la pena",
        "intro": ("Hola:\n\nEsta semana hemos encontrado un sitio donde {name} puede ganarse una "
                  "mención en una fuente que los buscadores con IA (ChatGPT, Perplexity, Google) "
                  "leen y citan. Solo hace falta que publiques el texto de abajo."),
        "nothing": ("Hola:\n\nEsta semana no hemos encontrado ningún sitio donde {name} encaje de "
                    "verdad. Preferimos no proponerte nada antes que algo que parezca publicidad: "
                    "una respuesta forzada perjudica más a tu marca de lo que ayuda.\n\n"
                    "Por qué: {reason}\n\nLa semana que viene volvemos a buscar."),
        "query": "QUÉ PREGUNTA LA GENTE", "why": "Por qué importa",
        "where": "DÓNDE RESPONDER", "last": "Última actividad", "account": "Cuenta",
        "how": "CÓMO HACERLO", "asset": "TEXTO PARA PEGAR (revísalo y cámbialo a tu manera)",
        "rules": "LAS NORMAS DE ESE SITIO", "cites": "POR QUÉ FUNCIONA",
        "community": "UNA COMUNIDAD EN LA QUE MERECE LA PENA ESTAR (este mes)",
        "c_who": "Quién está", "c_why": "Por qué cuenta", "c_rules": "Sus normas",
        "c_join": "Cómo entrar", "c_first": "Primera aportación",
        "closing": ("Nada se publica solo: lo publicas tú, cuando quieras y si quieres. Si "
                    "prefieres que no te propongamos algún sitio, responde a este correo y lo "
                    "quitamos de la lista."),
        "signature": "— Off-Site GEO Scout de BigLobster",
    },
    "en": {
        "subject": "{name}: where to get mentioned this week",
        "subject_nothing": "{name}: no opportunity worth taking this week",
        "intro": ("Hi,\n\nThis week we found a place where {name} can earn a mention on a source "
                  "that AI search engines (ChatGPT, Perplexity, Google) read and cite. All you "
                  "need to do is post the text below."),
        "nothing": ("Hi,\n\nThis week we found no place where {name} genuinely fits. We would "
                    "rather suggest nothing than something that reads like an ad: a forced "
                    "answer hurts your brand more than it helps.\n\nWhy: {reason}\n\n"
                    "We will search again next week."),
        "query": "WHAT PEOPLE ARE ASKING", "why": "Why it matters",
        "where": "WHERE TO ANSWER", "last": "Last activity", "account": "Account",
        "how": "HOW TO DO IT", "asset": "TEXT TO PASTE (read it and make it your own)",
        "rules": "THAT SITE'S RULES", "cites": "WHY THIS WORKS",
        "community": "A COMMUNITY WORTH JOINING (this month)",
        "c_who": "Who is there", "c_why": "Why it counts", "c_rules": "Its rules",
        "c_join": "How to join", "c_first": "First contribution",
        "closing": ("Nothing is posted for you: you post it, when and if you want to. If there "
                    "is a site you would rather we never suggest, reply to this e-mail and we "
                    "will take it off the list."),
        "signature": "— BigLobster's Off-Site GEO Scout",
    },
}


class Refusal(ValueError):
    """The brief cannot go out as given; the message says what to change."""


# ── the profile ─────────────────────────────────────────────────────────────

def _env(key: str) -> str:
    """A profile ``.env`` value (the run's secret scope, never ``os.getenv``)."""
    return (hermes_config.get_env_value(key) or "").strip()


def _language() -> str:
    """``en`` or ``es``: the e-mail's language, from ``CUSTOMER_LANG`` (Spanish when unset)."""
    return "en" if _env("CUSTOMER_LANG").lower().startswith("en") else "es"


def _zone() -> tuple[ZoneInfo, str]:
    name = _env("MAINT_TZ") or DEFAULT_TZ
    try:
        return ZoneInfo(name), name
    except (KeyError, ValueError):
        return ZoneInfo(DEFAULT_TZ), DEFAULT_TZ


def _host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    return host.removeprefix("www.")


def _customer() -> dict:
    site_url = _env("BL_SITE_URL")
    return {"name": _env("CUSTOMER_NAME") or _host(site_url) or "tu negocio",
            "site_url": site_url, "site_host": _host(site_url), "language": _language()}


# ── the files in the profile home ───────────────────────────────────────────

def _dir() -> Path:
    return Path(get_hermes_home()) / STATE_DIR


def _read_json(name: str, empty: dict) -> dict:
    path = _dir() / name
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return empty
    except ValueError as error:
        # An unreadable ledger must not read as "nothing pitched yet": every run would repeat.
        raise RuntimeError(f"{path} does not parse; fix or remove it by hand.") from error
    return data if isinstance(data, dict) else empty


def _write_json(name: str, data: dict) -> None:
    path = _dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _ledger() -> dict:
    data = _read_json(LEDGER_FILE, {})
    return {"pitches": list(data.get("pitches") or []), "communities": list(data.get("communities") or [])}


def _exclusions(today: date) -> list[dict]:
    """The operator's list: ``- <site> | excluido|pausa|restringido | <hasta> | <motivo>``.

    The customer lane is stricter than BigLobster's: ``restringido`` blocks outright (the owner
    is not there to judge the alcance), and ``pausa`` holds until its date has passed.
    """
    try:
        text = (_dir() / EXCLUSIONS_FILE).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    rows = []
    for line in text.splitlines():
        match = _EXCLUSION_LINE.match(line)
        if not match:
            continue
        site, status, until, reason = (part.strip() for part in match.groups())
        status = status.lower()
        if status.startswith("pausa") and _ISO_DATE.fullmatch(until) and date.fromisoformat(until) < today:
            continue
        rows.append({"site": site.lower(), "status": status, "until": until, "reason": reason})
    return rows


def _matches(host: str, site: str) -> bool:
    """``site`` (a domain, an address or a name such as "Indie Hackers") names ``host``."""
    site = site.strip().lower()
    site_host = _host(site) if "://" in site else site.removeprefix("www.")
    if not site_host:
        return False
    if "." in site_host:
        return host == site_host or host.endswith("." + site_host)
    return site_host.replace(" ", "") in host.split(".")


def _cooling(pitches: list[dict], today: date) -> list[str]:
    since = (today - timedelta(days=COOLDOWN_DAYS)).isoformat()
    return sorted({p["host"] for p in pitches if p.get("host") and str(p.get("date", "")) >= since})


def _community_due(communities: list[dict], today: date) -> bool:
    since = (today - timedelta(days=COMMUNITY_EVERY_DAYS)).isoformat()
    return not any(str(c.get("date", "")) > since for c in communities)


def _sent_today(history: dict, today: str) -> bool:
    return maintenance_report.stamped(history, "geo_brief", today)


# ── actions ─────────────────────────────────────────────────────────────────

def _local_now() -> tuple[datetime, str]:
    tz, name = _zone()
    return datetime.now(tz), name


def context() -> dict:
    now, tz_name = _local_now()
    today = now.date()
    ledger = _ledger()
    history = _read_json(HISTORY_FILE, {})
    recipient = maintenance_mail.customer_address()
    return {
        "success": True,
        "customer": _customer(),
        "today": today.isoformat(), "weekday": now.strftime("%A"), "timezone": tz_name,
        "already_sent_today": _sent_today(history, today.isoformat()),
        "community_due": _community_due(ledger["communities"], today),
        "already_pitched": ledger["pitches"][-60:],
        "communities_suggested": ledger["communities"][-30:],
        "cooling_down": _cooling(ledger["pitches"], today),
        "exclusions": _exclusions(today),
        "built_in_exclusions": list(BUILT_IN_EXCLUSIONS),
        "recipient": maintenance_mail.mask(recipient) if maintenance_mail.valid_address(recipient) else None,
    }


def _text(args: dict, key: str, limit: int = FIELD_LIMIT) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Refusal(f"'{key}' is required and must be text.")
    value = value.strip()
    if len(value) > limit:
        raise Refusal(f"'{key}' is {len(value)} characters; keep it under {limit}.")
    _check_script(key, value)
    return value


def _check_script(key: str, value: str) -> None:
    """The e-mail is in Spanish or English; only ``asset`` is in the platform's own language."""
    if key == "url":
        return
    found = stray_script.passages(value, _customer()["name"], any_share=key != "asset")
    if found:
        raise Refusal(f"'{key}': {stray_script.refusal(found)}")


def _check_url(url: str, field: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise Refusal(f"'{field}' must be the full http(s) address of the page.")
    return _host(url)


def _excluded(host: str, today: date) -> Optional[str]:
    """Why ``host`` is never a target for this customer, or None."""
    customer_host = _customer()["site_host"]
    if customer_host and _matches(host, customer_host):
        return "that page is on the customer's own site; this agent only finds off-site places"
    for site in BUILT_IN_EXCLUSIONS:
        if _matches(host, site):
            return f"{site} is never a target (it cannot be verified from here, or it is login-walled)"
    for row in _exclusions(today):
        if _matches(host, row["site"]):
            return f"{row['site']} is on the operator's exclusion list ({row['status']})"
    return None


def _target_refusal(host: str, url: str, today: date) -> Optional[str]:
    """Why ``url`` may not be pitched this run, or None."""
    excluded = _excluded(host, today)
    if excluded:
        return excluded
    pitches = _ledger()["pitches"]
    if any(p.get("url") == url for p in pitches):
        return "that exact page was already sent to the customer"
    if host in _cooling(pitches, today):
        return f"{host} was pitched in the last {COOLDOWN_DAYS} days"
    return None


def _opportunity(args: dict, today: date) -> dict:
    fields = {key: _text(args, key, ASSET_LIMIT if key == "asset" else FIELD_LIMIT) for key in OPPORTUNITY_FIELDS}
    host = _check_url(fields["url"], "url")
    reason = _target_refusal(host, fields["url"], today)
    if reason:
        raise Refusal(f"Not sent: {reason}. Pick the next-best candidate that passed validation, "
                      "or send status 'nothing'.")
    return {**fields, "host": host}


def _community(args: dict, ledger: dict, today: date) -> Optional[dict]:
    raw = args.get("community")
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise Refusal("'community' must be an object with name, url, who, why, rules and how_to_join.")
    if not _community_due(ledger["communities"], today):
        raise Refusal("No community section is due this run (context.community_due is false); leave it out.")
    fields = {key: _text(raw, key) for key in COMMUNITY_FIELDS}
    fields["first_contribution"] = (raw.get("first_contribution") or "").strip()[:FIELD_LIMIT]
    _check_script("first_contribution", fields["first_contribution"])
    host = _check_url(fields["url"], "community.url")
    if any(c.get("url") == fields["url"] or c.get("host") == host for c in ledger["communities"]):
        raise Refusal("That community was already suggested to the customer; pick another or leave it out.")
    reason = _excluded(host, today)
    if reason:
        raise Refusal(f"Community not accepted: {reason}.")
    return {**fields, "host": host}


def _section(title: str, body: str) -> str:
    return f"{title}\n{body}"


def _community_text(t: dict, c: dict) -> str:
    lines = [f"{c['name']}: {c['url']}", f"{t['c_who']}: {c['who']}", f"{t['c_why']}: {c['why']}",
             f"{t['c_rules']}: {c['rules']}", f"{t['c_join']}: {c['how_to_join']}"]
    if c.get("first_contribution"):
        lines.append(f"{t['c_first']}: {c['first_contribution']}")
    return _section(t["community"], "\n".join(lines))


def compose(customer: dict, opportunity: Optional[dict], community: Optional[dict],
            reason: str = "") -> tuple[str, str]:
    """``(subject, body)``: plain text, in the customer's language, nothing internal."""
    t = TEXTS[customer["language"]]
    name = customer["name"]
    if opportunity is None:
        parts = [t["nothing"].format(name=name, reason=reason)]
        subject = t["subject_nothing"].format(name=name)
    else:
        o = opportunity
        parts = [
            t["intro"].format(name=name),
            _section(t["query"], f"{o['query']}\n{t['why']}: {o['why_it_matters']}"),
            _section(t["where"], f"{o['platform']}: {o['url']}\n{t['last']}: {o['last_activity']}\n"
                                 f"{t['account']}: {o['account']}"),
            _section(t["how"], o["how_to_post"]),
            _section(t["asset"], f"-----\n{o['asset']}\n-----"),
            _section(t["rules"], o["rules"]),
            _section(t["cites"], o["why_ai_cites"]),
        ]
        subject = t["subject"].format(name=name)
    if community:
        parts.append(_community_text(t, community))
    parts += [t["closing"], t["signature"]]
    return subject, "\n\n".join(parts) + "\n"


def _record(ledger: dict, today: str, opportunity: Optional[dict], community: Optional[dict], query: str) -> None:
    pitch = ({"date": today, "platform": opportunity["platform"], "host": opportunity["host"],
              "url": opportunity["url"], "query": opportunity["query"]} if opportunity else
             {"date": today, "platform": "-", "host": "", "url": "-", "query": query})
    ledger["pitches"] = (ledger["pitches"] + [pitch])[-LEDGER_KEEP:]
    if community:
        ledger["communities"] = (ledger["communities"] + [
            {"date": today, "name": community["name"], "host": community["host"], "url": community["url"]}
        ])[-LEDGER_KEEP:]
    _write_json(LEDGER_FILE, ledger)


def send_brief(args: dict) -> dict:
    now, _tz = _local_now()
    today = now.date()
    history = _read_json(HISTORY_FILE, {})
    if _sent_today(history, today.isoformat()):
        return {"success": True, "sent": False, "already_sent_today": True,
                "note": "This week's brief already went to the customer today; do not send another."}
    status = args.get("status")
    if status not in ("opportunity", "nothing"):
        raise Refusal("'status' must be 'opportunity' or 'nothing'.")
    ledger = _ledger()
    opportunity = _opportunity(args, today) if status == "opportunity" else None
    reason = _text(args, "reason") if status == "nothing" else ""
    community = _community(args, ledger, today)
    customer = _customer()
    subject, body = compose(customer, opportunity, community, reason)
    recipient = maintenance_mail.customer_address()

    def send(mail_subject: str, mail_body: str, _operator_copy: bool) -> dict:
        return maintenance_mail.send(recipient, mail_subject, mail_body)

    result = maintenance_report.send_once(history, "geo_brief", today.isoformat(), (subject, body), True,
                                          send, lambda: _write_json(HISTORY_FILE, history))
    if result.get("error") not in maintenance_report.NOT_ATTEMPTED:
        _record(ledger, today.isoformat(), opportunity, community, (args.get("query") or "-").strip()[:300])
    return {"success": True, "sent": bool(result.get("sent")), "to": result.get("to"),
            "error": result.get("error"), "detail": result.get("detail"), "subject": subject,
            "operator_copied": result.get("operator_copied", False)}


# ── the tool ────────────────────────────────────────────────────────────────

GEO_SCOUT_SCHEMA = {
    "name": TOOL,
    "description": (
        "The rented Off-Site GEO Scout's memory and its e-mail to the customer. "
        "action='context' (call it first): the customer (name, site, language for the e-mail), "
        "today's local date, 'already_sent_today', 'community_due', what earlier runs pitched, "
        "the platforms 'cooling_down', the operator's 'exclusions' and 'built_in_exclusions'. "
        "action='send_brief' ends the run: status 'opportunity' with query, why_it_matters, "
        "platform, url, last_activity, account, how_to_post, asset, rules and why_ai_cites; or "
        "status 'nothing' with reason. Add 'community' only when community_due is true. The tool "
        "refuses an excluded, cooling-down, repeated or own-site target, writes the e-mail under "
        "fixed headings, sends it to the customer's report address (never one you give) and records "
        "the run. Call it once per run."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["context", "send_brief"]},
            "status": {"type": "string", "enum": ["opportunity", "nothing"]},
            "query": {"type": "string", "description": "The question people ask, in the customer's language."},
            "why_it_matters": {"type": "string", "description": "One plain sentence: why answering it earns citations."},
            "platform": {"type": "string", "description": "The site's name, e.g. 'Foro de WordReference'."},
            "url": {"type": "string", "description": "The exact thread or page you OPENED and confirmed open."},
            "last_activity": {"type": "string", "description": "The thread's last activity date, as read on the page."},
            "account": {"type": "string", "description": "Which account the owner needs, and how to create it if needed."},
            "how_to_post": {"type": "string", "description": "Numbered plain steps a non-technical owner can follow."},
            "asset": {"type": "string", "description": "The full text to paste, in the language of that site."},
            "rules": {"type": "string", "description": "The site's self-promotion rule and how this text respects it."},
            "why_ai_cites": {"type": "string", "description": "One plain sentence the owner can learn from."},
            "reason": {"type": "string", "description": "For status 'nothing': one plain sentence on why."},
            "community": {
                "type": "object",
                "description": "Only when community_due: name, url, who, why, rules, how_to_join, first_contribution.",
                "properties": {key: {"type": "string"} for key in COMMUNITY_FIELDS + ("first_contribution",)},
            },
        },
        "required": ["action"],
    },
}


def geo_scout(args: dict) -> str:
    action = args.get("action")
    try:
        if action == "context":
            return json.dumps(context(), ensure_ascii=False)
        if action == "send_brief":
            return json.dumps(send_brief(args), ensure_ascii=False)
        return tool_error("action must be 'context' or 'send_brief'.")
    except Refusal as refusal:
        return tool_error(str(refusal))
    except RuntimeError as error:
        return tool_error(f"{error} Do not retry; report it.")


def register(ctx) -> None:
    """Add this tool to Hermes. Called by the bundled `bl_site` plugin (plugins/bl_site/)."""
    ctx.register_tool(name=TOOL, toolset=TOOL, schema=GEO_SCOUT_SCHEMA,
                      handler=lambda args, **kw: geo_scout(args))
