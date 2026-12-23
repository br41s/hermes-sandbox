#!/bin/bash
# Back up the non-Hermes service data on the Netcup server (Coolify, Nuremberg) and
# mirror it to Google Drive next to the nightly Hermes zip.
#
# Runs as root ON THE HOST (not in a container): it reads the Docker volumes directly
# and uses `docker exec` only for the logical dumps. Dumps are staged in a root-only
# directory and uploaded by the host's own rclone (Debian package, root-owned binary)
# with a root-only config, so other projects' data never passes through the Hermes
# container, whose volume every agent can read and whose rclone binary and config live
# on that writable volume.
# /root/.config/rclone/backup.conf holds the same Drive OAuth stanza as the container's
# rclone.conf; revoking that OAuth client stops both.
#
# Coolify also uploads the three Postgres databases to R2 every night. It does not see
# the volumes below, and the incident watcher reads this Drive folder, so both stay.
#
# The Drive folder is reachable with the token the container also holds, and Google holds
# it, so the files go up encrypted with age (Brais, 2026-12-23, replacing the decision of
# 2026-10-06 to keep them plain). Only the public key is on this server; the private one is
# in the owner's password manager. The host's own 14 days stay plain and need no key.
#
# Why dumps and not a tar of a running database: a file copy of a live Postgres
# data directory is not guaranteed restorable. pg_dumpall, a forced Redis SAVE and
# SQLite's online backup API are.
set -euo pipefail
set -o noclobber

VOLUMES=/var/lib/docker/volumes
RCLONE="/usr/bin/rclone --config /root/.config/rclone/backup.conf"
# Public key every file is encrypted to before Drive, and age >= 1.3 (Debian's 1.2 cannot
# read a post-quantum key). Tried here, so a broken setup stops the run before any dump.
AGE=/usr/local/bin/age
RECIPIENT_FILE=/root/backup-recipient.txt
echo test | "$AGE" -R "$RECIPIENT_FILE" >/dev/null || { echo "age or its public key is missing" >&2; exit 1; }
STAMP=$(date -u +%Y%m%d-%H%M%S)
STAGE=/var/backups/volumes
OUT=$STAGE/$STAMP
mkdir -p "$OUT" && chmod 700 "$STAGE" "$OUT"

# Coolify names a database's container after its uuid. The file names are the ones
# VOLUME_BACKUP_DUMPS in incidents/sweep.py requires: change them together.
dump_pg() {  # container label
  docker exec "$1" sh -c 'pg_dumpall -U "${POSTGRES_USER:-postgres}" --clean --if-exists' \
    | gzip > "$OUT/$2-pg_dumpall.sql.gz"
}
dump_pg dvohhynzxxgjzqzcprsqe88h biglobster-eu-chatwoot-pgvector
dump_pg h37zud6pi0ener9906gooucz social-agenda-postgres
dump_pg pcffmkflmojnujjjcgtvw20e flywell-postgres

# Redis (chatwoot sessions/cache): force a snapshot and insist on Redis saying OK
# (redis-cli exits 0 on an auth error), then copy the RDB file.
reply=$(docker exec 5iuojkalzft8ocrli3l7lcns \
  sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning save' 2>&1 | tr -d '\r')
[ "$reply" = "OK" ] || { echo "redis SAVE did not return OK: $reply" >&2; exit 1; }
cp "$VOLUMES/redis-data-5iuojkalzft8ocrli3l7lcns/_data/dump.rdb" "$OUT/biglobster-eu-redis-dump.rdb"

# Chatwoot's uploaded files.
tar -C "$VOLUMES/zizhirxoo2p6azitnkr7rf4w_chatwoot-storage/_data" -czf "$OUT/chatwoot-storage.tar.gz" .

# The bl-site-package reference site, cliente.biglobster.top (SQLite in WAL mode): online
# backup API, then the rest of the volume. Since 2026-12-16 it is the Site Launch canary,
# pool app s-he6wun; the old reference app 7upzm0o1hdox8bivde1nwg6g is retired.
SITE=$VOLUMES/mwss5mzrfx0ku5xxn7hyvpbh-mwss5mzrfx0ku5xxn7hyvpbh-bl-site-data/_data
python3 - "$SITE/app.db" "$OUT/bl-site-app.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
ok = dst.execute("pragma integrity_check").fetchone()[0]
dst.close(); src.close()
sys.exit(0 if ok == "ok" else 1)
PY
tar -C "$SITE" --exclude='app.db*' -czf "$OUT/bl-site-data.tar.gz" .

# Every staged file must be non-empty and every gzip must decompress.
for f in "$OUT"/*; do
  [ -s "$f" ] || { echo "empty dump: $f" >&2; exit 1; }
  case $f in *.gz) gzip -t "$f" || { echo "corrupt gzip: $f" >&2; exit 1; } ;; esac
done
echo "== staged (root-only): $OUT"; ls -la "$OUT"; du -sh "$OUT"

# Encrypted copies, staged before anything is pruned from Drive: a failure here stops the
# run with Drive untouched. The names keep their own plus `.age`, which the watcher expects.
ENC=$STAGE/.encrypted-$STAMP
trap 'rm -rf -- "$ENC"' EXIT
mkdir -m 700 "$ENC"
for f in "$OUT"/*; do "$AGE" -R "$RECIPIENT_FILE" -o "$ENC/${f##*/}.age" "$f"; done

# Retention in Drive (Brais, 2026-11-25): keep 3, the oldest removed BEFORE the upload,
# because the 15 GB quota is shared with Gmail and Photos and counts trashed files too.
# Pruning to 2 first means a failed upload can never take Drive below 3-1 copies; only
# stamp-named directories count, and no stamp at all leaves it untouched. A failed
# listing or purge never stops tonight's upload (a full folder beats no off-host copy):
# it is remembered and fails the run at the end, so the host log says FAILED.
DRIVE_KEEP=3
prune_failed=0
drive_list=$($RCLONE lsf "hermesdrive:/VolumeBackups/" --dirs-only) || { echo "prune: lsf failed" >&2; prune_failed=1; drive_list=""; }
stamps=""
while read -r n; do
  n=${n%/}
  [[ $n =~ ^[0-9]{8}-[0-9]{6}$ ]] || continue
  stamps="$stamps$n"$'\n'
done <<<"$drive_list"
while read -r n; do
  [ -n "$n" ] || continue
  echo "prune drive: $n"
  $RCLONE purge "hermesdrive:/VolumeBackups/$n" --drive-use-trash=false || { echo "prune failed: $n" >&2; prune_failed=1; }
done <<<"$(printf '%s' "$stamps" | sort -r | tail -n +"$DRIVE_KEEP")"

# Off-host copy from the host itself; the container is not involved. `check` fails
# the run unless Drive holds every staged file with matching size and hash.
$RCLONE copy "$ENC" "hermesdrive:/VolumeBackups/$STAMP" --transfers 1
$RCLONE check "$ENC" "hermesdrive:/VolumeBackups/$STAMP" --one-way
echo "== drive: VolumeBackups/$STAMP verified"
$RCLONE lsl "hermesdrive:/VolumeBackups/$STAMP"

# Retention (Brais, 2026-11-25): 3 in Drive, oldest removed before the upload; 14 days
# on the host, after the upload verified (so a failing night never prunes). Coolify's
# R2 keeps 30 days of the databases. Only stamp-named directories are considered.
HOST_KEEP_DAYS=14
host_cutoff=$(date -u -d "$HOST_KEEP_DAYS days ago" +%Y%m%d)
for d in "$STAGE"/*/; do
  n=$(basename "$d")
  [[ $n =~ ^[0-9]{8}-[0-9]{6}$ ]] || continue
  if [ "${n:0:8}" -lt "$host_cutoff" ]; then echo "prune host: $n"; rm -rf -- "$STAGE/$n"; fi
done
echo "== retention: host keeps >= $host_cutoff, drive keeps $DRIVE_KEEP newest"
[ "$prune_failed" = 0 ] || { echo "Drive prune failed earlier; upload verified, Drive may hold more than $DRIVE_KEEP" >&2; exit 1; }
