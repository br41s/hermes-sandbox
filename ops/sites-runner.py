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
app is left in place for a look: this script never deletes anything.

``add_domain`` (the customer-domain step, ``hermes_cli/bl_connect/domain.py``) finds the one app that
serves the task's pool address, adds the customer's domain (and ``www.``, redirected to it) to that
app's domains without removing any, and restarts it so Traefik picks the new names up and asks
Let's Encrypt for the certificate. ``set_turnstile`` gives such an app the keys of the Turnstile
widget that lists its domain (only when the shared widget is full) and restarts it. Hermes checks
the result itself (HTTPS on the domain answering as this instance) before it switches anything.

Config: ``/etc/bl-sites-runner.env`` (root, 0600) with ``BL_OPS_RUNNER_SECRET=`` and
``COOLIFY_TOKEN=``. Output goes to ``/var/log/bl-sites-runner.log``; Hermes alerts when it stops
checking in. ``--dry-run`` asks for work and prints it without doing it.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import re
import secrets
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG = "/etc/bl-sites-runner.env"
LOCK = "/run/bl-sites-runner.lock"
HERMES_URL = "https://hermes.biglobster.top"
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
# The shared Turnstile widget (hostnames sites.biglobster.top and cliente.biglobster.top, Brais
# 2026-12-15): its site key is public by design; its secret is read from the Hermes container.
TURNSTILE_SITE_KEY = "0x4AAAAAAGwsig9uzvHA84x6"
# Site env var -> the Hermes container's variable it is copied from. Set at creation, so the site
# boots with both; on bl-site an env var wins over the panel, so a customer cannot switch them off.
SECRETS = (("RENTAL_AUTOMATION_KEY", "BL_SITE_AUTOMATION_KEY"),
           ("TURNSTILE_SECRET_KEY", "BL_SITES_TURNSTILE_SECRET"))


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


def hermes(path: str, body: dict, secret: str) -> dict:
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    request = urllib.request.Request(f"{HERMES_URL}{path}", data=raw, method="POST", headers={
        "Content-Type": "application/json", "X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={sig}"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode())


def coolify(method: str, path: str, token: str, body: dict | None = None):
    request = urllib.request.Request(f"{COOLIFY_API}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                              "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode()
        return json.loads(text) if text else {}


def hermes_secrets() -> dict:
    """Each ``SECRETS`` value for the new site, read from the Hermes container; refuses if one is missing."""
    names = subprocess.run(["docker", "ps", "--filter", f"name=^/{HERMES_APP}-", "--format", "{{.Names}}"],
                           capture_output=True, text=True, timeout=30, check=True).stdout.split()
    if len(names) != 1:
        raise RuntimeError(f"expected one Hermes container, found {len(names)}")
    values = {}
    for site_var, hermes_var in SECRETS:
        value = subprocess.run(["docker", "exec", names[0], "printenv", hermes_var],
                               capture_output=True, text=True, timeout=30, check=False).stdout.strip()
        if len(value) < 20:
            raise RuntimeError(f"the Hermes container has no {hermes_var}")
        values[site_var] = value
    return values


def site_json(url: str):
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            return json.loads(response.read().decode())
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def create_instance(token: str) -> dict:
    """Returns the report for Hermes: ``ok`` with the site, or ``error`` (and the app if created)."""
    name = "s-" + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(6))
    site = f"https://{name}.{DOMAIN}"
    uuid = ""
    try:
        site_secrets = hermes_secrets()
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


TASKS = {"add_domain": add_domain, "set_turnstile": set_turnstile}


def main() -> int:
    dry = "--dry-run" in sys.argv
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
                report = create_instance(config["COOLIFY_TOKEN"])
            elif task.get("type") in TASKS:
                report = TASKS[task["type"]](config["COOLIFY_TOKEN"], task)
            else:
                report = {"ok": False, "error": f"unknown task type {task.get('type')!r}"}
            log(f"task {task.get('id')}: {'ok' if report['ok'] else report['error']}")
            try:
                hermes("/api/bl/ops/result", {"id": task.get("id"), **report}, config["BL_OPS_RUNNER_SECRET"])
            except (urllib.error.URLError, OSError, ValueError) as exc:
                log(f"could not report task {task.get('id')}: {exc}")  # Hermes expires it at 30 min
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
