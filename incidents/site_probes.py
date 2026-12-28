"""Products-down signal; ``sweep()`` calls :func:`site_down_incidents`, with its ``site_down`` parameter as the test-side injection point."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from incidents.common import Incident, _BUILD_SHA_FILE, _WATCHER_USER_AGENT, _now


# Public addresses of the products Hermes does not run itself: (name, url, where to look).
# Nothing else watches them — Ops Sentinel is retired — and FinView's 2026-09-29 outage
# (a billing budget disabled the GCP project) was found by opening the app. One GET each per
# sweep, from the Netcup server's IP; redirects are followed, so a root that sends you to
# /login counts as up when /login does. Hermes's own panel and the bl-site-package sites are
# probed too (audit 2026-12-15): Website Maintenance checks a site once a day and reports to
# the customer, which is not the same as BigLobster hearing within the hour that it is down.
# The reference instance sits behind its access gate, so it is probed on an /api route the
# gate leaves open.
SITE_PROBES = (
    ("FinView API", "https://finview-api-cqxkgvzgrq-ew.a.run.app/api/health",
     "Cloud Run finview-api (europe-west1); FinView docs/deployment.md"),
    ("FinView", "https://fin-view-topaz.vercel.app/", "Vercel project fin-view"),
    ("SocialAgenda", "https://socialagenda.biglobster.top/health", "Coolify social-agenda"),
    ("FlyWell", "https://flywell.biglobster.top/", "Coolify flywell"),
    ("ChatMemo", "https://chatmemo-one.vercel.app/", "Vercel project chatmemo"),
    ("BigLobster", "https://biglobster.top/health", "Coolify biglobster"),
    ("grow-shop", "https://grow-shop.com/", "Coolify grow-shop"),
    ("experiencianatural", "https://experiencianatural.com/", "Coolify experiencianatural"),
    ("Shambhala Bangkok", "https://shambhalabangkok.vercel.app/", "Vercel project shambhalabangkok"),
    ("Hermes panel", "https://hermes.biglobster.top/api/status", "Coolify hermes-eu (Traefik, dashboard or gateway: ops/panel-switch.sh check)"),
    ("bl-site reference", "https://cliente.biglobster.top/api/setup/status",
     "Coolify biglobster, app bl-site-package"),
    ("Shoroban", "https://shoroban.com/", "customer's Plesk host; profile bl-shoroban"),
)
# Probed only in UTC hours divisible by this; everything else every sweep. FinView's API
# scales to zero and lives on Cloud Run's free tier (crons were halved on 2026-10-01 to fit
# it), and most hourly probes would cold-start it: every 3 hours is Brais's call, 2026-10-08.
SITE_EVERY_HOURS = {"FinView API": 3}
SITE_TIMEOUT_SECONDS = 60  # FinView's API scales to zero: a cold start took ~15s on 2026-10-08
SITE_RETRY_SECONDS = 20  # a second look before calling anything down


def _probe_site(url: str, timeout: float = SITE_TIMEOUT_SECONDS) -> tuple:
    """One GET: ``(status, seconds, error)``. ``status`` is None when no HTTP answer
    came back at all (DNS, TLS, refused, timeout), and ``error`` then says which."""
    import time
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": _WATCHER_USER_AGENT})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, time.monotonic() - start, ""
    except urllib.error.HTTPError as exc:
        return exc.code, time.monotonic() - start, ""
    except Exception as exc:
        return None, time.monotonic() - start, f"{type(exc).__name__}: {exc}"[:200]


def probe_verdict(status: Optional[int], seconds: float, error: str) -> Optional[str]:
    """Why one probe counts as DOWN, or None when the site answered well enough.

    ``status`` is the final HTTP status after redirects (None = no answer, ``error``
    says why); ``seconds`` is how long the answer took, a FinView cold start included.
    The reason string goes straight into the brief, so say what was seen.

    Down is no answer within ``SITE_TIMEOUT_SECONDS`` or any 4xx/5xx. Every address in
    ``SITE_PROBES`` answered 200 from the server's IP when it was added, so a 4xx means
    something changed there (a broken route, a new auth wall) and is worth a look.
    Slowness alone is not down: one threshold cannot fit both a static page and a
    15-second Cloud Run cold start, and the timeout already bounds the wait.
    """
    if status is None:
        return f"no answer after {seconds:.0f}s ({error or 'unknown error'})"
    if status >= 400:
        return f"HTTP {status} after {seconds:.1f}s"
    return None


def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def registry_probes(home=None) -> tuple:
    """The bl-site sites ``SITE_PROBES`` does not name, which change as customers come: every
    Site Launch pool instance in use (not ``broken`` or ``retired``: out of the pool, already
    alerted, and often deleted; two retired ones were a daily false "is down" from 2026-12-20) and
    every bl-site profile. Probed on
    ``/api/setup/status``, which a bl-site answers without a login; WordPress profiles are left to
    Website Maintenance. Whether one runs behind its branch is ``app_drift``'s question."""
    import json
    import os
    from pathlib import Path

    home = Path(home or os.environ.get("HERMES_HOME") or "/opt/data")
    seen = {_host(url) for _name, url, _where in SITE_PROBES}
    out = []

    def add(url: str, where: str) -> None:
        host = _host(url)
        if host and host not in seen:
            seen.add(host)
            out.append((f"bl-site {host}", f"{url.rstrip('/')}/api/setup/status", where))

    try:
        pool = json.loads((home / "bl_site_instances.json").read_text()).get("instances") or []
    except (OSError, ValueError, AttributeError):
        pool = []
    for entry in pool:
        if isinstance(entry, dict) and entry.get("site_url") and entry.get("status") not in ("broken", "retired"):
            add(entry["site_url"], f"Coolify project sites, pool instance ({entry.get('status')})")
    for env in sorted(home.glob("profiles/*/.env")):
        try:
            pairs = dict(line.split("=", 1) for line in env.read_text().splitlines() if "=" in line)
        except OSError:
            continue
        url = pairs.get("BL_SITE_URL", "").strip()
        if url and pairs.get("SITE_PLATFORM", "").strip().lower() != "wordpress":
            add(url, f"profile {env.parent.name}")
    return tuple(out)


def due_probes(now: datetime, probes=None) -> list:
    """The sites a sweep at ``now`` looks at."""
    if probes is None:
        probes = SITE_PROBES + registry_probes()
    return [s for s in probes if now.hour % SITE_EVERY_HOURS.get(s[0], 1) == 0]


def probed_hosts(now: datetime) -> dict[str, str]:
    """``{name: host}``, for the day's record; none outside the deployment, where nothing is probed."""
    return {name: _host(url) for name, url, _where in due_probes(now)} if _BUILD_SHA_FILE.parent.is_dir() else {}


def site_down_incidents(*, probes=None, probe=None,
                        in_deployment: Optional[bool] = None,
                        now: Optional[datetime] = None,
                        sleep=None) -> list[Incident]:
    """Raise when a product's public address stops answering.

    Every site is probed at once, so the sweep's other signals wait at most one
    timeout plus the retry, however many sites hang. A failing site gets a second
    look ``SITE_RETRY_SECONDS`` later and only two failures in a row are a brief: one
    dropped connection is not an outage. The id carries the UTC day, so a site that
    stays down is one brief a day, not one an hour.
    A site listed in ``SITE_EVERY_HOURS`` is skipped outside its hours. ``probes`` defaults to
    the fixed list plus :func:`registry_probes`.

    Outside the deployment (laptop, CI) return [] without touching the network.
    """
    from concurrent.futures import ThreadPoolExecutor

    now = now or _now()
    if probe is None:
        if in_deployment is None:
            in_deployment = _BUILD_SHA_FILE.parent.is_dir()
        if not in_deployment:
            return []
        probe = _probe_site
    if sleep is None:
        import time
        sleep = time.sleep

    def _check(site):
        name, url, where = site
        reason = probe_verdict(*probe(url))
        if reason is None:
            return None
        sleep(SITE_RETRY_SECONDS)
        again = probe_verdict(*probe(url))
        if again is None:
            return None
        return Incident(
            id=f"site-down:{name}:{now.strftime('%Y-%m-%d')}",
            kind="site_down",
            title=f"{name} is down",
            detail=(f"{url}\nfirst look: {reason}\n"
                    f"second look, {SITE_RETRY_SECONDS}s later: {again}"),
            handoff=f"check {where}; the probe list is SITE_PROBES in incidents/site_probes.py",
            error=again,
        )

    due = due_probes(now, probes)
    if not due:
        return []
    with ThreadPoolExecutor(max_workers=len(due)) as pool:
        return [i for i in pool.map(_check, due) if i is not None]
