"""── the BigLobster phone ─────────────────────────────────────────────────────
Hermes drives a Samsung Galaxy A07 over ``adb`` across Tailscale
(``HERMES_PHONE_ADB_ADDR``), and nothing else watches that link. A phone reboot
loses ``adb tcpip 5555``, a flat battery takes the whole phone down, and a
Tailscale blip drops the tunnel — all silently, until a tool call fails. This
signal connects once an hour and reads the phone's state, battery and ``/data``
usage, so any of those surfaces as an incident instead of a mystery.

``sweep()`` calls :func:`phone_health_incidents`, with its ``phone_health``
parameter as the test-side injection point.
"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime
from typing import Optional

from incidents import common
from incidents.common import Incident

PHONE_BATTERY_LOW_PERCENT = 30   # unplugged at or below this: brief (the phone runs ~2.5 days on a full battery)
PHONE_STORAGE_MIN_FREE_PERCENT = 10
PHONE_ADB_TIMEOUT_S = 20


def _run_adb(argv: list[str]) -> tuple[int, str]:
    """One ``adb`` call as hermes, with the volume's key (``$HERMES_HOME/.android``)."""
    from hermes_constants import get_hermes_home
    try:
        proc = subprocess.run(
            ["adb", *argv], capture_output=True, text=True, check=False,
            timeout=PHONE_ADB_TIMEOUT_S,
            env={**os.environ, "HOME": str(get_hermes_home())})
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except FileNotFoundError:
        return 127, "adb not found"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _state_line(text: str, limit: int = 80) -> str:
    """The first line of adb's output, cut to a title-sized length."""
    lines = text.strip().splitlines()
    return (lines[0].strip() if lines else "no output")[:limit]


def _battery_status(text: str) -> tuple[Optional[int], bool]:
    """``(level, charging)`` from ``dumpsys battery``; level is None if absent.

    Only the dump's own ``  level: N`` / ``  AC powered: ...`` lines count. The
    ``Sending ACTION_BATTERY_CHANGED: level:...`` history lines start with a
    timestamp, so the key must be the whole left side of the colon.
    """
    level: Optional[int] = None
    charging = False
    for raw in text.splitlines():
        key, sep, value = raw.strip().partition(":")
        if not sep:
            continue
        value = value.strip()
        if key == "level":
            try:
                level = int(value)
            except ValueError:
                level = None
        elif key in ("AC powered", "USB powered", "Wireless powered"):
            charging = charging or value.lower() == "true"
    return level, charging


def _data_use_percent(text: str) -> Optional[int]:
    """``Use%`` of the last ``df`` line (``... 95% /data``), or None."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    for field in lines[-1].split():
        if field.endswith("%"):
            try:
                return int(field.rstrip("%"))
            except ValueError:
                return None
    return None


def _offline_incident(addr: str, rc: int, text: str, now: datetime) -> Incident:
    """The one brief saying the phone cannot be reached (or adb is missing)."""
    date = now.strftime("%Y-%m-%d")
    if rc == 127:
        return Incident(
            id=f"phone-blind:no-adb:{date}",
            kind="phone",
            title="BigLobster phone signal is BLIND (adb not found)",
            detail=(f"addr: {addr}\nrc: {rc}\noutput: {text[:500]}\n"
                    "A phone reboot loses `adb tcpip 5555`; a dead battery does too."),
            handoff=("ops/phone.md: the container has no adb — rebuild the image "
                     "(Debian adb) and check HERMES_PHONE_ADB_ADDR"),
        )
    return Incident(
        id=f"phone-offline:{date}",
        kind="phone",
        title=f"BigLobster phone unreachable over adb ({_state_line(text)})",
        detail=(f"addr: {addr}\nrc: {rc}\noutput: {text[:500]}\n"
                "A phone reboot loses `adb tcpip 5555`; a dead battery does too."),
        handoff=("ops/phone.md runbook: after a phone reboot, USB + 'adb tcpip 5555'; "
                 "'unauthorized' → step 4"),
    )


def _battery_incident(level: int, now: datetime) -> Incident:
    """The brief for a phone running on a battery with nothing charging it."""
    return Incident(
        id=f"phone-battery-low:{now.strftime('%Y-%m-%d')}",
        kind="phone",
        title=f"BigLobster phone battery at {level}% and not charging",
        detail=(f"level: {level}%\nAC powered: false\nUSB powered: false\n"
                "Wireless powered: false\n"
                "If it runs flat, the adb link is lost until someone plugs it in "
                "by USB."),
        handoff="plug the phone into a charger (ops/phone.md)",
    )


def _storage_incident(use: int, now: datetime) -> Incident:
    """The brief for ``/data`` running out of room."""
    return Incident(
        id=f"phone-storage:{now.strftime('%Y-%m-%d')}",
        kind="phone",
        title=f"BigLobster phone storage {use}% full",
        detail=(f"/data is {use}% full; the sweep pages under "
                f"{PHONE_STORAGE_MIN_FREE_PERCENT}% free."),
        handoff="free space on the phone (screen recordings, app caches)",
    )


def _battery_brief(run, addr: str, now: datetime) -> Optional[Incident]:
    """The low-battery brief for one phone, or None when it is fine."""
    _rc, text = run(["-s", addr, "shell", "dumpsys", "battery"])
    level, charging = _battery_status(text)
    if level is not None and level <= PHONE_BATTERY_LOW_PERCENT and not charging:
        return _battery_incident(level, now)
    return None


def _storage_brief(run, addr: str, now: datetime) -> Optional[Incident]:
    """The low-storage brief for one phone, or None when it is fine."""
    _rc, text = run(["-s", addr, "shell", "df", "/data"])
    use = _data_use_percent(text)
    if use is not None and 100 - use < PHONE_STORAGE_MIN_FREE_PERCENT:
        return _storage_incident(use, now)
    return None


def phone_health_incidents(*, run=None, addr: Optional[str] = None,
                           in_deployment: Optional[bool] = None,
                           now: Optional[datetime] = None) -> list[Incident]:
    """Connect to the phone and brief when it is unreachable, low or full.

    ``run`` is the injection point (``run(argv) -> (rc, text)``); by default it
    shells out to ``adb`` with ``HOME`` pointed at the Hermes volume, where the
    phone's adb key lives. ``adb connect`` runs first because it is idempotent
    and re-establishes a link a Tailscale blip dropped.

    Outside the deployment (laptop, CI) with no injected ``run`` there is no
    phone to watch: return [].
    """
    if addr is None:
        # health: allow HX002 -- the image's boot section 8 already reads this Coolify var
        addr = os.environ.get("HERMES_PHONE_ADB_ADDR", "").strip()
    if not addr:
        return []
    if in_deployment is None:
        in_deployment = common._BUILD_SHA_FILE.parent.is_dir()
    if not in_deployment and run is None:
        return []
    now = now or common._now()
    if run is None:
        run = _run_adb

    run(["connect", addr])
    rc, state = run(["-s", addr, "get-state"])
    if rc != 0 or state.strip() != "device":
        return [_offline_incident(addr, rc, state, now)]

    incidents: list[Incident] = []
    for check in (_battery_brief, _storage_brief):
        incident = check(run, addr, now)
        if incident is not None:
            incidents.append(incident)
    return incidents
