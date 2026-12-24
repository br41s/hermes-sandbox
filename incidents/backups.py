"""Off-server backup checks for the incident watcher: the host's volume dumps and Hermes's own
nightly zip, both judged by what is in Cloudflare R2."""
from __future__ import annotations

import json
import re
from datetime import datetime, UTC
from typing import Optional

from incidents.common import DependencyAlertBlind, Incident, _BUILD_SHA_FILE, _now


# The Netcup host's nightly dump (ops/backup-volumes.sh via /etc/cron.d, 19:00 Europe/Berlin)
# runs outside the container, so no cron store records it. What the container
# can see is the result: a dated folder in Cloudflare R2, through the same rclone and remote the
# Hermes nightly backup uses.
VOLUME_BACKUP_REMOTE = "hermesr2:biglobster-backups/VolumeBackups"
# Where the copies went until R2 (Brais, 2026-12-23). Read only while rclone.conf has no
# [hermesr2] section, so neither the deploy nor the switch on the server raises a false alarm.
VOLUME_BACKUP_REMOTE_BEFORE_R2 = "hermesdrive:/VolumeBackups"
VOLUME_BACKUP_STALE_HOURS = 50  # two missed nights, plus slack
# The Postgres dumps the script always writes (Chatwoot, SocialAgenda, FlyWell); smallest
# was 32 KB on 2026-10-08, so a few bytes means the dump did not happen.
VOLUME_BACKUP_DUMPS = (
    "biglobster-eu-chatwoot-pgvector-pg_dumpall.sql.gz",
    "social-agenda-postgres-pg_dumpall.sql.gz",
    "flywell-postgres-pg_dumpall.sql.gz",
)
VOLUME_BACKUP_MIN_BYTES = 1024
# rclone creates the dated folder before the last dump lands; a sweep during the upload
# would see a partial folder, so a folder this young is not judged for completeness yet.
VOLUME_BACKUP_SETTLE_HOURS = 1
_STAMP_FORMAT = "%Y%m%d-%H%M%S"  # backup-volumes.sh: date -u +%Y%m%d-%H%M%S


def _rclone_lsjson(remote_path: str) -> Optional[list]:
    """``rclone lsjson`` of one remote path. Same three outcomes as ``_fetch_gist_file``:
    the listing, None (rclone's own "temporary error", exit 5, or a timeout: stay quiet),
    or ``DependencyAlertBlind`` carrying rclone's exit code (no binary or config, an
    expired token, a missing folder: someone must act)."""
    import subprocess

    from hermes_constants import get_hermes_home
    home = get_hermes_home()
    rclone = home / "scripts" / "bin" / "rclone"  # what ops/backup-full.sh uses
    conf = home / ".config" / "rclone" / "rclone.conf"
    if not rclone.is_file() or not conf.is_file():
        raise DependencyAlertBlind(127, f"{rclone} or {conf} is missing")
    try:
        res = subprocess.run([str(rclone), "--config", str(conf), "lsjson", remote_path],
                             capture_output=True, encoding="utf-8", errors="replace",
                             timeout=120, check=False)
    except subprocess.TimeoutExpired:
        return None
    except OSError as exc:  # present but not executable, or the like
        raise DependencyAlertBlind(126, f"cannot run {rclone}: {exc}") from exc
    if res.returncode == 5:
        return None
    if res.returncode != 0:
        last = (res.stderr.strip().splitlines() or ["no output"])[-1]
        raise DependencyAlertBlind(res.returncode, f"rclone lsjson {remote_path}: {last[:300]}")
    try:
        listing = json.loads(res.stdout or "[]")
    except ValueError:
        return None
    return listing if isinstance(listing, list) else None


def _volume_backup_remote() -> str:
    from hermes_constants import get_hermes_home
    conf = get_hermes_home() / ".config" / "rclone" / "rclone.conf"
    try:
        lines = conf.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return VOLUME_BACKUP_REMOTE  # _rclone_lsjson reports the missing or unreadable file
    if any(line.strip() == "[hermesr2]" for line in lines):
        return VOLUME_BACKUP_REMOTE
    return VOLUME_BACKUP_REMOTE_BEFORE_R2


def volume_backup_incidents(*, folders: Optional[list] = None,
                            newest_files: Optional[list] = None,
                            in_deployment: Optional[bool] = None,
                            now: Optional[datetime] = None) -> list[Incident]:
    """Raise when the host's nightly volume dump has not landed off the server.

    The cron wrapper writes OK/FAILED to /var/log/backup-volumes.log on the host and
    nothing reads it, so a broken night was findable but never reported. This reads the
    outcome instead: the newest dated folder must be under ``VOLUME_BACKUP_STALE_HOURS``
    old and hold every Postgres dump. The id carries the newest folder's name, so one
    stall is one brief.

    Gap, by design: a run whose final ``rclone check`` failed after the dumps had landed
    reads as healthy here. The host log stays the record for that.

    ``folders`` / ``newest_files`` are lsjson entries, injected by tests. Outside the
    deployment return [] without running rclone.
    """
    now = now or _now()
    blind = None
    remote = VOLUME_BACKUP_REMOTE
    if folders is None:
        if in_deployment is None:
            in_deployment = _BUILD_SHA_FILE.parent.is_dir()
        if not in_deployment:
            return []
        remote = _volume_backup_remote()
        try:
            folders = _rclone_lsjson(remote)
        except DependencyAlertBlind as exc:
            blind = exc
        if folders is None and blind is None:
            return []
    if blind is not None:
        return [Incident(
            id=f"volume-backup-blind:{blind.status}:{now.strftime('%Y-%m-%d')}",
            kind="volume_backup",
            title=f"Volume backup check is BLIND (rclone exit {blind.status})",
            detail=(f"{blind.detail}\nUntil this clears, 'no backup alert' means "
                    "'cannot tell', not 'the host backed up'."),
            handoff=("check the rclone remote with ops/backup-full.sh's binary and config; "
                     "on the host (ssh netcup-nue): `tail -n 20 /var/log/backup-volumes.log`"),
        )]

    stamps = []
    for entry in folders:
        if not isinstance(entry, dict) or not entry.get("IsDir"):
            continue
        try:
            when = datetime.strptime(str(entry.get("Name")), _STAMP_FORMAT)
        except ValueError:
            continue
        stamps.append((when.replace(tzinfo=UTC), entry["Name"]))
    handoff = ("on the host (ssh netcup-nue): `tail -n 20 /var/log/backup-volumes.log` and "
               "`cat /etc/cron.d/backup-volumes`; ops/README.md, backup-volumes.sh")
    if not stamps:
        return [Incident(
            id="volume-backup-stale:none", kind="volume_backup",
            title="Host volume backup: no dated folder off the server",
            detail=f"{remote} holds no YYYYMMDD-HHMMSS folder.",
            handoff=handoff)]

    newest_at, newest = max(stamps)
    age_h = (now - newest_at).total_seconds() / 3600.0
    if age_h >= VOLUME_BACKUP_STALE_HOURS:
        return [Incident(
            id=f"volume-backup-stale:{newest}", kind="volume_backup",
            title="Host volume backup has not run",
            detail=(f"newest folder: {remote}/{newest}, {age_h:.0f}h old\n"
                    f"threshold: {VOLUME_BACKUP_STALE_HOURS}h\n"
                    "The host cron logs OK/FAILED on the host only; nothing else reports it."),
            handoff=handoff)]
    if age_h < VOLUME_BACKUP_SETTLE_HOURS:
        return []

    if newest_files is None:
        try:
            newest_files = _rclone_lsjson(f"{remote}/{newest}")
        except DependencyAlertBlind:
            newest_files = None  # the folder was listed a moment ago: treat as transient
        if newest_files is None:
            return []
    # Encrypted dumps end in .age; folders from before 2026-12-23 hold them plain.
    sizes = {str(e.get("Name")).removesuffix(".age"): e.get("Size")
             for e in newest_files if isinstance(e, dict)}
    missing = [n for n in VOLUME_BACKUP_DUMPS
               if not isinstance(sizes.get(n), (int, float))
               or sizes[n] < VOLUME_BACKUP_MIN_BYTES]
    if not missing:
        return []
    return [Incident(
        id=f"volume-backup-incomplete:{newest}", kind="volume_backup",
        title="Host volume backup is incomplete",
        detail=(f"{remote}/{newest} is missing or has an empty: "
                f"{', '.join(missing)}"),
        handoff=handoff)]


# What ops/backup-full.sh uploads each night, named after its start time (UTC in the container).
HERMES_BACKUP_REMOTE = "hermesr2:biglobster-backups/HermesBackups"
HERMES_BACKUP_STALE_HOURS = 50  # two missed nights, plus slack
_HERMES_BACKUP_RE = re.compile(r"hermes-backup-(\d{8}-\d{6})\.zip\.age")
_RCLONE_DIR_NOT_FOUND = 3


def hermes_backup_incidents(*, files: Optional[list] = None,
                            in_deployment: Optional[bool] = None,
                            now: Optional[datetime] = None) -> list[Incident]:
    """Raise when no recent copy of Hermes itself is off the server.

    A run that fails or stalls is a cron brief already (``cron_failure_incidents``,
    ``cron_stale_incidents``). Neither sees a job that was paused or removed, nor a run
    recorded as OK whose zip is not in R2, so this reads the outcome: the newest zip must be
    under ``HERMES_BACKUP_STALE_HOURS`` old. The id carries its name, so one stall is one brief.

    rclone refusing for any reason but a missing folder stays quiet here:
    ``volume_backup_incidents`` reads the same remote and reports that once for both.

    ``files`` are lsjson entries, injected by tests. Outside the deployment return []
    without running rclone.
    """
    now = now or _now()
    if files is None:
        if in_deployment is None:
            in_deployment = _BUILD_SHA_FILE.parent.is_dir()
        if not in_deployment:
            return []
        try:
            files = _rclone_lsjson(HERMES_BACKUP_REMOTE)
        except DependencyAlertBlind as exc:
            if exc.status != _RCLONE_DIR_NOT_FOUND:
                return []
            files = []
        if files is None:
            return []

    stamps = []
    for entry in files:
        match = _HERMES_BACKUP_RE.fullmatch(str(entry.get("Name"))) if isinstance(entry, dict) else None
        if not match:
            continue
        try:
            when = datetime.strptime(match[1], _STAMP_FORMAT)
        except ValueError:
            continue
        stamps.append((when.replace(tzinfo=UTC), entry["Name"]))
    handoff = ("in the container: `/opt/data/backups/last-backup.log` and `last-offsite-sync.log`; "
               "is the backup-full.sh cron job (default store) still enabled?; "
               "ops/README.md, backup-full.sh")
    if not stamps:
        return [Incident(
            id="hermes-backup-stale:none", kind="hermes_backup",
            title="Hermes backup: no copy off the server",
            detail=f"{HERMES_BACKUP_REMOTE} holds no hermes-backup-*.zip.age.",
            handoff=handoff)]

    newest_at, newest = max(stamps)
    age_h = (now - newest_at).total_seconds() / 3600.0
    if age_h < HERMES_BACKUP_STALE_HOURS:
        return []
    return [Incident(
        id=f"hermes-backup-stale:{newest}", kind="hermes_backup",
        title="Hermes backup has not reached R2",
        detail=(f"newest copy: {HERMES_BACKUP_REMOTE}/{newest}, {age_h:.0f}h old\n"
                f"threshold: {HERMES_BACKUP_STALE_HOURS}h"),
        handoff=handoff)]
