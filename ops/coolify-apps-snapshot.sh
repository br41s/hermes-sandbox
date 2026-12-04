#!/bin/bash
# Snapshots every git-deployed Coolify app into a JSON file the Hermes incident
# watcher reads (app_drift_incidents in incidents/sweep.py). Run as root on the
# Coolify host; it reads Coolify's own Postgres (read-only SELECT) and writes the
# result into the Hermes data volume, so Hermes never needs a Coolify credential.
# The query selects no environment variables or secrets.
#
# Installed by hand as /root/coolify-apps-snapshot.sh (chmod 700) and scheduled by
# /etc/cron.d/coolify-apps-snapshot every 10 minutes as root:
#   */10 * * * * root /root/coolify-apps-snapshot.sh
#
# Check it with:  ssh netcup-nue 'head -c 300 /data/hermes/opt-data/incidents/coolify-apps.json'
# On any failure this exits non-zero and leaves the previous snapshot untouched;
# the watcher's staleness check (over 1h old) is then the alarm.
set -euo pipefail

target="${SNAPSHOT_PATH:-/data/hermes/opt-data/incidents/coolify-apps.json}"
tmp="$target.tmp"

docker exec -i coolify-db psql -U coolify -d coolify -tAq -v ON_ERROR_STOP=1 >"$tmp" <<'SQL'
SELECT json_build_object(
  'generated_at', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
  'apps', COALESCE(json_agg(row_to_json(t) ORDER BY t.name), '[]'::json))
FROM (
  SELECT a.uuid, a.name, a.git_repository AS repo, a.git_branch AS branch,
         a.base_directory, a.watch_paths, a.build_pack,
         s.is_auto_deploy_enabled AS auto_deploy,
         d."commit" AS deployed_commit,
         to_char(COALESCE(d.finished_at, d.updated_at), 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS deployed_at,
         l.status AS last_status,
         to_char(l.created_at, 'YYYY-MM-DD"T"HH24:MI:SS"Z"') AS last_at
  FROM applications a
  LEFT JOIN application_settings s ON s.application_id = a.id
  LEFT JOIN LATERAL (
    SELECT q."commit", q.finished_at, q.updated_at FROM application_deployment_queues q
    WHERE q.application_id = a.id::text AND q.status = 'finished' AND q.pull_request_id = 0
      AND q."commit" ~ '^[0-9a-f]{7,40}$'
    ORDER BY q.id DESC LIMIT 1) d ON true
  LEFT JOIN LATERAL (
    SELECT q.status, q.created_at FROM application_deployment_queues q
    WHERE q.application_id = a.id::text AND q.pull_request_id = 0
    ORDER BY q.id DESC LIMIT 1) l ON true
  WHERE a.deleted_at IS NULL AND a.build_pack <> 'dockerimage'
) t;
SQL

# A truncated or failed query must not replace a good snapshot with garbage.
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$tmp"
chown 10000:10000 "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$target"
