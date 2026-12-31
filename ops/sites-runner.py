#!/usr/bin/env python3
"""Root-only host runner: creates the blank bl-site-package instances Hermes asks for, and puts a
customer's own domain on one.

Why it exists: a Coolify token can delete every app on the server, Hermes included, and anything
in Hermes's service env can be read by a default-profile agent with a terminal. So the token lives
here, on the host, readable by root only, and Hermes never holds it (D3 of the Site Launch plan;
``hermes_cli/bl_site_ops.py`` is the other half).

Every 5 minutes (root's crontab, see ``ops/README.md``) it asks Hermes what to do
(``POST /api/bl/ops/pending``), does it on Coolify, and reports back (``POST /api/bl/ops/result``),
both signed with ``BL_OPS_RUNNER_SECRET``. ``create_instance`` is exactly the hand recipe of
2026-12-15: an app from ``br41s/bl-site-package`` through the GitHub App, auto-deploy off, a
persistent ``/app/data``, ``TRUST_PROXY_HOPS=1``, the fleet's ``RENTAL_AUTOMATION_KEY`` and the shared
Turnstile widget's keys (the secrets read from the Hermes container, never from argv or a file), deploy, then wait until the site answers
``/api/setup/status`` with ``configured: false``. A failure is reported with the app's uuid and the
app is left in place for a look: nothing is deleted unless Hermes asks for exactly that.

``add_domain`` (the customer-domain step, ``hermes_cli/bl_connect/domain.py``) finds the one app that
serves the task's pool address, adds the customer's domain (and ``www.``, redirected to it) to that
app's domains without removing any, and restarts it so Traefik picks the new names up and asks
Let's Encrypt for the certificate. ``set_turnstile`` gives such an app the keys of the Turnstile
widget that lists its domain (only when the shared widget is full) and restarts it. Hermes checks
the result itself (HTTPS on the domain answering as this instance) before it switches anything.

``redeploy_app`` (``hermes_cli/bl_site_ops.py`` ``redeploy_sweep``) redeploys a FREE pool instance
once a bl-site-package release passed on the reference: it checks that ``main`` still carries the
version Hermes named, deploys, waits for Coolify's deployment to finish and for the site to answer
blank again. It refuses any app that serves more than its pool address, or that does not answer
blank before the deploy: a customer's site, and the reference itself, follow the release by hand.

``create_chat_inbox`` (the Chat Assistant, ``hermes_cli/bl_connect/chat.py``) makes the customer's
Chatwoot account, its Agent Bot and its website inbox (see ``create_chat_inbox``). It holds
Chatwoot's platform-app token, which reaches every customer account, so that token lives here too.

The phone receptionist (``hermes_cli/bl_connect/voice.py``): ``create_phone_inbox`` makes a
receptionist-only customer's Chatwoot account with only the «Teléfono» inbox; ``create_voice_flow``,
``set_voice_number`` and ``check_voice_test`` run ``dograh_voice.py`` (copied next to this file) inside
Dograh's container with the task on stdin: the customer's OpenRouter key and the receptionist's
webhook secret never touch argv, a file or this log. ``DOGRAH_TEMPLATE_WORKFLOW_ID=`` in the config
names the template flow (optional: ``DOGRAH_TELEPHONY_CONFIG_ID=``, default 2; ``DOGRAH_CONTAINER=``).
``set_voice_number`` first gives the customer a Twilio SIP user of their own with E3's
``/opt/voz/sip_clientes.py`` (``VOZ_SIP_CLIENTES=`` to move it), and routes that user, never the
customer's public digits, to their flow; the user and its password go back to Hermes in the report.

The customer's own WhatsApp number (``hermes_cli/bl_connect/whatsapp.py``): ``connect_whatsapp`` puts it
in their Chatwoot account and, with the receptionist, points its calls at the voice Asterisk
(``VOZ_TLS_HOST=``, the name Meta dials; without it only the messages are connected). The customer's
Meta token goes to Meta and to their Chatwoot inbox, never to argv, a file or this log.

A customer who cancelled (``hermes_cli/bl_offboarding.py``): ``switch_voice`` turns their
receptionist's line off, or on again. ``delete_site``, ``delete_chat_account`` and ``delete_voice``
delete what they left on this server, each only after the owner pressed the button on ``/bajas``.
This script cannot check that button, so it checks what it can: the app must be a bl-site-package
one on a pool address with the very uuid Hermes recorded, never the reference; the Chatwoot account
and the flow must carry the order's id; and no more than ``DELETIONS_PER_DAY`` of each kind go in a
day, so a mistake or an intruder in Hermes cannot empty the fleet. ``DELETIONS`` lists them all.

Config: ``/etc/bl-sites-runner.env`` (root, 0600) with ``BL_OPS_RUNNER_SECRET=`` and
``COOLIFY_TOKEN=``, the SMTP relay ``RELAY_SMTP_HOST/PORT/USER/PASS/FROM=`` (all five or none; set on
every new site, and on older ones with ``--add-relay <site url>...``), and for the Chat Assistant ``CHATWOOT_URL=`` (the public origin, e.g.
``https://chat.example.com``) and ``CHATWOOT_PLATFORM_TOKEN=`` (Chatwoot super admin → Platform Apps). Output goes to ``/var/log/bl-sites-runner.log``; Hermes alerts when it stops
checking in. ``--dry-run`` asks for work and prints it without doing it.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import hmac
import json
import re
import secrets
import shutil
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG = "/etc/bl-sites-runner.env"
LOCK = "/run/bl-sites-runner.lock"
HERMES_URL = "https://hermes.biglobster.top"
# Hermes and Chatwoot sit behind Cloudflare, which refuses Python's default User-Agent (error 1010).
USER_AGENT = "bl-sites-runner/1 (+https://biglobster.top)"
COOLIFY_API = "http://localhost:8000/api/v1"
HERMES_APP = "nqonduf6dnveg889xjvoubbw"  # its container holds BL_SITE_AUTOMATION_KEY
APP = {  # the pool's Coolify placement (D1, D2): project "sites" on this server
    "project_uuid": "p7l1qc6e2gpovbwrwmcyigqq", "server_uuid": "ow3rvipy8bh1lszd3098fbzw",
    "environment_name": "production", "github_app_uuid": "fulqtvb2n5149oyd3t5qnkeo",
    "git_repository": "br41s/bl-site-package", "git_branch": "main", "build_pack": "dockerfile",
    "ports_exposes": "3000", "limits_memory": "384m", "instant_deploy": False,
    "description": "Site Launch pool instance",
}
DOMAIN = "sites.biglobster.top"
POOL_URL_RE = re.compile(r"^https://s-[a-z0-9]{6}\.sites\.biglobster\.top$")
# A customer's domain as Hermes normalised it: lower-case ASCII (IDNA), no scheme, no port.
CUSTOMER_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])$")
SITE_KEY_RE = re.compile(r"^0x[0-9A-Za-z_-]{10,40}$")
READY_TIMEOUT = 900  # build + certificate; the task expires on Hermes's side at 30 min
DEPLOY_TIMEOUT = 900  # a redeploy's build; with the blank check after it, inside Hermes's 30 min
# How long a report is repeated while Hermes restarts or deploys (seconds): a lost one reads there as
# a failed task at 30 min, and takes a good site out of the pool (2026-12-31).
REPORT_TIMEOUT = 600
REPORT_DELAY = 20
RELEASED_PACKAGE_JSON = "https://raw.githubusercontent.com/br41s/bl-site-package/main/package.json"
PACKAGE_CONTENTS = "https://api.github.com/repos/br41s/bl-site-package/contents/package.json?ref=main"
VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
# The shared Turnstile widget (hostnames sites.biglobster.top and cliente.biglobster.top, Brais
# 2026-12-15): its site key is public by design; its secret is read from the Hermes container.
TURNSTILE_SITE_KEY = "0x4AAAAAAGwsig9uzvHA84x6"
# Site env var -> the Hermes container's variable it is copied from. Set at creation, so the site
# boots with both; on bl-site an env var wins over the panel, so a customer cannot switch them off.
SECRETS = (("RENTAL_AUTOMATION_KEY", "BL_SITE_AUTOMATION_KEY"),
           ("TURNSTILE_SECRET_KEY", "BL_SITES_TURNSTILE_SECRET"))
# The shared SMTP relay every new site sends through until its owner sets their own SMTP
# (bl-site-package ``src/mail/mailer.js``, Brais 2026-12-19: our Brevo, its own SMTP key). Copied
# verbatim from this runner's config, never from Hermes: Hermes has no use for the key, and
# anything in its service env is readable by a default-profile agent. Port 2525: this server
# drops outbound 587 and 465.
RELAY_KEYS = ("RELAY_SMTP_HOST", "RELAY_SMTP_PORT", "RELAY_SMTP_USER", "RELAY_SMTP_PASS", "RELAY_SMTP_FROM")


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def load_config() -> dict:
    config = {}
    with open(CONFIG, encoding="utf-8") as handle:
        for line in handle:
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                config[key.strip()] = value.strip()
    for key in ("BL_OPS_RUNNER_SECRET", "COOLIFY_TOKEN"):
        if not config.get(key):
            raise SystemExit(f"{CONFIG} lacks {key}")
    return config


def relay_env(config: dict) -> dict:
    """The relay's five variables from the config, ``{}`` when none is set; raises when only some
    are, naming the missing ones and never a value."""
    present = {key: config[key] for key in RELAY_KEYS if config.get(key)}
    missing = [key for key in RELAY_KEYS if key not in present]
    if present and missing:
        raise RuntimeError(f"{CONFIG} has an incomplete SMTP relay: no {', '.join(missing)}")
    return present


def hermes(path: str, body: dict, secret: str) -> dict:
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    request = urllib.request.Request(f"{HERMES_URL}{path}", data=raw, method="POST", headers={
        "Content-Type": "application/json", "X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}",
        "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def report_result(body: dict, secret: str) -> None:
    """Tell Hermes how a task went, again while it is not answering. Raises the last error. Hermes
    records a task once and answers 409 to a repeat, so repeating is safe; a refusal is final."""
    deadline = time.monotonic() + REPORT_TIMEOUT
    while True:
        try:
            hermes("/api/bl/ops/result", body, secret)
            return
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # 404 is the proxy's answer while the container is being replaced.
            final = isinstance(exc, urllib.error.HTTPError) and exc.code < 500 and exc.code != 404
            if final or time.monotonic() + REPORT_DELAY > deadline:
                raise
            log(f"could not report task {body.get('id')} yet: {exc}")
        time.sleep(REPORT_DELAY)


def coolify(method: str, path: str, token: str, body: dict | None = None):
    request = urllib.request.Request(f"{COOLIFY_API}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                              "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode()
        return json.loads(text) if text else {}


def hermes_container() -> str:
    names = subprocess.run(["docker", "ps", "--filter", f"name=^/{HERMES_APP}-", "--format", "{{.Names}}"],
                           capture_output=True, text=True, timeout=30, check=True).stdout.split()
    if len(names) != 1:
        raise RuntimeError(f"expected one Hermes container, found {len(names)}")
    return names[0]


def hermes_env(container: str, name: str) -> str:
    return subprocess.run(["docker", "exec", container, "printenv", name],
                          capture_output=True, text=True, timeout=30, check=False).stdout.strip()


def hermes_secrets() -> dict:
    """Each ``SECRETS`` value for the new site, read from the Hermes container; refuses if one is missing."""
    container = hermes_container()
    values = {}
    for site_var, hermes_var in SECRETS:
        value = hermes_env(container, hermes_var)
        if len(value) < 20:
            raise RuntimeError(f"the Hermes container has no {hermes_var}")
        values[site_var] = value
    return values


def released_package():
    """bl-site-package's package.json on main, read with Hermes's GitHub token (the repo may be private).

    Falls back to the anonymous read, which works while the repo is public. None when unreadable."""
    try:
        token = hermes_env(hermes_container(), "GITHUB_TOKEN")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        token = ""
    if token:
        request = urllib.request.Request(PACKAGE_CONTENTS, headers={
            "Accept": "application/vnd.github.raw+json", "User-Agent": "hermes-sites-runner/1"})
        request.add_unredirected_header("Authorization", f"Bearer {token}")  # never sent on to a redirect
        package = site_json(request)
        if isinstance(package, dict):
            return package
    return site_json(RELEASED_PACKAGE_JSON)


def site_json(url: str | urllib.request.Request):
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def create_instance(token: str, relay: dict | None = None) -> dict:
    """Returns the report for Hermes: ``ok`` with the site, or ``error`` (and the app if created).

    ``relay`` is ``relay_env``'s answer, set with the other secrets."""
    name = "s-" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    site = f"https://{name}.{DOMAIN}"
    uuid = ""
    try:
        site_secrets = {**hermes_secrets(), **(relay or {})}
        uuid = coolify("POST", "/applications/private-github-app", token,
                       {**APP, "name": name, "domains": site})["uuid"]
        log(f"created {name} ({uuid})")
        coolify("PATCH", f"/applications/{uuid}", token, {"is_auto_deploy_enabled": False})
        coolify("POST", f"/applications/{uuid}/storages", token,
                {"type": "persistent", "name": f"{uuid}-bl-site-data", "mount_path": "/app/data"})
        for env_key, value in (("TRUST_PROXY_HOPS", "1"), ("TURNSTILE_SITE_KEY", TURNSTILE_SITE_KEY)):
            coolify("POST", f"/applications/{uuid}/envs", token, {"key": env_key, "value": value, "is_preview": False})
        for env_key, value in site_secrets.items():
            try:  # a call that carries a secret: its error is never forwarded, so no fragment can leak
                coolify("POST", f"/applications/{uuid}/envs", token, {"key": env_key, "value": value, "is_preview": False})
            except (urllib.error.URLError, OSError, ValueError):
                return {"ok": False, "coolify_uuid": uuid, "error": f"Coolify refused {env_key} (detail withheld)"}
        coolify("POST", f"/deploy?uuid={uuid}&force=false", token, {})  # GET only answers "changed to POST"
        deadline = time.time() + READY_TIMEOUT
        while time.time() < deadline:
            status = site_json(f"{site}/api/setup/status")
            if isinstance(status, dict) and status.get("configured") is False:
                log(f"{name} is up and blank")
                return {"ok": True, "site_url": site, "coolify_uuid": uuid}
            time.sleep(20)
        return {"ok": False, "coolify_uuid": uuid, "error": f"{site} did not answer setup/status within 15 min"}
    except (urllib.error.URLError, OSError, KeyError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = exc.read().decode(errors="replace")[:200] if isinstance(exc, urllib.error.HTTPError) else ""
        return {"ok": False, "coolify_uuid": uuid, "error": f"{type(exc).__name__}: {exc} {detail}".strip()}


def fqdns(app: dict) -> list[str]:
    return [d.strip().rstrip("/") for d in str(app.get("fqdn") or "").split(",") if d.strip()]


def pool_app(token: str, site_url: str) -> tuple[dict, list[dict]]:
    """The one Coolify app that serves ``site_url``, a pool address, and every other app; raises
    for anything else.

    Hermes names the site, never an app: a task can only reach an app that already serves an
    ``s-xxxxxx`` pool address, so it can never touch Hermes's own app or another project's.
    """
    if not POOL_URL_RE.match(str(site_url or "")):
        raise RuntimeError(f"not a pool address: {site_url!r}")
    apps = coolify("GET", "/applications", token)
    found = [app for app in apps if isinstance(app, dict) and site_url in fqdns(app)] if isinstance(apps, list) else []
    if len(found) != 1:
        raise RuntimeError(f"expected one Coolify app serving {site_url}, found {len(found)}")
    return found[0], [app for app in apps if isinstance(app, dict) and app is not found[0]]


def taken_hosts(token: str, others: list[dict]) -> set:
    """Every host another Coolify app, or an application inside a Coolify service, already serves.

    Hand-written Traefik files (``hook.biglobster.top``) are not in Coolify's API, so they are not
    seen here: a per-order DNS ownership record would cover them, and that is still to decide.
    A service list that cannot be read refuses, never counts as empty.
    """
    names = [d for other in others for d in fqdns(other)]
    services = coolify("GET", "/services", token)
    if not isinstance(services, list):
        raise RuntimeError("Coolify did not list its services")
    for service in services:
        if isinstance(service, dict) and "applications" not in service and service.get("uuid"):
            service = coolify("GET", f"/services/{service['uuid']}", token)
        for sub in (service.get("applications") or []) if isinstance(service, dict) else []:
            names += fqdns(sub) if isinstance(sub, dict) else []
    return {urllib.parse.urlsplit(d).hostname for d in names}


def _failure(exc: Exception, uuid: str) -> dict:
    detail = exc.read().decode(errors="replace")[:200] if isinstance(exc, urllib.error.HTTPError) else ""
    return {"ok": False, "coolify_uuid": uuid, "error": f"{type(exc).__name__}: {exc} {detail}".strip()}


def add_domain(token: str, task: dict) -> dict:
    """Add the customer's domain (and ``www.`` when asked, redirected to it) and restart the app.

    Only adds: the pool address and every domain the app already has stay. Restarts every time,
    so a retry after a restart that failed still serves the new names. The report carries the
    app's domains as they are now.
    """
    domain, www = str(task.get("domain") or ""), task.get("www") is True
    if not CUSTOMER_DOMAIN_RE.match(domain) or domain == "biglobster.top" or domain.endswith(".biglobster.top"):
        return {"ok": False, "error": f"not a customer domain: {domain!r}"}
    uuid = ""
    try:
        app, others = pool_app(token, str(task.get("site_url") or ""))
        uuid = str(app["uuid"])
        current = fqdns(app)
        wanted = [f"https://{domain}"] + ([f"https://www.{domain}"] if www else [])
        hosts = {name.removeprefix("https://") for name in wanted}
        served = taken_hosts(token, others)
        if hosts & served:  # pointing at this server proves nothing: every site here does
            return {"ok": False, "coolify_uuid": uuid, "error": f"{', '.join(sorted(hosts & served))} is another app's"}
        missing = [name for name in wanted if name not in current]
        if missing:
            change = {"domains": ",".join(current + missing)}
            if www:
                change["redirect"] = "non-www"  # www.<domain> answers with a redirect to <domain>
            coolify("PATCH", f"/applications/{uuid}", token, change)
            log(f"{uuid}: added {', '.join(missing)}")
        coolify("POST", f"/applications/{uuid}/restart", token, {})  # GET only answers "changed to POST"
        return {"ok": True, "coolify_uuid": uuid, "fqdn": current + missing}
    except (urllib.error.URLError, OSError, KeyError, ValueError, RuntimeError, TypeError) as exc:
        return _failure(exc, uuid)


def set_turnstile(token: str, task: dict) -> dict:
    """Give the app the keys of the Turnstile widget its domain is listed on, then restart it."""
    site_key, secret = str(task.get("site_key") or ""), str(task.get("secret") or "")
    if not SITE_KEY_RE.match(site_key) or len(secret) < 20:
        return {"ok": False, "error": "the task carries no valid widget keys"}
    uuid = ""
    try:
        uuid = str(pool_app(token, str(task.get("site_url") or ""))[0]["uuid"])
        for env_key, value in (("TURNSTILE_SITE_KEY", site_key), ("TURNSTILE_SECRET_KEY", secret)):
            try:  # carries a secret: its error is never forwarded
                coolify("PATCH", f"/applications/{uuid}/envs", token, {"key": env_key, "value": value, "is_preview": False})
            except (urllib.error.URLError, OSError, ValueError):
                return {"ok": False, "coolify_uuid": uuid, "error": f"Coolify refused {env_key} (detail withheld)"}
        coolify("POST", f"/applications/{uuid}/restart", token, {})
        log(f"{uuid}: Turnstile widget {site_key}")
        return {"ok": True, "coolify_uuid": uuid}
    except (urllib.error.URLError, OSError, KeyError, ValueError, RuntimeError, TypeError) as exc:
        return _failure(exc, uuid)


def redeploy_app(token: str, task: dict) -> dict:
    """Redeploy a free pool instance on ``main``, which must still be the version Hermes named.

    Coolify's deploy can start the new container before it stops the old one. Hermes itself is
    never deployed that way (two gateways would poll Telegram with one bot token, see the Hermes
    repo's CLAUDE.md); a pool instance holds no bot and no customer, so that rule does not apply
    here. ``untouched`` in a failed report tells Hermes nothing was deployed, so the instance is
    as it was.
    """
    site, version = str(task.get("site_url") or ""), str(task.get("version") or "")
    if not VERSION_RE.match(version):
        return {"ok": False, "untouched": True, "error": "the task carries no valid version"}
    uuid, deployed = "", False
    try:
        app, _others = pool_app(token, site)
        uuid = str(app["uuid"])
        if fqdns(app) != [site]:  # a free instance serves its pool address and nothing else
            return {"ok": False, "untouched": True, "coolify_uuid": uuid,
                    "error": f"{site} serves more than its pool address, so it is a customer's site"}
        before = site_json(f"{site}/api/setup/status")  # a customer still on their pool address is set up
        if not isinstance(before, dict) or before.get("configured") is not False:
            return {"ok": False, "untouched": True, "coolify_uuid": uuid,
                    "error": f"{site} does not answer as a blank site, so it is not redeployed"}
        main = released_package()
        if not isinstance(main, dict) or main.get("version") != version:
            return {"ok": False, "untouched": True, "coolify_uuid": uuid,
                    "error": f"main is no longer v{version} (or unreadable): the reference did not pass it"}
        deployed = True
        answer = coolify("POST", f"/deploy?uuid={uuid}&force=false", token, {})  # GET only answers "changed to POST"
        deployment = str((answer.get("deployments") or [{}])[0].get("deployment_uuid") or "")
        if not deployment:
            return {"ok": False, "coolify_uuid": uuid, "error": "Coolify started no deployment"}
        log(f"{uuid}: deploying {site} on v{version} ({deployment})")
        deadline, status = time.time() + DEPLOY_TIMEOUT, ""
        while time.time() < deadline:
            status = str(coolify("GET", f"/deployments/{deployment}", token).get("status") or "")
            if status not in ("queued", "in_progress"):
                break
            time.sleep(20)
        if status != "finished":
            return {"ok": False, "coolify_uuid": uuid,
                    "error": f"deployment {deployment}: {status or 'no status'} (waited up to 15 min)"}
        for _ in range(9):  # the new container may need a moment behind Traefik
            setup = site_json(f"{site}/api/setup/status")
            if isinstance(setup, dict) and setup.get("configured") is False:
                log(f"{uuid}: {site} is up and blank on v{version}")
                return {"ok": True, "coolify_uuid": uuid}
            time.sleep(20)
        return {"ok": False, "coolify_uuid": uuid, "error": f"{site} did not answer setup/status as blank after the deploy"}
    except (urllib.error.URLError, OSError, KeyError, ValueError, RuntimeError, TypeError, AttributeError, IndexError) as exc:
        report = _failure(exc, uuid)
        if not deployed:
            report["untouched"] = True
        return report


def add_relay(token: str, relay: dict, site_url: str) -> str:
    """Give an existing bl-site app the relay and restart it, so it picks the variables up; returns
    what happened, never a value.

    By hand only (``--add-relay <url>``), for the sites made before the relay existed: the reference
    first, then each pool address. Any app built from bl-site-package and serving exactly
    ``site_url``; the relay is only a fallback there, so a site with its own SMTP keeps using it.
    """
    apps = coolify("GET", "/applications", token)
    found = [app for app in apps if isinstance(app, dict) and app.get("git_repository") == APP["git_repository"]
             and site_url in fqdns(app)] if isinstance(apps, list) else []
    if len(found) != 1:
        return f"{site_url}: expected one bl-site-package app serving it, found {len(found)}"
    uuid = str(found[0]["uuid"])
    for env_key, value in relay.items():
        body = {"key": env_key, "value": value, "is_preview": False}
        try:  # carries a secret: Coolify's answer is never shown
            try:
                coolify("POST", f"/applications/{uuid}/envs", token, body)
            except urllib.error.HTTPError:  # already there from an earlier run: update it
                coolify("PATCH", f"/applications/{uuid}/envs", token, body)
        except (urllib.error.URLError, OSError, ValueError):
            return f"{site_url} ({uuid}): Coolify refused {env_key} (detail withheld)"
    try:
        coolify("POST", f"/applications/{uuid}/restart", token, {})
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return f"{site_url} ({uuid}): relay set, but the restart failed ({type(exc).__name__}): restart it by hand"
    return f"{site_url} ({uuid}): relay set, restarting"


# ── the Chat Assistant: one Chatwoot account per order ─────────────────────
#
# Chatwoot v4.17 CE, read in its source (chatwoot/chatwoot@v4.17.0):
# - The Platform API (``/platform/api/v1``, header ``api_access_token``, app/controllers/platform_controller.rb)
#   creates accounts, users, account users and lists the accounts this app made
#   (accounts_controller.rb ``index``: only its own "permissibles").
# - A platform-app token is refused by the Account API (access_token_auth_helper.rb: only a User or
#   an AgentBot becomes ``Current.user``). Inboxes are created only there. So the runner makes one
#   service user of its own through the Platform API, makes it administrator of the customer's
#   account (account_users, role ``administrator``) and asks the Platform API for that user's token
#   (``POST /platform/api/v1/users/:id/token``, users/token.json.jbuilder), used for this run only.
# - As that administrator: the Agent Bot (``POST /api/v1/accounts/:id/agent_bots``; its
#   ``access_token`` is rendered only to an administrator, _agent_bot.json.jbuilder), the website
#   inbox (``POST .../inboxes`` with ``channel: {type: web_widget, website_url}``; ``website_token`` in
#   _inbox.json.jbuilder), the bot on it (``POST .../inboxes/:id/set_agent_bot`` with ``agent_bot``;
#   without it Chatwoot REMOVES the bot, so it is always sent), and the customer invited as
#   administrator (``POST .../agents`` with ``agent: {name, email, role}``: Chatwoot e-mails the invite).
# - Chatwoot refuses the message history to an Agent Bot, so the lead bot reads it as one user of ours
#   (its ``CHATWOOT_USER_API_TOKEN``; that user's id is ``CHATWOOT_READER_USER_ID`` here). That user must
#   be an administrator of every account: without it the bot takes the message and stays silent
#   (2026-12-26, account 4).
#
# Every step looks before it creates, keyed on the order id in the account's custom attributes, so
# a retry finds what an earlier run made. Only ``delete_chat_account`` deletes. The Agent Bot's token goes to
# Hermes in the report only: never printed, never in an error.

CHAT_SERVICE_EMAIL = "chatwoot-runner@biglobster.top"  # the service user; never a person's address
CHAT_BOT_NAME = "BigLobster"
CHATWOOT_SERVICE = "zizhirxoo2p6azitnkr7rf4w"  # Coolify's uuid for Chatwoot; ``CHATWOOT_SERVICE_UUID=`` overrides it
BOT_WEBHOOK_PREFIX = "https://wa.biglobster.top/webhook?secret="
CHAT_ORDER_RE = re.compile(r"^[A-Za-z0-9_-]{4,100}$")
ORIGIN_RE = re.compile(r"^https://[a-z0-9.-]+(:[0-9]{2,5})?$")


class ChatwootError(RuntimeError):
    """A Chatwoot call that failed; its text names the call and the status, never a body or a token."""

    def __init__(self, text: str, status: int = 0):
        super().__init__(text)
        self.status = status


def chatwoot(base: str, method: str, path: str, token: str, body: dict | None = None):
    request = urllib.request.Request(f"{base}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"api_access_token": token, "Accept": "application/json",
                                              "Content-Type": "application/json", "User-Agent": USER_AGENT})
    label = re.sub(r"/[0-9]+", "/:id", path)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode()
    except urllib.error.HTTPError as exc:  # its body may echo what was sent: never forwarded
        raise ChatwootError(f"Chatwoot {method} {label} answered {exc.code}", exc.code) from None
    except (urllib.error.URLError, OSError) as exc:
        raise ChatwootError(f"Chatwoot {method} {label} unreachable ({type(exc).__name__})") from None
    try:
        return json.loads(text) if text else {}
    except ValueError:
        raise ChatwootError(f"Chatwoot {method} {label} answered something that is not JSON") from None


def _items(answer) -> list:
    """A Chatwoot list, bare or under ``payload`` / ``data``."""
    if isinstance(answer, dict):
        answer = answer.get("payload", answer.get("data", []))
    return [x for x in answer if isinstance(x, dict)] if isinstance(answer, list) else []


def _platform_account(base: str, platform: str, account_id: int) -> dict | None:
    """The account, asked for by its id; ``None`` when it is gone. Not looked up in the list, which one
    deleted account can break for all (``_forget_account``)."""
    try:
        return chatwoot(base, "GET", f"/platform/api/v1/accounts/{account_id}", platform)
    except ChatwootError as exc:
        if exc.status == 404:
            return None
        raise


def _forget_account(config: dict, account_id: int) -> str:
    """Remove our platform app's permission on a deleted account; why not, or "". Chatwoot leaves it behind
    and has no API to remove it, and its account list then answers 500 for every account (2026-12-25)."""
    service = config.get("CHATWOOT_SERVICE_UUID") or CHATWOOT_SERVICE
    try:
        names = subprocess.run(["docker", "ps", "-q", "--filter", f"label=coolify.serviceUuid={service}",
                                "--filter", "label=com.docker.compose.service=rails"],
                               capture_output=True, text=True, timeout=60, check=True).stdout.split()
        if len(names) != 1:
            return f"{len(names)} Chatwoot rails containers are running, not 1"
        code = f'PlatformAppPermissible.where(permissible_type: "Account", permissible_id: {int(account_id)}).delete_all'
        done = subprocess.run(["docker", "exec", names[0], "bundle", "exec", "rails", "runner", code],
                              capture_output=True, text=True, timeout=300, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the account's permission in Chatwoot was not removed ({type(exc).__name__})"
    return f"the account's permission in Chatwoot was not removed (exit {done.returncode})" if done.returncode else ""


def _token_of(value) -> str:
    """An access token, rendered as a string or as its record (``{"token": …}``)."""
    return str(value.get("token") or "") if isinstance(value, dict) else str(value or "")


def _chat_task(task: dict) -> tuple[dict, str]:
    """The task's fields, checked; ``({}, why)`` when one is not what Hermes sends."""
    fields = {k: str(task.get(k) or "").strip() for k in
              ("order_id", "company_name", "customer_email", "site_url", "bot_webhook_url")}
    if not CHAT_ORDER_RE.match(fields["order_id"]):
        return {}, "the task carries no valid order_id"
    if not fields["company_name"] or len(fields["company_name"]) > 120:
        return {}, "the task carries no company name"
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", fields["customer_email"]):
        return {}, "the task carries no valid customer e-mail"
    parts = urllib.parse.urlsplit(fields["site_url"])
    if parts.scheme != "https" or not parts.hostname:
        return {}, "the task's site_url is not https"
    secret = fields["bot_webhook_url"].removeprefix(BOT_WEBHOOK_PREFIX)
    if not fields["bot_webhook_url"].startswith(BOT_WEBHOOK_PREFIX) or not re.match(r"^[A-Za-z0-9_-]{32,128}$", secret):
        return {}, "the task's bot_webhook_url is not the lead bot's"  # its secret is never echoed
    return fields, ""


def _chat_account(base: str, platform: str, task: dict) -> int:
    """The order's account, found by its ``bl_order_id`` among the accounts this app made, else created."""
    for account in _items(chatwoot(base, "GET", "/platform/api/v1/accounts", platform)):
        if str((account.get("custom_attributes") or {}).get("bl_order_id") or "") == task["order_id"]:
            return int(account["id"])
    made = chatwoot(base, "POST", "/platform/api/v1/accounts", platform, {
        "name": task["company_name"], "custom_attributes": {"bl_order_id": task["order_id"], "site_url": task["site_url"]}})
    log(f"chat {task['order_id']}: account {made['id']} created")
    return int(made["id"])


def _chatwoot_config(config: dict) -> tuple[str, str, int, str]:
    """``(url, platform token, the lead bot's reading user, "")``, or why this runner cannot set up an account."""
    base, platform = config.get("CHATWOOT_URL", "").rstrip("/"), config.get("CHATWOOT_PLATFORM_TOKEN", "")
    reader = config.get("CHATWOOT_READER_USER_ID", "")
    if not ORIGIN_RE.match(base) or len(platform) < 10:
        return "", "", 0, f"{CONFIG} lacks CHATWOOT_URL or CHATWOOT_PLATFORM_TOKEN"
    if not re.match(r"^[1-9][0-9]{0,8}$", reader):
        return "", "", 0, f"{CONFIG} lacks CHATWOOT_READER_USER_ID: the assistant could not read this account's messages"
    return base, platform, int(reader), ""


def _chat_reader(base: str, platform: str, account_id: int, reader: int) -> None:
    """The user the lead bot reads messages as, administrator of the account; a repeat changes nothing."""
    chatwoot(base, "POST", f"/platform/api/v1/accounts/{account_id}/account_users", platform,
             {"user_id": reader, "role": "administrator"})


def _chat_admin_token(base: str, platform: str, account_id: int) -> str:
    """The runner's service user, administrator of the account, and its access token for this run."""
    user = chatwoot(base, "POST", "/platform/api/v1/users", platform, {  # an existing user is returned as is
        "name": "BigLobster", "email": CHAT_SERVICE_EMAIL, "password": secrets.token_urlsafe(24) + "aA1!"})
    chatwoot(base, "POST", f"/platform/api/v1/accounts/{account_id}/account_users", platform,
             {"user_id": int(user["id"]), "role": "administrator"})  # find_or_initialize: a retry changes nothing
    token = _token_of(chatwoot(base, "POST", f"/platform/api/v1/users/{int(user['id'])}/token", platform).get("access_token"))
    if not token:
        raise ChatwootError("Chatwoot gave no access token for the service user")
    return token


def _chat_bot(base: str, admin: str, account_id: int, outgoing_url: str) -> tuple[int, str]:
    """The account's own Agent Bot, pointed at the lead bot; ``(id, access token)``."""
    path = f"/api/v1/accounts/{account_id}/agent_bots"
    bot = next((b for b in _items(chatwoot(base, "GET", path, admin))
                if b.get("account_id") == account_id and b.get("name") == CHAT_BOT_NAME), None)
    if bot is None:
        bot = chatwoot(base, "POST", path, admin, {"name": CHAT_BOT_NAME, "outgoing_url": outgoing_url,
                                                   "description": "Chat Assistant (BigLobster)"})
    elif bot.get("outgoing_url") != outgoing_url:
        bot = chatwoot(base, "PATCH", f"{path}/{int(bot['id'])}", admin, {"outgoing_url": outgoing_url})
    token = _token_of(bot.get("access_token"))
    if not token:
        raise ChatwootError("Chatwoot gave no access token for the Agent Bot")
    return int(bot["id"]), token


def _chat_inbox(base: str, admin: str, account_id: int, task: dict, bot_id: int) -> tuple[int, str]:
    """The website inbox for the site, with the bot on it; ``(id, website token)``."""
    path = f"/api/v1/accounts/{account_id}/inboxes"
    inbox = next((i for i in _items(chatwoot(base, "GET", path, admin))
                  if i.get("channel_type") == "Channel::WebWidget"
                  and str(i.get("website_url") or "").rstrip("/") == task["site_url"].rstrip("/")), None)
    if inbox is None:
        inbox = chatwoot(base, "POST", path, admin, {"name": task["company_name"],
                                                     "channel": {"type": "web_widget", "website_url": task["site_url"]}})
    inbox_id = int(inbox["id"])
    chatwoot(base, "POST", f"{path}/{inbox_id}/set_agent_bot", admin, {"agent_bot": bot_id})
    website_token = str(inbox.get("website_token") or "")
    if not re.match(r"^[A-Za-z0-9]{10,64}$", website_token):
        raise ChatwootError("Chatwoot gave no website token for the inbox")
    return inbox_id, website_token


def _chat_invite(base: str, admin: str, account_id: int, task: dict) -> None:
    """The customer, administrator of their account; Chatwoot e-mails a new user the invite."""
    path = f"/api/v1/accounts/{account_id}/agents"
    email = task["customer_email"].lower()
    if any(str(a.get("email") or "").lower() == email for a in _items(chatwoot(base, "GET", path, admin))):
        return
    chatwoot(base, "POST", path, admin, {"agent": {"name": task["company_name"], "email": email, "role": "administrator"}})
    log(f"chat {task['order_id']}: customer invited to account {account_id}")


def create_chat_inbox(config: dict, task: dict) -> dict:
    """The customer's Chatwoot account, Agent Bot and website inbox, found or made; the report
    ``{ok, account_id, inbox_id, website_token, agent_bot_token, base_url}``."""
    base, platform, reader, problem = _chatwoot_config(config)
    if problem:
        return {"ok": False, "error": problem}
    fields, problem = _chat_task(task)
    if problem:
        return {"ok": False, "error": problem}
    account_id = 0
    try:
        account_id = _chat_account(base, platform, fields)
        _chat_reader(base, platform, account_id, reader)
        admin = _chat_admin_token(base, platform, account_id)
        bot_id, bot_token = _chat_bot(base, admin, account_id, fields["bot_webhook_url"])
        inbox_id, website_token = _chat_inbox(base, admin, account_id, fields, bot_id)
        _chat_invite(base, admin, account_id, fields)
    except (ChatwootError, KeyError, TypeError, ValueError) as exc:
        where = f" (account {account_id})" if account_id else ""
        detail = str(exc) if isinstance(exc, ChatwootError) else f"Chatwoot answered an unexpected shape ({type(exc).__name__})"
        return {"ok": False, "error": detail + where}
    return {"ok": True, "account_id": account_id, "inbox_id": inbox_id, "website_token": website_token,
            "agent_bot_token": bot_token, "base_url": base}


PHONE_INBOX_NAME = "Teléfono"


def _phone_inbox(base: str, admin: str, account_id: int) -> int:
    """The account's «Teléfono» inbox (an API channel: the receptionist's calls, no widget, no bot)."""
    path = f"/api/v1/accounts/{account_id}/inboxes"
    inbox = next((i for i in _items(chatwoot(base, "GET", path, admin))
                  if i.get("channel_type") == "Channel::Api" and i.get("name") == PHONE_INBOX_NAME), None)
    if inbox is None:
        inbox = chatwoot(base, "POST", path, admin, {"name": PHONE_INBOX_NAME, "channel": {"type": "api"}})
    return int(inbox["id"])


def create_phone_inbox(config: dict, task: dict) -> dict:
    """A receptionist-only customer's Chatwoot account with only the «Teléfono» inbox, and the
    customer invited; the report ``{ok, account_id, inbox_id}``."""
    base, platform, reader, problem = _chatwoot_config(config)
    if problem:
        return {"ok": False, "error": problem}
    fields, problem = _chat_task({**task, "bot_webhook_url": BOT_WEBHOOK_PREFIX + "x" * 32})  # no bot here
    if problem:
        return {"ok": False, "error": problem}
    account_id = 0
    try:
        account_id = _chat_account(base, platform, fields)
        _chat_reader(base, platform, account_id, reader)
        admin = _chat_admin_token(base, platform, account_id)
        inbox_id = _phone_inbox(base, admin, account_id)
        _chat_invite(base, admin, account_id, fields)
    except (ChatwootError, KeyError, TypeError, ValueError) as exc:
        where = f" (account {account_id})" if account_id else ""
        detail = str(exc) if isinstance(exc, ChatwootError) else f"Chatwoot answered an unexpected shape ({type(exc).__name__})"
        return {"ok": False, "error": detail + where}
    return {"ok": True, "account_id": account_id, "inbox_id": inbox_id}


# ── the receptionist in Dograh (ops/dograh_voice.py, run inside its container) ──

DOGRAH_CONTAINER = "voz-api-1"
DOGRAH_TELEPHONY_CONFIG = "2"  # «Asterisk netcup» (ARI), where BigLobster's own number lives
DOGRAH_TIMEOUT = 180
DOGRAH_SCRIPT = Path(__file__).with_name("dograh_voice.py")  # copied next to the runner
PAYLOAD_MARKER = 'b64decode("__PAYLOAD__")'
OPENROUTER_KEY_RE = re.compile(r"^sk-or-[A-Za-z0-9_-]{10,200}$")
VOICE_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
E164_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")
SIP_USER_RE = re.compile(r"^ali[a-z0-9]{8,40}$")
ID_RE = re.compile(r"^[1-9][0-9]{0,11}$")


def dograh(config: dict, payload: dict) -> dict:
    """Run ``dograh_voice.py`` in Dograh's container with ``payload`` inside it, on stdin only; its
    ``RESULT``. Nothing else it prints is kept or forwarded: the payload carries the customer's secrets."""
    try:
        script = DOGRAH_SCRIPT.read_text(encoding="utf-8")
    except OSError:
        return {"ok": False, "error": f"{DOGRAH_SCRIPT} is missing next to the runner"}
    if script.count(PAYLOAD_MARKER) != 1:
        return {"ok": False, "error": f"{DOGRAH_SCRIPT} lacks its payload marker"}
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    script = script.replace(PAYLOAD_MARKER, f'b64decode("{encoded}")')
    container = config.get("DOGRAH_CONTAINER") or DOGRAH_CONTAINER
    try:
        done = subprocess.run(["docker", "exec", "-i", container, "sh", "-c", "cd /app && python -"],
                              input=script, capture_output=True, text=True, timeout=DOGRAH_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"docker exec into {container} failed ({type(exc).__name__})"}
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    try:
        result = json.loads(lines[-1][len("RESULT "):]) if lines else None
    except ValueError:
        result = None
    if not isinstance(result, dict) or not isinstance(result.get("ok"), bool):
        return {"ok": False, "error": f"Dograh gave no result (exit {done.returncode})"}
    return result


def create_voice_flow(config: dict, task: dict) -> dict:
    """The customer's credential, OpenRouter connection, tools and flow, cloned from the template."""
    template = config.get("DOGRAH_TEMPLATE_WORKFLOW_ID", "")
    if not ID_RE.match(template):
        return {"ok": False, "error": f"{CONFIG} lacks DOGRAH_TEMPLATE_WORKFLOW_ID (the receptionist's template flow)"}
    order_id, company = str(task.get("order_id") or ""), str(task.get("company_name") or "").strip()
    if not CHAT_ORDER_RE.match(order_id) or not company or len(company) > 120:
        return {"ok": False, "error": "the task carries no valid order_id or company name"}
    if not OPENROUTER_KEY_RE.match(str(task.get("openrouter_key") or "")):
        return {"ok": False, "error": "the task's OpenRouter key is not an sk-or- key"}  # never echoed
    if not VOICE_SECRET_RE.match(str(task.get("voice_webhook_secret") or "")):
        return {"ok": False, "error": "the task carries no valid voice webhook secret"}
    report = dograh(config, {"action": "create_flow", "template_id": int(template), "order_id": order_id,
                             "company_name": company, "lang": "en" if task.get("lang") == "en" else "es",
                             "openrouter_key": task["openrouter_key"],
                             "voice_webhook_secret": task["voice_webhook_secret"]})
    if report.get("ok"):
        log(f"voice {order_id}: flow {report.get('workflow_id')} ready")
    return report


SIP_CLIENTES = "/opt/voz/sip_clientes.py"  # E3: one SIP user per customer in the voice Asterisk
SIP_EXISTS = 3  # its exit code for «already has a line» (and «has none» for clave-nueva)
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")  # sip_clientes.py's own rule for the customer
SIP_PASSWORD_RE = re.compile(r"^[A-Za-z0-9]{16,128}$")


def sip_line(config: dict, profile: str) -> dict:
    """The customer's Twilio SIP user and a fresh password: ``alta``, or ``clave-nueva`` for a line
    a retry already made (the old password stops working). The password is in the reply only;
    stdout is never logged or forwarded, errors carry the exit code and sip_clientes' error code."""
    script = str(config.get("VOZ_SIP_CLIENTES") or SIP_CLIENTES)
    reply: dict = {}
    for order in (["alta", profile, "--proveedor", "twilio"], ["clave-nueva", profile]):
        try:
            done = subprocess.run([sys.executable, script, *order], capture_output=True, text=True,
                                  timeout=DOGRAH_TIMEOUT, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"sip_clientes.py {order[0]} did not run ({type(exc).__name__})"}
        try:
            reply = json.loads(done.stdout.strip().splitlines()[-1]) if done.stdout.strip() else {}
        except ValueError:
            reply = {}
        reply = reply if isinstance(reply, dict) else {}
        if done.returncode == 0:
            break
        if not (order[0] == "alta" and done.returncode == SIP_EXISTS):
            code = str(reply.get("error") or "")[:20]
            return {"ok": False, "error": f"sip_clientes.py {order[0]} failed (exit {done.returncode} {code})"}
    user, password = str(reply.get("usuario") or ""), str(reply.get("password") or "")
    if reply.get("dograh_direccion") != user or not SIP_USER_RE.match(user) or not SIP_PASSWORD_RE.match(password):
        return {"ok": False, "error": "sip_clientes.py answered without a Twilio user and password"}
    return {"ok": True, "user": user, "password": password}


def set_voice_number(config: dict, task: dict) -> dict:
    """The customer's line: their own SIP user (E3), routed in Dograh to their flow. The user and its
    password go back to Hermes, which shows the customer the TwiML for their Twilio number."""
    workflow_id, number = str(task.get("workflow_id") or ""), str(task.get("number") or "")
    profile = str(task.get("profile") or "")
    if not ID_RE.match(workflow_id) or not E164_RE.match(number) or not PROFILE_RE.match(profile):
        return {"ok": False, "error": "the task carries no valid workflow_id, E.164 number or profile", "untouched": True}
    telephony = str(config.get("DOGRAH_TELEPHONY_CONFIG_ID") or DOGRAH_TELEPHONY_CONFIG)
    if not ID_RE.match(telephony):
        return {"ok": False, "error": f"{CONFIG} has an invalid DOGRAH_TELEPHONY_CONFIG_ID", "untouched": True}
    line = sip_line(config, profile)
    if not line["ok"]:
        return line
    label = f"{str(task.get('label') or '')[:60]} {number}".strip()
    report = dograh(config, {"action": "set_number", "workflow_id": int(workflow_id), "address": line["user"],
                             "telephony_config_id": int(telephony), "label": label})
    if report.get("ok"):
        report.update(sip_user=line["user"], sip_password=line["password"])
    return report


def check_voice_test(config: dict, task: dict) -> dict:
    """How many phone calls of 10 s or more the customer's flow answered since ``since``."""
    workflow_id, since = str(task.get("workflow_id") or ""), str(task.get("since") or "")
    if not ID_RE.match(workflow_id) or not re.match(r"^[0-9]{9,11}$", since):
        return {"ok": False, "error": "the task carries no valid workflow_id or since"}
    return dograh(config, {"action": "check_test", "workflow_id": int(workflow_id), "since": int(since)})


# ── a customer who cancelled ───────────────────────────────────────────────

# ── the customer's WhatsApp number (hermes_cli/bl_connect/whatsapp.py) ──
#
# Messages: a WhatsApp Cloud inbox in the customer's own Chatwoot account; Chatwoot checks the token,
# registers the number and points Meta's webhook at itself. With the Chat Assistant, its bot answers.
# Calls: Meta sends them over SIP (TLS, SRTP with SDES keys) to the voice Asterisk, which hands them to
# the customer's receptionist like the ones from their phone number (``voz/README.md``). Numbers with
# calls over SIP cannot use Meta's calling API; their messages are not affected.

GRAPH = "https://graph.facebook.com/v25.0"
VOZ_TLS_PORT = 5061
META_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{40,600}$")
META_ID_RE = re.compile(r"^[1-9][0-9]{5,24}$")
META_SIP_PASSWORD_RE = re.compile(r"^[!-~]{8,256}$")
TLS_HOST_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
META_CALLS_LIMIT = 138015  # Meta: calls need a messaging limit of 2,000 a day


class GraphError(RuntimeError):
    """A call to Meta that failed; its text names the step, the status and Meta's code, never a token."""

    def __init__(self, step: str, status: int = 0, code: int = 0, detail: str = ""):
        super().__init__(f"Meta refused {step} ({detail or f'HTTP {status}, code {code}'})")
        self.status, self.code = status, code


def graph(step: str, method: str, path: str, token: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(f"{GRAPH}/{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                              "Content-Type": "application/json", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer = json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as exc:  # its message may echo what was sent: only the code is kept
        try:
            code = int(json.loads(exc.read().decode())["error"]["code"])
        except (ValueError, KeyError, TypeError, OSError):
            code = 0
        raise GraphError(step, exc.code, code) from None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise GraphError(step, detail=type(exc).__name__) from None
    return answer if isinstance(answer, dict) else {}


def _whatsapp_number(task: dict) -> str:
    """The number behind the task's phone number id, as Meta has it, once the token reaches it and it is
    one of the account's. ``GraphError`` says which of the three things typed is wrong."""
    token = task["whatsapp_token"]
    phone = graph("the phone number", "GET", f"{task['phone_number_id']}?fields=display_phone_number", token)
    listed = graph("the WhatsApp account", "GET", f"{task['waba_id']}/phone_numbers?fields=id&limit=100", token)
    if task["phone_number_id"] not in [str(p.get("id") or "") for p in _items(listed)]:
        raise GraphError("the phone number", 404, detail="not one of that WhatsApp account's")
    number = "+" + re.sub(r"[^0-9]", "", str(phone.get("display_phone_number") or ""))
    if not E164_RE.match(number):
        raise GraphError("the phone number", 404, detail="no display number")
    return number


def _whatsapp_app(token: str) -> str:
    """The id of the Meta app the token belongs to, so the page can link its exact screens; "" if Meta
    does not say, and the page links the list of apps instead."""
    try:
        app = str(graph("the app", "GET", "app?fields=id", token).get("id") or "")
    except GraphError:
        return ""
    return app if META_ID_RE.match(app) else ""


def _whatsapp_inbox(base: str, admin: str, account_id: int, task: dict, number: str) -> tuple[int, str]:
    """The number's inbox, made or given the token of now; ``(id, webhook verify token)``. With the Chat
    Assistant the account has its Agent Bot, which goes on it; without, a person answers."""
    path = f"/api/v1/accounts/{account_id}/inboxes"
    keys = {"api_key": task["whatsapp_token"], "phone_number_id": task["phone_number_id"],
            "business_account_id": task["waba_id"]}
    inbox = next((i for i in _items(chatwoot(base, "GET", path, admin))
                  if i.get("channel_type") == "Channel::Whatsapp" and i.get("phone_number") == number), None)
    if inbox is None:
        inbox = chatwoot(base, "POST", path, admin, {"name": "WhatsApp", "channel": {
            "type": "whatsapp", "phone_number": number, "provider": "whatsapp_cloud", "provider_config": keys}})
    else:  # the config is replaced whole: its verify token and the number's PIN must stay
        chatwoot(base, "PATCH", f"{path}/{int(inbox['id'])}", admin,
                 {"channel": {"provider_config": {**(inbox.get("provider_config") or {}), **keys}}})
    inbox_id = int(inbox["id"])
    verify = str((inbox.get("provider_config") or {}).get("webhook_verify_token") or "")
    if not verify:
        verify = str((chatwoot(base, "GET", f"{path}/{inbox_id}", admin).get("provider_config") or {})
                     .get("webhook_verify_token") or "")
    bot = next((b for b in _items(chatwoot(base, "GET", f"/api/v1/accounts/{account_id}/agent_bots", admin))
                if b.get("account_id") == account_id and b.get("name") == CHAT_BOT_NAME), None)
    if bot is not None:
        chatwoot(base, "POST", f"{path}/{inbox_id}/set_agent_bot", admin, {"agent_bot": int(bot["id"])})
    return inbox_id, verify


def _whatsapp_line(config: dict, profile: str, number: str, password: str) -> str:
    """The number's line in the voice Asterisk; its SIP user. Meta's password goes in on stdin."""
    script = str(config.get("VOZ_SIP_CLIENTES") or SIP_CLIENTES)
    try:
        done = subprocess.run([sys.executable, script, "alta-whatsapp", profile, "--numero", number], input=password,
                              capture_output=True, text=True, timeout=DOGRAH_TIMEOUT, check=False)
        reply = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        raise RuntimeError(f"sip_clientes.py alta-whatsapp did not run ({type(exc).__name__})") from None
    user = str(reply.get("usuario") or "") if isinstance(reply, dict) else ""
    if done.returncode != 0 or not SIP_USER_RE.match(user):
        raise RuntimeError(f"sip_clientes.py alta-whatsapp failed (exit {done.returncode})")
    return user


def _whatsapp_calls(config: dict, task: dict, number: str) -> tuple[str, str]:
    """The number's calls to the receptionist: ``(live | limit | unavailable | failed, why)``. Anything that
    fails after Meta turned them on turns them off again: a call button nobody answers is worse than none."""
    host = config.get("VOZ_TLS_HOST", "")
    telephony = str(config.get("DOGRAH_TELEPHONY_CONFIG_ID") or DOGRAH_TELEPHONY_CONFIG)
    if not TLS_HOST_RE.match(host) or not ID_RE.match(telephony):
        return "unavailable", f"{CONFIG} lacks VOZ_TLS_HOST or has an invalid DOGRAH_TELEPHONY_CONFIG_ID"
    path, token = f"{task['phone_number_id']}/settings", task["whatsapp_token"]
    try:
        graph("the calls", "POST", path, token, {"calling": {
            "status": "ENABLED", "srtp_key_exchange_protocol": "SDES",
            "audio": {"additional_codecs": ["PCMA", "PCMU"]},
            "sip": {"status": "ENABLED", "servers": [{"hostname": host, "port": VOZ_TLS_PORT}]}}})
    except GraphError as exc:
        return ("limit" if exc.code == META_CALLS_LIMIT else "failed"), str(exc)
    try:
        sip = (graph("the SIP password", "GET", f"{path}?include_sip_credentials=true", token).get("calling") or {}).get("sip")
        password = next((str(s.get("sip_user_password") or "") for s in (sip or {}).get("servers") or []
                         if s.get("hostname") == host), "")
        if not META_SIP_PASSWORD_RE.match(password):
            raise RuntimeError("Meta gave no SIP password for our server")
        user = _whatsapp_line(config, task["profile"], number, password)
        report = dograh(config, {"action": "set_number", "workflow_id": int(task["workflow_id"]), "address": user,
                                 "telephony_config_id": int(telephony),
                                 "label": f"{task['company_name'][:50]} WhatsApp {number}"})
        if not report.get("ok"):
            raise RuntimeError(str(report.get("error") or "Dograh refused the line"))
    except (RuntimeError, AttributeError, TypeError) as exc:
        problem = str(exc) if isinstance(exc, RuntimeError) else "Meta answered an unexpected shape"
        try:
            graph("turning the calls off", "POST", path, token, {"calling": {"status": "DISABLED"}})
        except GraphError as off:
            problem += f"; {off}"
        return "failed", problem
    return "live", ""


def _whatsapp_task(task: dict) -> tuple[dict, str]:
    """The task's fields, checked; ``({}, why)`` when one is not what Hermes sends. The token is never echoed."""
    fields = {k: str(task.get(k) or "").strip() for k in
              ("order_id", "account_id", "company_name", "profile", "phone_number_id", "waba_id", "whatsapp_token",
               "workflow_id")}
    if not CHAT_ORDER_RE.match(fields["order_id"]) or not ID_RE.match(fields["account_id"]):
        return {}, "the task carries no valid order_id or account_id"
    if not PROFILE_RE.match(fields["profile"]) or not fields["company_name"] or len(fields["company_name"]) > 120:
        return {}, "the task carries no valid profile or company name"
    if fields["workflow_id"] and not ID_RE.match(fields["workflow_id"]):
        return {}, "the task carries no valid workflow_id"
    if not META_ID_RE.match(fields["phone_number_id"]) or not META_ID_RE.match(fields["waba_id"]):
        return {}, "ids: the task carries no valid Meta ids"
    if not META_TOKEN_RE.match(fields["whatsapp_token"]):
        return {}, "token: the task carries no valid Meta token"
    return fields, ""


def connect_whatsapp(config: dict, task: dict) -> dict:
    """The customer's WhatsApp number: its messages in their Chatwoot account and, with a ``workflow_id``,
    its calls to their receptionist. The report ``{ok, inbox_id, number, calls, base_url, app_id, verify_token}``;
    an error the customer can fix starts with ``token:``, ``ids:`` or ``number_taken:``. A retry finds
    what an earlier run made."""
    base, platform, reader, problem = _chatwoot_config(config)
    if problem:
        return {"ok": False, "error": problem}
    fields, problem = _whatsapp_task(task)
    if problem:
        return {"ok": False, "error": problem}
    try:
        number = _whatsapp_number(fields)
    except GraphError as exc:
        kind = {190: "token: ", 10: "token: ", 200: "token: "}.get(exc.code, "ids: " if exc.status in (400, 404) else "")
        return {"ok": False, "error": f"{kind}{exc}"}
    account_id = int(fields["account_id"])
    try:
        account = _platform_account(base, platform, account_id) or {}
        if str((account.get("custom_attributes") or {}).get("bl_order_id") or "") != fields["order_id"]:
            return {"ok": False, "error": f"Chatwoot account {account_id} is not this order's"}
        _chat_reader(base, platform, account_id, reader)
        admin = _chat_admin_token(base, platform, account_id)
        inbox_id, verify = _whatsapp_inbox(base, admin, account_id, fields, number)
    except (ChatwootError, KeyError, TypeError, ValueError, AttributeError) as exc:
        detail = str(exc) if isinstance(exc, ChatwootError) else f"Chatwoot answered an unexpected shape ({type(exc).__name__})"
        taken = "number_taken: " if detail.endswith("/inboxes answered 422") else ""  # the ids were checked above
        return {"ok": False, "error": f"{taken}{detail} (account {account_id})"}
    try:  # Chatwoot does it on creation too, but only logs a failure
        chatwoot(base, "POST", f"/api/v1/accounts/{account_id}/inboxes/{inbox_id}/register_webhook", admin)
    except ChatwootError as exc:  # the page asks the customer to set the webhook in their app anyway
        log(f"whatsapp {fields['order_id']}: {exc}")
    app_id = _whatsapp_app(fields["whatsapp_token"])
    calls, why = _whatsapp_calls(config, fields, number) if fields["workflow_id"] else ("skipped", "")
    log(f"whatsapp {fields['order_id']}: inbox {inbox_id}, calls {calls}{f': {why}' if why else ''}")
    return {"ok": True, "inbox_id": inbox_id, "number": number, "calls": calls, "base_url": base,
            "app_id": app_id, "verify_token": verify}


DELETIONS = Path("/var/lib/bl-sites-runner/deletions.jsonl")  # date, kind and id of each: nothing personal
DELETIONS_PER_DAY = 5
HAND_BACKUPS = Path("/root/backups")  # copies made by hand before updating a site, one folder an app
REFERENCE_APP = "s-he6wun"  # the canary (https://cliente.biglobster.top)
GONE_TIMEOUT = 180


def _too_many(kind: str, target: str) -> str:
    """Why this deletion may not go ahead today, or "" once it is written down. A retry of the same
    target does not count twice. A ledger that cannot be read or written refuses."""
    now = int(time.time())
    try:
        lines = DELETIONS.read_text(encoding="utf-8").splitlines() if DELETIONS.exists() else []
        today = {r["target"] for r in map(json.loads, lines) if r["kind"] == kind and now - r["at"] < 86400}
        if target in today:
            return ""
        if len(today) >= DELETIONS_PER_DAY:
            return f"{DELETIONS_PER_DAY} {kind} in 24 h already: refusing more until tomorrow"
        DELETIONS.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with DELETIONS.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps({"at": now, "kind": kind, "target": target}) + "\n")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return f"{DELETIONS} is unusable ({type(exc).__name__}): refusing to delete"
    return ""


def _site_app(token: str, site: str, uuid: str) -> dict | None:
    """The app to delete, ``None`` when it is already gone; raises for anything that is not exactly
    the customer's pool app."""
    apps = coolify("GET", "/applications", token)
    if not isinstance(apps, list):
        raise RuntimeError("Coolify did not list its applications")
    apps = [app for app in apps if isinstance(app, dict)]
    if not any(site in fqdns(app) or app.get("uuid") == uuid for app in apps):
        return None
    app = pool_app(token, site)[0]
    if app.get("uuid") != uuid:
        raise RuntimeError(f"{site} is served by another app than the one Hermes recorded")
    if app.get("git_repository") != APP["git_repository"]:
        raise RuntimeError(f"{uuid} is not a bl-site-package app")
    ours = [d for d in fqdns(app) if d != site and (urllib.parse.urlsplit(d).hostname or "").endswith("biglobster.top")]
    if ours:
        raise RuntimeError(f"{uuid} also serves {', '.join(ours)}: not a customer's site")
    return app


def _delete_site_leftovers(site: str, uuid: str) -> None:
    """What Coolify leaves on this host once the app is gone: the copies made by hand before an update
    (``HAND_BACKUPS/s-xxxxxx``) and the app's own images, which Coolify names after its uuid. Raises
    when something stays, so the task is retried."""
    folder = HAND_BACKUPS / (urllib.parse.urlsplit(site).hostname or "").split(".")[0]
    if folder.is_symlink():
        raise RuntimeError(f"{folder} is a link: refusing to follow it")
    if folder.is_dir():
        shutil.rmtree(folder)
        log(f"{uuid}: {folder} deleted")
    listed = subprocess.run(["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}", uuid],
                            capture_output=True, text=True, timeout=60, check=True).stdout.split()
    images = [name for name in listed if name.split(":")[0] == uuid and not name.endswith("<none>")]
    if images:
        subprocess.run(["docker", "image", "rm", *images], capture_output=True, text=True, timeout=300, check=True)
        log(f"{uuid}: {len(images)} images deleted")


def delete_site(token: str, task: dict) -> dict:
    """Delete the customer's site: the Coolify app, its settings, its ``/app/data`` volume and what
    Coolify leaves on this host."""
    site, uuid = str(task.get("site_url") or "").rstrip("/"), str(task.get("coolify_uuid") or "")
    if not POOL_URL_RE.match(site) or not re.match(r"^[a-z0-9]{4,40}$", uuid) or uuid == HERMES_APP:
        return {"ok": False, "error": "the task carries no valid pool address and app"}
    if site == f"https://{REFERENCE_APP}.{DOMAIN}":
        return {"ok": False, "error": "that is the reference instance: refusing"}
    try:
        if _site_app(token, site, uuid) is None:
            _delete_site_leftovers(site, uuid)
            return {"ok": True, "coolify_uuid": uuid, "already_gone": True}
        refusal = _too_many("delete_site", uuid)
        if refusal:
            return {"ok": False, "coolify_uuid": uuid, "error": refusal}
        coolify("DELETE", f"/applications/{uuid}?delete_configurations=true&delete_volumes=true"
                          "&docker_cleanup=false&delete_connected_networks=true", token)
        deadline = time.time() + GONE_TIMEOUT  # Coolify only queues the deletion
        while time.time() < deadline:
            time.sleep(10)
            if _site_app(token, site, uuid) is None:
                log(f"{uuid}: {site} deleted with its data")
                _delete_site_leftovers(site, uuid)
                return {"ok": True, "coolify_uuid": uuid}
        return {"ok": False, "coolify_uuid": uuid, "error": f"Coolify still lists {site} 3 min after the deletion"}
    except (urllib.error.URLError, OSError, KeyError, ValueError, RuntimeError, TypeError,
            subprocess.SubprocessError) as exc:
        return _failure(exc, uuid)


def delete_chat_account(config: dict, task: dict) -> dict:
    """Delete the order's Chatwoot account with its conversations and contacts, and the customer's
    own users: each is taken off the account first, because Chatwoot deletes a user left without
    accounts (``delete_user_record`` in agents_controller.rb), while deleting the account leaves them."""
    base, platform = config.get("CHATWOOT_URL", "").rstrip("/"), config.get("CHATWOOT_PLATFORM_TOKEN", "")
    if not ORIGIN_RE.match(base) or len(platform) < 10:
        return {"ok": False, "error": f"{CONFIG} lacks CHATWOOT_URL or CHATWOOT_PLATFORM_TOKEN"}
    account, order_id = str(task.get("account_id") or ""), str(task.get("order_id") or "")
    if not ID_RE.match(account) or not CHAT_ORDER_RE.match(order_id):
        return {"ok": False, "error": "the task carries no valid account_id and order_id"}
    try:
        found = _platform_account(base, platform, int(account))
        if found is None:  # an earlier run may have stopped before the permission
            problem = _forget_account(config, int(account))
            return {"ok": False, "error": f"{problem} (account {account})"} if problem else {"ok": True, "already_gone": True}
        if str((found.get("custom_attributes") or {}).get("bl_order_id") or "") != order_id:
            return {"ok": False, "error": f"account {account} was not made for this order: refusing"}
        refusal = _too_many("delete_chat_account", account)
        if refusal:
            return {"ok": False, "error": refusal}
        admin = _chat_admin_token(base, platform, int(account))
        path = f"/api/v1/accounts/{account}/agents"
        for agent in _items(chatwoot(base, "GET", path, admin)):
            if str(agent.get("email") or "").lower() != CHAT_SERVICE_EMAIL:
                chatwoot(base, "DELETE", f"{path}/{int(agent['id'])}", admin)
        chatwoot(base, "DELETE", f"/platform/api/v1/accounts/{account}", platform)  # Chatwoot does it in a job
    except (ChatwootError, KeyError, TypeError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, ChatwootError) else f"Chatwoot answered an unexpected shape ({type(exc).__name__})"
        return {"ok": False, "error": f"{detail} (account {account})"}
    problem = _forget_account(config, int(account))
    if problem:
        return {"ok": False, "error": f"{problem} (account {account})"}
    log(f"chat {order_id}: account {account} deleted")
    return {"ok": True}


def _voice_target(task: dict) -> dict:
    """The task's flow and order, checked; ``{}`` when one is not what Hermes sends."""
    workflow_id, order_id = str(task.get("workflow_id") or ""), str(task.get("order_id") or "")
    if not ID_RE.match(workflow_id) or not CHAT_ORDER_RE.match(order_id):
        return {}
    return {"workflow_id": int(workflow_id), "order_id": order_id}


def switch_voice(config: dict, task: dict) -> dict:
    """The receptionist stops answering, or answers again; nothing is deleted."""
    target = _voice_target(task)
    if not target or not isinstance(task.get("active"), bool):
        return {"ok": False, "error": "the task carries no valid workflow_id, order_id or active"}
    return dograh(config, {"action": "switch_flow", **target, "active": task["active"]})


def _drop_sip_line(config: dict, profile: str) -> str:
    """Remove the customer's SIP user from the voice Asterisk; why not, or ""."""
    script = Path(str(config.get("VOZ_SIP_CLIENTES") or SIP_CLIENTES))
    try:
        done = subprocess.run([sys.executable, str(script), "baja", profile], capture_output=True, text=True,
                              timeout=DOGRAH_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"sip_clientes.py baja did not run ({type(exc).__name__})"
    if done.returncode not in (0, SIP_EXISTS):  # 3: it has no line
        return f"sip_clientes.py baja failed (exit {done.returncode})"
    for name in (f"{profile}.conf.*", f"{profile}.wa.conf.*"):  # baja renames, never deletes
        for put_aside in (script.parent / "clientes-sip").glob(name):
            put_aside.unlink(missing_ok=True)
    return ""


def delete_voice(config: dict, task: dict) -> dict:
    """Delete the receptionist: in Dograh the line, the calls and the customer's keys; then the SIP user."""
    target, profile = _voice_target(task), str(task.get("profile") or "")
    if not target or (profile and not PROFILE_RE.match(profile)):
        return {"ok": False, "error": "the task carries no valid workflow_id, order_id or profile"}
    refusal = _too_many("delete_voice", str(target["workflow_id"]))
    if refusal:
        return {"ok": False, "error": refusal}
    report = dograh(config, {"action": "delete_flow", **target})
    if not report.get("ok"):
        return report
    problem = _drop_sip_line(config, profile) if profile else ""
    if problem:
        return {"ok": False, "error": problem}
    log(f"voice {target['order_id']}: flow {target['workflow_id']} emptied, {report.get('calls')} calls")
    return report


CONFIG_TASKS = {"create_chat_inbox": create_chat_inbox, "create_phone_inbox": create_phone_inbox,
                "create_voice_flow": create_voice_flow, "set_voice_number": set_voice_number,
                "check_voice_test": check_voice_test,
                "connect_whatsapp": connect_whatsapp, "delete_chat_account": delete_chat_account,
                "switch_voice": switch_voice, "delete_voice": delete_voice}
TASKS = {"add_domain": add_domain, "set_turnstile": set_turnstile, "redeploy_app": redeploy_app,
         "delete_site": delete_site}


def main() -> int:
    dry = "--dry-run" in sys.argv
    if "--add-relay" in sys.argv:
        config = load_config()
        relay = relay_env(config)
        urls = sys.argv[sys.argv.index("--add-relay") + 1:]
        if not relay or not urls:
            raise SystemExit(f"usage: --add-relay <site url>... (with RELAY_SMTP_* in {CONFIG})")
        for url in urls:
            log(add_relay(config["COOLIFY_TOKEN"], relay, url.rstrip("/")))
        return 0
    with open(LOCK, "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # the previous run is still waiting for a deploy
        config = load_config()
        try:
            tasks = hermes("/api/bl/ops/pending", {"runner": "netcup"}, config["BL_OPS_RUNNER_SECRET"])["tasks"]
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            log(f"could not ask Hermes for work: {exc}")
            return 1
        for task in tasks:
            if dry:
                log(f"dry run: would do {task.get('type')} {task.get('id')}")  # a task may carry a secret
                continue
            if task.get("type") == "create_instance":
                try:
                    relay = relay_env(config)
                except RuntimeError as exc:
                    report = {"ok": False, "error": str(exc)}
                else:
                    if not relay:
                        log(f"no RELAY_SMTP_* in {CONFIG}: the new site sends no mail until its owner sets SMTP")
                    report = create_instance(config["COOLIFY_TOKEN"], relay)
            elif task.get("type") in CONFIG_TASKS:
                report = CONFIG_TASKS[task["type"]](config, task)
            elif task.get("type") in TASKS:
                report = TASKS[task["type"]](config["COOLIFY_TOKEN"], task)
            else:
                report = {"ok": False, "error": f"unknown task type {task.get('type')!r}"}
            log(f"task {task.get('id')}: {'ok' if report['ok'] else report['error']}")
            try:
                report_result({"id": task.get("id"), **report}, config["BL_OPS_RUNNER_SECRET"])
            except (urllib.error.URLError, OSError, ValueError) as exc:
                log(f"could not report task {task.get('id')}: {exc}")  # Hermes expires it at 30 min
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
