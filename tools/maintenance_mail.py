"""Customer e-mail from Hermes itself, for Website Maintenance on sites with no notify route (fork-owned).

A bl-site-package site e-mails its owner through its own ``POST /api/site/notify``. A
WordPress site has nothing like it, and a rental job delivers ``local`` only, so the daily
and monthly maintenance e-mails for those sites leave from one SMTP account configured on
Hermes. Everything about that account is read from the **service** environment
(``os.environ``: the Coolify app's env), never from the profile's secret scope: the account
is BigLobster's, not the customer's, and a tenant that edits its own ``.env`` must not be
able to point our mail at another server. Only the recipient is per profile.

==========================  =========================================================
``MAINT_SMTP_HOST``         SMTP server. Unset means "not configured": nothing is sent.
``MAINT_SMTP_PORT``         Default 587.
``MAINT_SMTP_SECURITY``     ``starttls`` (default; ``ssl`` when the port is 465) or ``ssl``.
``MAINT_SMTP_USER``         Login, when the server wants one.
``MAINT_SMTP_PASSWORD``     Its password. Stripped from every child process
                            (``terminal_backends/local_env_policy.py``).
``MAINT_SMTP_FROM``         The BigLobster sender, e.g. ``BigLobster <mantenimiento@…>``.
``OPERATOR_EMAIL``          Optional blind copy of every message, for BigLobster.
==========================  =========================================================

The recipient is the profile's ``MAINT_REPORT_EMAIL`` (:func:`customer_address`): the
customer's report address, written from the order by the provisioner and the connect flow,
and read by every agent that e-mails the customer (Website Maintenance, the Off-Site GEO
Scout). The name predates the second agent; it is kept so no existing profile needs a change.

A connection that fails at once is tried again after a short pause
(:func:`_open_with_retry`); nothing after that point is.

:func:`send` never raises and never puts the password, or a full address, in what it
returns: the result goes into the job's output.
"""

from __future__ import annotations

import html
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from typing import Callable, Mapping, Optional

from hermes_cli import config as hermes_config

DEFAULT_PORT = 587
TIMEOUT = 30
# Pauses before each new try at opening the connection. Short: a customer's page may be waiting.
CONNECT_RETRY_PAUSES = (1, 4)
_EMAIL_RE = re.compile(r"^[^@\s,;<>\"']+@[^@\s,;<>\"'.]+(\.[^@\s,;<>\"'.]+)+$")
_SPACE_RE = re.compile(r"\s+")

SmtpFactory = Callable[..., smtplib.SMTP]


# The customer's report address in a profile's .env, shared by every agent that mails them.
REPORT_EMAIL_KEY = "MAINT_REPORT_EMAIL"


def customer_address() -> str:
    """This profile's report address, read from its secret scope (never ``os.getenv``)."""
    return (hermes_config.get_env_value(REPORT_EMAIL_KEY) or "").strip()


def valid_address(value: Optional[str]) -> bool:
    """One plain address (no display name, no list): what a recipient setting may hold."""
    return bool(value) and bool(_EMAIL_RE.match(value.strip()))


def mask(address: str) -> str:
    """``c***@dominio.es``: enough for the operator to recognise it, not to harvest it."""
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


def settings(environ: Optional[Mapping[str, str]] = None) -> dict:
    """The SMTP account from the service environment (see the module docstring)."""
    env = os.environ if environ is None else environ

    def get(name: str) -> str:
        return (env.get(name) or "").strip()

    port_raw = get("MAINT_SMTP_PORT")
    port = int(port_raw) if port_raw.isdigit() else DEFAULT_PORT
    security = get("MAINT_SMTP_SECURITY").lower() or ("ssl" if port == 465 else "starttls")
    operator = get("OPERATOR_EMAIL")
    return {
        "host": get("MAINT_SMTP_HOST"),
        "port": port,
        "security": security if security in ("ssl", "starttls") else "starttls",
        "user": get("MAINT_SMTP_USER"),
        "password": env.get("MAINT_SMTP_PASSWORD") or "",
        "sender": get("MAINT_SMTP_FROM"),
        "operator": operator if valid_address(operator) else "",
    }


def _header(text: str) -> str:
    """A header value on one line: a site name with a newline must not add headers."""
    return _SPACE_RE.sub(" ", text or "").strip()[:300]


def _message(conf: dict, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = conf["sender"]
    msg["To"] = to
    msg["Subject"] = _header(subject)
    msg["Date"] = formatdate(localtime=False)
    domain = parseaddr(conf["sender"])[1].partition("@")[2] or None
    msg["Message-ID"] = make_msgid(domain=domain)
    # RFC 3834: an automatic message, so autoresponders and vacation replies stay quiet.
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(body, charset="utf-8")
    # Our relay (Brevo) turns a text-only message into HTML-only, drops the text part and adds
    # its tracking pixel, which reads to Gmail as a newsletter: 2026-12-21, every mantenimiento@
    # mail landed in spam with DKIM, SPF and DMARC passing. With both parts it keeps the text.
    msg.add_alternative(_html(body), subtype="html", charset="utf-8")
    return msg


# Matched on escaped text: a quote is "&quot;" / "&#x27;" by then, so it ends the link too.
_URL_RE = re.compile(r"https://(?:(?!&quot;|&#x27;)[^\s<>\"'])+")


def _html(body: str) -> str:
    """The same text as minimal HTML: escaped, line breaks kept, https links clickable."""
    def link(match: re.Match) -> str:
        url = match.group(0)
        trail = url[len(url.rstrip(".,;:)")):]  # "visita https://x.es." keeps its full stop
        url = url[:len(url) - len(trail)]
        return f'<a href="{url}">{url}</a>{trail}'

    lines = [_URL_RE.sub(link, html.escape(line, quote=True)) for line in (body or "").splitlines()]
    return ('<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"></head>'
            '<body style="font-family:Arial,Helvetica,sans-serif;font-size:15px;line-height:1.5">'
            + "<br>\n".join(lines) + "</body></html>\n")


def _clean(error: BaseException, conf: dict) -> str:
    """An error for the report: class and message, without the password or the login."""
    text = f"{type(error).__name__}: {error}"
    for secret in (conf.get("password"), conf.get("user")):
        if secret:
            text = text.replace(secret, "***")
    return _header(text)[:200]


def _open(conf: dict, factory: Optional[SmtpFactory]) -> smtplib.SMTP:
    context = ssl.create_default_context()
    if conf["security"] == "ssl":
        make = factory or smtplib.SMTP_SSL
        return make(conf["host"], conf["port"], timeout=TIMEOUT, context=context)
    smtp = (factory or smtplib.SMTP)(conf["host"], conf["port"], timeout=TIMEOUT)
    smtp.starttls(context=context)
    return smtp


def _open_with_retry(conf: dict, factory: Optional[SmtpFactory]) -> smtplib.SMTP:
    """Open the connection, trying again when it is cut at once.

    2026-12-24: the route to the relay was down for seconds ("No route to host") and that day's
    report was lost. Only this step is retried, before any message is handed over, so a retry can
    never send twice. A timeout is not retried: each one already took ``TIMEOUT`` seconds.
    """
    for pause in CONNECT_RETRY_PAUSES:
        try:
            return _open(conf, factory)
        except TimeoutError:
            raise
        except OSError:  # smtplib's own errors included: they are OSErrors
            time.sleep(pause)
    return _open(conf, factory)


def send(to: Optional[str], subject: str, body: str, *, conf: Optional[dict] = None,
         smtp_factory: Optional[SmtpFactory] = None) -> dict:
    """Send one message (text, with the same text as HTML) to ``to``, blind-copied to ``OPERATOR_EMAIL`` when set.

    Returns ``{"sent", "channel", "to", "operator_copied", "error", "detail"}``; ``error`` is
    one of ``no_recipient``, ``invalid_recipient``, ``smtp_not_configured``, ``smtp_error``
    or None. The blind copy goes in the envelope only, so the customer never sees it.
    """
    conf = settings() if conf is None else conf
    result = {"sent": False, "channel": "smtp", "to": None, "operator_copied": False,
              "error": None, "detail": None}
    to = (to or "").strip()
    if not to:
        return {**result, "error": "no_recipient"}
    if not valid_address(to):
        return {**result, "error": "invalid_recipient"}
    result["to"] = mask(to)
    if not conf.get("host") or not valid_address(parseaddr(conf.get("sender") or "")[1]):
        return {**result, "error": "smtp_not_configured"}
    recipients = [to] + ([conf["operator"]] if conf.get("operator") and conf["operator"] != to else [])
    try:
        msg = _message(conf, to, subject, body)
        with _open_with_retry(conf, smtp_factory) as smtp:
            if conf.get("user"):
                smtp.login(conf["user"], conf.get("password") or "")
            refused = smtp.send_message(msg, to_addrs=recipients)
    except (smtplib.SMTPException, OSError, ValueError) as error:  # OSError covers timeouts and TLS
        return {**result, "error": "smtp_error", "detail": _clean(error, conf)}
    if to in (refused or {}):
        return {**result, "error": "smtp_error", "detail": "the server refused the recipient"}
    return {**result, "sent": True, "operator_copied": len(recipients) > 1 and recipients[1] not in (refused or {})}
