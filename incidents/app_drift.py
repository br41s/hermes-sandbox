"""── app drift (git-deployed Coolify apps) ───────────────────────────────────
The deploy-drift signal above covers Hermes's own image. Every other app on the
same Coolify host deploys from git, and nothing reconciles its running commit
with its branch: on 2026-12-03 the Lead Bot sat a month behind because its
auto-deploy silently never fired. A host cron writes a JSON snapshot of
Coolify's database into the Hermes volume (ops/coolify-apps-snapshot.sh); this
signal reads it and asks GitHub's compare API per app, counting only the files
each app watches. Hermes never holds a Coolify credential.

``sweep()`` calls :func:`app_drift_incidents` for this signal, with its
``app_drift`` parameter as the test-side injection point.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from incidents import common
from incidents.common import (DEPLOY_DRIFT_GRACE_HOURS, DependencyAlertBlind,
                              Incident, _fetch_deploy_compare, _parse_iso)

APP_DRIFT_SNAPSHOT_MAX_AGE_HOURS = 1  # host cron writes every 10 min
APP_DRIFT_SETTLE_MINUTES = 30  # auto-deploy needs a few minutes; see "settled"
_APP_DEPLOYED_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _app_snapshot_path() -> Path:
    from hermes_constants import get_hermes_home
    return get_hermes_home() / "incidents" / "coolify-apps.json"


def _app_drift_blind(reason: str, detail: str, *,
                     now: Optional[datetime] = None) -> Incident:
    """One incident saying the app-drift signal cannot see, not that all is well.

    Same reasoning as ``_deploy_drift_blind``: a producer that returns [] on
    every failure is indistinguishable from a healthy one with nothing to
    report. The id carries the UTC date so this repeats daily until someone
    acts rather than once ever.
    """
    now = now or common._now()
    return Incident(
        id=f"app-drift-blind:{reason}:{now.strftime('%Y-%m-%d')}",
        kind="deploy",
        title=f"Coolify app-drift signal is BLIND ({reason})",
        detail=(f"reason: {reason}\n{detail}\n"
                "Until this clears, 'no app drift' means 'cannot tell', not "
                "'every app is current'."),
        handoff=("check app_drift_incidents in incidents/sweep.py and the host's "
                 "/root/coolify-apps-snapshot.sh (ops/README.md)"),
    )


# Files no app serves or runs: notes for whoever works on the repo. Only these names,
# at any depth. Other ``*.md`` can be site content, and skipping it would hide a deploy.
_APP_INERT_NAMES = frozenset({"claude.md", "readme.md"})


def _app_relevant_files(files: Optional[list],
                        base_directory: Optional[str],
                        watch_paths: Optional[str]) -> Optional[list[str]]:
    """Which changed files this app actually watches, or None when unknown.

    Coolify apps watch a subset of their repo: ``watch_paths`` (one pattern per
    line, ``#`` comments skipped) when set, else their ``base_directory``
    subtree. ``files`` is the aggregate compare diff; GitHub omits it past ~300
    files, so a missing list is returned as None and the caller counts it as
    "unknown" rather than assuming the drift is inert — silence is the
    dangerous direction here. ``_APP_INERT_NAMES`` never count.
    """
    if files is None:
        return None
    names = [str(f.get("filename")) for f in files
             if isinstance(f, dict) and f.get("filename")
             and str(f["filename"]).rsplit("/", 1)[-1].lower() not in _APP_INERT_NAMES]
    patterns = [line.strip() for line in str(watch_paths or "").splitlines()
                if line.strip() and not line.strip().startswith("#")]
    if patterns:
        return [n for n in names
                if any(fnmatch.fnmatchcase(n, p.lstrip("/")) for p in patterns)]
    base = str(base_directory or "").strip().strip("/")
    if not base:
        return names
    return [n for n in names if n == base or n.startswith(base + "/")]


def _load_app_snapshot(snapshot: Optional[dict], snapshot_path: Optional[Path],
                       in_deployment: bool,
                       now: datetime) -> tuple[Optional[dict], list[Incident]]:
    """The snapshot when it is fresh enough to trust, else the reason it is not.

    Returns ``(snapshot, [])`` to carry on, ``(None, [blind])`` when the signal
    is blind and ``(None, [])`` when there is nothing to watch from.
    """
    if snapshot is None:
        path = snapshot_path or _app_snapshot_path()
        try:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(snapshot, dict):
                raise ValueError("snapshot is not an object")
        except (OSError, ValueError):
            if not in_deployment:
                return None, []
            return None, [_app_drift_blind(
                "no-snapshot",
                f"{path} is missing or unreadable — the host cron "
                "(/root/coolify-apps-snapshot.sh, ops/README.md) has not "
                "written it.",
                now=now)]

    generated = _parse_iso(snapshot.get("generated_at"))
    if generated is None:
        return None, [_app_drift_blind(
            "stale-snapshot",
            "the snapshot has no readable generated_at",
            now=now)]
    age_h = (now - generated).total_seconds() / 3600.0
    if age_h > APP_DRIFT_SNAPSHOT_MAX_AGE_HOURS:
        return None, [_app_drift_blind(
            "stale-snapshot",
            f"the snapshot is {age_h:.1f}h old (generated "
            f"{snapshot.get('generated_at')}); the host cron writes every 10 min",
            now=now)]
    return snapshot, []


def _commit_window(commits: list) -> tuple[Optional[datetime], Optional[datetime]]:
    """The oldest and newest commit timestamps in a compare payload's list."""
    oldest = None
    newest = None
    for c in commits:
        commit = c.get("commit") or {}
        ts = _parse_iso((commit.get("committer") or {}).get("date"))
        if ts is None:
            continue
        oldest = ts if oldest is None or ts < oldest else oldest
        newest = ts if newest is None or ts > newest else newest
    return oldest, newest


def _app_incident(app: dict, compare: dict, *, generated: datetime,
                  now: datetime, grace_hours: float) -> Optional[Incident]:
    """The behind-branch brief for one app, or None when the app is current.

    Everything from GitHub's verdict to the grace check lives here; the caller
    owns the snapshot, the compare cache and the per-app skip rules.
    """
    repo = str(app.get("repo") or "").strip()
    branch = str(app.get("branch") or "").strip()
    name = str(app.get("name") or app.get("uuid") or "unknown")
    uuid = str(app.get("uuid") or "")
    deployed = str(app.get("deployed_commit") or "").strip()

    status = str(compare.get("status") or "")
    if status in ("behind", "diverged"):
        return Incident(
            id=f"app-drift:{uuid}:{deployed}:{status}",
            kind="deploy",
            title=f"Coolify app '{name}' runs a commit that is not on {branch}",
            detail=(f"app: {name} ({uuid})\n"
                    f"repo: {repo}@{branch}\n"
                    f"deployed: {deployed} at {app.get('deployed_at') or 'unknown'}\n"
                    f"last deployment: {app.get('last_status') or 'unknown'} at "
                    f"{app.get('last_at') or 'unknown'}\n"
                    f"GitHub says this commit is '{status}' relative to {branch} — "
                    "it is running code that is NOT on the branch. Do not "
                    "redeploy over it before working out what it is."),
            handoff=("inspect the app's deployment in Coolify — it runs a commit "
                     f"that is not an ancestor of {branch}; find where it came "
                     "from before deploying"),
        )

    ahead_by = compare.get("ahead_by") or 0
    if status == "identical" or not ahead_by:
        return None

    relevant = _app_relevant_files(compare.get("files"),
                                   app.get("base_directory"),
                                   app.get("watch_paths"))
    if relevant is not None and not relevant:
        return None  # the drift does not touch this app

    commits = compare.get("commits") or []
    oldest, newest = _commit_window(commits)

    # settled: the snapshot must be well after the last merge, so an
    # auto-deploy that was about to land had time to be recorded. A
    # truncated commit list cannot pin the newest commit, so treat it as
    # settled.
    if newest is not None and len(commits) >= ahead_by:
        if generated - newest < timedelta(minutes=APP_DRIFT_SETTLE_MINUTES):
            return None

    auto_deploy = app.get("auto_deploy") is True
    if not auto_deploy and oldest is not None \
            and (now - oldest) < timedelta(hours=grace_hours):
        return None

    age = ("unknown" if oldest is None
           else f"{(now - oldest).total_seconds() / 3600:.1f}h")
    n_relevant = ("unknown (too many to list)" if relevant is None
                  else len(relevant))
    handoff = (
        "auto-deploy did not fire: check the app's Git source is the "
        "br41s-coolify GitHub App (not \"Public GitHub\"; ops/README.md), "
        "then Deploy it in Coolify"
        if auto_deploy else
        "manual-deploy app: deploy it in Coolify when ready")
    return Incident(
        id=f"app-drift:{uuid}:{deployed}",
        kind="deploy",
        title=f"Coolify app '{name}' is {ahead_by} commit(s) behind {branch}",
        detail=(f"app: {name} ({uuid})\n"
                f"repo: {repo}@{branch}\n"
                f"deployed: {deployed} at {app.get('deployed_at') or 'unknown'}\n"
                f"last deployment: {app.get('last_status') or 'unknown'} at "
                f"{app.get('last_at') or 'unknown'}\n"
                f"auto-deploy: {'on' if auto_deploy else 'off'}\n"
                f"files this app watches changed: {n_relevant}\n"
                f"oldest undeployed commit: {age} ago"),
        handoff=handoff,
    )


def _app_blind_incidents(blind_reasons: dict, now: datetime) -> list[Incident]:
    """One blind incident per reason, naming every app it covers."""
    out: list[Incident] = []
    for reason, refs in blind_reasons.items():
        listed = "\n  ".join(refs)
        if reason == "no-deployed-commit":
            detail = ("apps with no finished deployment carrying a commit sha:\n  "
                      + listed)
        else:
            status = reason.partition("-")[2]
            detail = f"the compare API refused (HTTP {status}) for:\n  " + listed
            if status in ("401", "403", "404"):
                detail += ("\nprivate repos need HERMES_DEPLOY_DRIFT_GITHUB_TOKEN "
                           "with Contents: read on them")
        out.append(_app_drift_blind(reason, detail, now=now))
    return out


def app_drift_incidents(*, snapshot: Optional[dict] = None,
                        compare_fn=None,
                        now: Optional[datetime] = None,
                        grace_hours: Optional[float] = None,
                        token: Optional[str] = None,
                        snapshot_path: Optional[Path] = None,
                        in_deployment: Optional[bool] = None) -> list[Incident]:
    """Flag each Coolify app whose running commit lags behind its branch.

    The watcher cannot reach Coolify itself — it runs LLM agents, so it must
    never hold a Coolify credential. The host cron writes what it sees into
    ``coolify-apps.json``; this reads that snapshot and asks GitHub's compare
    API per app, so the only credential in play is the (optional) GitHub token.

    Two gates keep a normal merge-then-deploy silent:
      * **settled** — the snapshot must be at least ``APP_DRIFT_SETTLE_MINUTES``
        newer than the newest undeployed commit, so an auto-deploy that was
        about to land had time to be recorded. A truncated commit list is
        treated as settled.
      * **grace** — a MANUAL app gets ``grace_hours`` from its oldest undeployed
        commit. An auto-deploy app gets no such slack: a settled drift means its
        auto-deploy did not fire.

    Dedup is on the deployed commit, so one stale deployment is one alert that
    goes quiet when the app is redeployed, not a fresh alert per merge.
    """
    now = now or common._now()
    if grace_hours is None:
        try:
            grace_hours = float(os.environ.get("HERMES_DEPLOY_DRIFT_GRACE_HOURS")
                                or DEPLOY_DRIFT_GRACE_HOURS)
        except ValueError:
            grace_hours = DEPLOY_DRIFT_GRACE_HOURS
    if in_deployment is None:
        in_deployment = common._BUILD_SHA_FILE.parent.is_dir()

    snapshot, blind = _load_app_snapshot(snapshot, snapshot_path,
                                         in_deployment, now)
    if blind:
        return blind
    if snapshot is None:
        return []

    generated = _parse_iso(snapshot.get("generated_at"))

    if token is None:
        token = (os.environ.get("HERMES_DEPLOY_DRIFT_GITHUB_TOKEN")
                 or os.environ.get("GITHUB_TOKEN")
                 or os.environ.get("GH_TOKEN") or "").strip()
    if compare_fn is None:
        compare_fn = lambda repo, base, head: _fetch_deploy_compare(
            repo, base, token, head=head)

    cache: dict = {}

    def _compare(repo: str, base: str, head: str):
        key = (repo, base, head)
        if key not in cache:
            try:
                cache[key] = compare_fn(repo, base, head)
            except DependencyAlertBlind as blind:
                cache[key] = blind
        result = cache[key]
        if isinstance(result, DependencyAlertBlind):
            raise result
        return result

    incidents: list[Incident] = []
    blind_reasons: dict[str, list[str]] = {}
    for app in snapshot.get("apps") or []:
        if not isinstance(app, dict):
            continue
        if app.get("build_pack") == "dockerimage":
            continue
        repo = str(app.get("repo") or "").strip()
        branch = str(app.get("branch") or "").strip()
        if "/" not in repo or not branch:
            continue
        if app.get("last_status") in ("queued", "in_progress"):
            continue
        name = str(app.get("name") or app.get("uuid") or "unknown")
        deployed = str(app.get("deployed_commit") or "").strip()
        if not _APP_DEPLOYED_SHA_RE.match(deployed):
            blind_reasons.setdefault("no-deployed-commit", []).append(name)
            continue
        try:
            compare = _compare(repo, deployed, branch)
        except DependencyAlertBlind as blind:
            blind_reasons.setdefault(f"api-{blind.status}", []).append(
                f"{repo} ({name})")
            continue
        if compare is None:
            continue  # transient; try again next hour

        incident = _app_incident(app, compare, generated=generated, now=now,
                                 grace_hours=grace_hours)
        if incident is not None:
            incidents.append(incident)

    incidents.extend(_app_blind_incidents(blind_reasons, now))
    return incidents
