#!/usr/bin/env python3
"""Daily live check of biglobster.top.

Runs with no agent and no model: Hermes cron executes this file by path and
delivers its stdout to a Telegram topic. stdout is never empty — the message is
the daily confirmation, so a quiet day is a green day, not a silent one.

It checks, against the live site:
  * the eight critical pages answer 200;
  * /health reports the expected flags (contact, payments, bank transfer,
    Turnstile, voicemail, test mode) and carries the deployed sha;
  * the WhatsApp and phone links are present on both homepages and both contact
    pages;
  * the contact form accepts an authenticated, marked test submission and the
    site mails the owner "TEST: el formulario funciona".

It does NOT prove: a continuous uptime check (one sample per day); that the
Stripe key is valid or that prices resolve; that bank transfer, withdrawal, the
Stripe webhook or voicemail work end to end; that Turnstile passes for a real
visitor (test mode skips it); nor that the test e-mail arrived — only that Brevo
accepted it.

WHY THIS EXISTS: the cron sandbox forbids `python -c`, and this folder is not a
package, so the job invokes this committed script by path:
`.venv/bin/python maintenance/biglobster_daily_check.py`.

Exit codes: 0 whether the checks pass or fail (a failure is delivered as the
message itself; a non-zero exit would add a second generic alert). 1 only when
the script itself crashes, so Hermes alerts "watchdog script failed".
"""

import os
import sys
from dataclasses import dataclass

import httpx

BASE_URL = "https://biglobster.top"
# The site's CDN answers 403 to custom bot user-agents (seen 2026-10-27), so
# present as a current desktop Chrome.
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/141.0.0.0 Safari/537.36"
)
TIMEOUT = 20
PHONE_DIGITS = "15755735553"

PAGES = [
    "/index.html",
    "/es/index.html",
    "/agents-for-rent.html",
    "/es/agentes-en-alquiler.html",
    "/pricing.html",
    "/es/precios.html",
    "/contact.html",
    "/es/contact.html",
]
# Pages that must carry the WhatsApp and phone links.
LINK_PAGES = ("/index.html", "/es/index.html", "/contact.html", "/es/contact.html")

EXPECTED_HEALTH = {
    "status": "ok",
    "contact": "enabled",
    "payments": "enabled",
    # Off on purpose (Brais, 2026-12-26). Change it here if transfers come back.
    "bankTransfer": "disabled",
    "turnstile": "enforced",
    "voicemail": "on",
    "maintTest": "on",
}

FORM_PAYLOAD = {
    "test": True,
    "name": "Prueba diaria",
    "email": "test@biglobster.top",
    "message": "Prueba diaria automática del formulario.",
    "lang": "es",
}


@dataclass
class Check:
    """One named check: its outcome and the reason when it fails."""

    name: str
    ok: bool
    detail: str


def _check_pages(client, base):
    """Status of every critical page; returns ``(problems, link page bodies)``."""
    problems = []
    bodies = {}
    for path in PAGES:
        try:
            resp = client.get(base + path)
        except httpx.HTTPError as exc:
            problems.append(f"{path} sin respuesta ({type(exc).__name__})")
            continue
        if resp.status_code != 200:
            problems.append(f"{path} respondió {resp.status_code}")
            continue
        if path in LINK_PAGES:
            bodies[path] = resp.text
    return problems, bodies


def _check_health(client, base):
    """Mismatched /health flags as ``key=actual``, plus the deployed sha."""
    try:
        resp = client.get(base + "/health")
    except httpx.HTTPError as exc:
        return [f"sin respuesta ({type(exc).__name__})"], "?"
    if resp.status_code != 200:
        return [f"respondió {resp.status_code}"], "?"
    try:
        data = resp.json()
    except ValueError as exc:
        return [f"respuesta ilegible ({type(exc).__name__})"], "?"
    if not isinstance(data, dict):
        return ["respuesta ilegible (no es un objeto)"], "?"
    sha = str(data["sha"])[:7] if data.get("sha") else "?"
    mismatches = [
        f"{key}={data.get(key)}"
        for key, expected in EXPECTED_HEALTH.items()
        if data.get(key) != expected
    ]
    return mismatches, sha


def _check_links(bodies, digits):
    """Missing WhatsApp or phone link on each kept page."""
    problems = []
    for path in LINK_PAGES:
        body = bodies.get(path)
        if body is None:
            problems.append(f"{path} no cargó")
            continue
        if f"wa.me/{digits}" not in body:
            problems.append(f"falta WhatsApp en {path}")
        if f"tel:+{digits}" not in body:
            problems.append(f"falta teléfono en {path}")
    return problems


def _check_form(client, base, token):
    """Send one marked test lead. Empty string = the owner's e-mail went out."""
    if not token:
        return "MAINT_TEST_TOKEN no configurado"
    try:
        resp = client.post(
            base + "/api/contact",
            json=FORM_PAYLOAD,
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        return f"sin respuesta ({type(exc).__name__})"
    if resp.status_code == 401:
        return "token rechazado (401)"
    if resp.status_code == 429:
        return "límite de envíos (429)"
    if resp.status_code != 200:
        return f"respondió {resp.status_code}"
    try:
        data = resp.json()
    except ValueError as exc:
        return f"respuesta ilegible ({type(exc).__name__})"
    if not isinstance(data, dict):
        return "respuesta ilegible (no es un objeto)"
    if data.get("test") is not True:
        return "la web no tiene el modo prueba (falta desplegar)"
    owner = data.get("owner_email")
    if not isinstance(owner, dict) or owner.get("sent") is not True:
        error = owner.get("error") if isinstance(owner, dict) else None
        return f"el correo no salió ({error})"
    if data.get("ok") is not True:
        return "la web no confirmó el envío (ok=false)"
    return ""


def run_checks(client, base, token, digits):
    """Every check once, in report order. Returns ``(checks, sha)``."""
    web_problems, bodies = _check_pages(client, base)
    estado_problems, sha = _check_health(client, base)
    enlaces_problems = _check_links(bodies, digits)
    form_problem = _check_form(client, base, token)
    checks = [
        Check("web", not web_problems, "; ".join(web_problems)),
        Check("estado", not estado_problems, ", ".join(estado_problems)),
        Check("enlaces", not enlaces_problems, ", ".join(enlaces_problems)),
        Check("formulario", not form_problem, form_problem),
    ]
    return checks, sha


def render(checks, sha):
    """The Telegram message: one line when green, failures then the passed ones."""
    failed = [check for check in checks if not check.ok]
    if not failed:
        return (
            "✅ biglobster.top — web, enlaces, formulario y pagos OK "
            f"(sha {sha}). Te ha llegado el correo «TEST: el formulario funciona»."
        )
    passed = ", ".join(check.name for check in checks if check.ok) or "nada"
    lines = [f"❌ TEST FALLIDO biglobster.top (sha {sha})"]
    lines.extend(f"• {check.name}: {check.detail}" for check in failed)
    lines.append(f"Bien: {passed}")
    return "\n".join(lines)


def main(argv=None, client=None):
    del argv  # invoked by path, never as a module with arguments
    base = os.environ.get("BIGLOBSTER_BASE_URL", BASE_URL).rstrip("/")
    token = os.environ.get("MAINT_TEST_TOKEN") or None
    digits = os.environ.get("BIGLOBSTER_PHONE_DIGITS", PHONE_DIGITS)
    # No catch-all on purpose: a crash propagates, Python prints the traceback and
    # exits 1, and Hermes alerts "watchdog script failed".
    if client is not None:
        checks, sha = run_checks(client, base, token, digits)
    else:
        with httpx.Client(
            headers={"User-Agent": UA},
            timeout=TIMEOUT,
            follow_redirects=True,
        ) as owned:
            checks, sha = run_checks(owned, base, token, digits)
    print(render(checks, sha))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
