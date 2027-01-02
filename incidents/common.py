"""Shared primitives of the incident watcher's signals: the Incident record, time
parsing, GitHub refusal handling and the compare fetch. Lower than every signal
module, so signals can import it without a cycle.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path
from typing import Optional


@dataclass
class Incident:
    id: str          # stable dedup key
    kind: str        # "cron" | "langfuse"
    title: str
    detail: str      # human-facing body of the brief — PRESENTATION, not input
    handoff: str     # how to hand it to Claude Code for a proposed fix
    # The raw failure text on its own, for machines. ``detail`` renders the same
    # text with context glued around it (``when: <iso>\nerror: ...``), and
    # remediation.registry used to pattern-match that blob — which meant an
    # ISO-8601 microsecond field containing "401"/"403" tripped the hard-fault
    # veto and a real transient failure silently stopped classifying. Defaulted
    # so producers with no distinct error text need no change; matchers fall
    # back to ``detail`` when it is empty.
    error: str = ""
    # Shared by occurrences that say the same thing (one job, one error, one day), so
    # only the first is briefed. Empty means every ``id`` is news of its own.
    repeat_key: str = ""


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts


class DependencyAlertBlind(Exception):
    """The alerts API refused us, and will keep refusing until someone acts.

    Distinct from a network blip on purpose. A transient failure resolves
    itself and deserves silence; a 401/403/404 is a standing condition that
    makes the whole signal report "nothing new" forever while the queue grows
    behind it. That is indistinguishable from healthy, which is how the
    auditor judge went twelve weeks without running.
    """

    def __init__(self, status: int, detail: str = ""):
        self.status = status
        self.detail = detail
        super().__init__(f"HTTP {status}: {detail}")


# HTTP statuses that mean "someone must change something", not "try again".
_BLIND_STATUSES = {401, 403, 404}


DEPLOY_DRIFT_GRACE_HOURS = 6  # a same-day merge-then-deploy is not drift
# Hermes itself is deployed by the owner, when they choose, and /control/desplegar already shows
# what is waiting: this alert is for a deploy nobody remembered, not for every day's merges.
HERMES_DRIFT_GRACE_HOURS = 48
_BUILD_SHA_FILE = Path("/opt/hermes/.hermes_build_sha")
_WATCHER_USER_AGENT = "Mozilla/5.0 (compatible; hermes-incident-watcher)"


def _fetch_deploy_compare(repo: str, base: str, token: str,
                          head: str = "main") -> Optional[dict]:
    """``base...head`` from the compare API (head defaults to ``main``).

    Three outcomes, and the difference is the point:
      * dict — the API answered.
      * None — transient (network, timeout, 5xx). Stay quiet; the next sweep is
               an hour away.
      * raise DependencyAlertBlind — refused (401/403/404). Never self-heals,
               so it must surface rather than become a reassuring silence.

    One call. ``files`` comes back as the AGGREGATE diff across the range, not
    per-commit; a per-commit breakdown would cost one request per commit, which
    is the wrong shape for an hourly sweep.
    """
    import urllib.error
    import urllib.request

    url = f"https://api.github.com/repos/{repo}/compare/{base}...{head}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    # The repo is public, so compare needs no credential; a token only buys
    # rate limit. Unauthenticated is 60/h per egress IP, and this is one call
    # an hour.
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        if exc.code in _BLIND_STATUSES:
            detail = f"compare {base}...{head}"
            if not token and (exc.headers or {}).get("X-RateLimit-Remaining") == "0":
                detail += (" — unauthenticated rate limit (60/h per IP) is spent; "
                           "set HERMES_DEPLOY_DRIFT_GITHUB_TOKEN")
            raise DependencyAlertBlind(exc.code, detail) from exc
        return None
    except Exception:
        return None
