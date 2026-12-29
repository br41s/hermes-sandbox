# ops/ — the fork's own runbooks and security records

Deployment runbooks, incident write-ups and security procedures for
this fork. They live here, not in `docs/`, on purpose:

- **Upstream folded `docs/` into the public Docusaurus site** (`website/docs/`)
  in v2026.9.x. Anything left in `docs/` gets carried there by the merge's
  directory-rename detection, so our incident and security runbooks would end
  up published.
- **A directory upstream does not have never conflicts.** These files cost
  seven "file location" conflicts on the v2026.9.24 merge while they sat in
  `docs/`.

Keep new fork-only docs here (or in `tasks/` for plans), never in `docs/` or
`website/`. When a `tasks/` plan ships and still has lasting value, move it here
with a status header saying where the work landed:

- `design/` — design records for shipped subsystems
- `incidents/` — root-cause write-ups
- `security/` — security incidents and procedures
- `upstream-merge/` — the upstream-sync runbook and per-merge records

## Backups

Two scripts, two homes:

- **`backup-full.sh` runs from the volume; this directory holds the versioned copy.**
  The live file is `/opt/data/scripts/backup-full.sh`, run nightly by the default
  profile's cron job `3f6f866ce1af` (no agent) at 07:00 Bangkok, 01:00 in Spain, at nice 19:
  at 20:00 Bangkok it saturated the server during Ali's Spanish calling hours (2026-12-19). It zips `/opt/data` with `hermes backup`,
  shrinks it with `backup_slim.py`, and mirrors the newest to Cloudflare R2, `hermesr2:biglobster-backups/HermesBackups`,
  with `/opt/data/scripts/bin/rclone`. The zip excludes `backups/` itself.
  **R2 keeps 3, local keeps 2** (Brais, 2026-11-25). Once the new zip is built, slimmed and
  verified, the oldest zip in R2 goes **before** the upload. It only ever
  prunes to 2, so nights whose upload fails never leave fewer than 2 in R2. Local zips
  past the newest 2 are deleted only after `rclone check --one-way` (size + MD5) finds
  the newest one in R2. The script passes `--keep 0` so `hermes backup` prunes nothing
  itself. A zip over 3 GB prints a `WARN` (three of them get close to R2's free 10 GB).
  **2026-11-26**: every profile's `state.db` was moved to the compact search-index layout
  with `hermes sessions optimize-storage` (Hermes stopped 02:07-02:31 UTC, row counts and
  `quick_check` equal before and after; main 2,350 -> 866 MB, bl-shoroban 1,387 -> 475).
  Copies of the old files are in `/data/hermes/pre-optimize-20261125/` on the host.
  **`backup_slim.py`** (same directory, live copy `/opt/data/scripts/backup_slim.py`) drops
  what can be rebuilt: `.npm`, `.next` and pnpm caches, git checkouts (`checkouts/`, and
  `workspace/<dir>` that has a `.git`; `hermes backup` never included `.git`, so unpushed
  commits were not in the zip before either), `scratch*`/`tmp*` directories, and the
  `.mp4` files under `workspace/shorts` (finished videos are in Drive `Flow/` and on
  YouTube); `.env*`, `.git-credentials`, `*.key` and `*.pem` are kept wherever they are. It recompresses the rest with zstd and refuses, leaving the zip alone, unless
  the main `state.db`, `config.yaml` and `.env` are inside and not empty (even if gone from disk),
  every profile's `state.db`, `config.yaml`, `.env` and `cron/jobs.json` is inside, and every
  member's CRC matches; the script then deletes that zip and alerts. `hermes import` in the
  Hermes image (Python 3.14) reads it directly; a Mac's `unzip` cannot, use
  `python3.14 -m zipfile -e <zip> <dir>`.
  **The incident watcher checks the outcome** (`hermes_backup_incidents` in `incidents/backups.py`):
  the newest zip in R2 must be under 50h old. It is on top of the cron briefs for a failed or
  stalled run, and catches a job that was paused or removed.
  After editing `ops/backup-full.sh` or `ops/backup_slim.py`, copy it to the volume path as
  root and keep it `10000:10000`, or the next run fails on permissions.
  **2026-10-06**: `hermes backup` exits non-zero when a file vanishes between its scan
  and the archive (cron output pruned mid-run) but still writes the zip atomically; the
  script deleted that zip, so 7 of the 10 nights before the fix had no backup at all.
  It now keeps a zip that exists, says `Archive kept` in the log and passes
  `zipfile.testzip()`. Previous version saved as `backup-full.sh.bak-20261006`.
  **rclone: always via PATH (the shim), never as root by full path
  `/opt/data/scripts/bin/rclone`.** 2026-10-08..11: rclone, run as root, rewrote
  `/opt/data/.config/rclone/rclone.conf` on a token refresh and left it root:hermes 0600;
  `backup-full.sh` (user hermes) failed with `Failed to load config file ... permission
  denied` and four nightly Drive syncs were lost. Three layers now guard it:
  `docker/rclone-exec-shim.sh` (installed at `/opt/hermes/bin/rclone`, first on PATH) drops
  root to hermes before running the real binary; `docker/stage2-hook.sh` re-chowns
  `/opt/data/.config/rclone` to hermes at every boot; and `backup-full.sh` writes an
  unreadable config, with owner/mode and the fix (`chown hermes:hermes
  /opt/data/.config/rclone/rclone.conf` as root), into `last-offsite-sync.log` so the
  `OFF-HOST SYNC FAILED` alert carries it. Known gap: calling the real binary by full path as
  root bypasses the shim; the nightly pre-check catches that. The volume copy of
  `backup-full.sh` must be updated by hand (see above) for the pre-check to take effect.
- **`backup-volumes.sh` (this directory) runs as root on the host.** It dumps the
  other services' data (three Postgres via `pg_dumpall`, the Chatwoot Redis RDB, the
  bl-site-package reference site's SQLite via the online backup API, tars of Chatwoot's
  storage and the site's uploads; the Redis `SAVE` reply must be `OK`; every dump is size- and `gzip -t`-checked) into a root-only staging dir
  `/var/backups/volumes/<stamp>/` on the host, uploads it with the host's own `rclone`
  (`/usr/local/bin/rclone-r2`), and fails unless `rclone check` confirms every file in R2 by size
  and hash. It uses a root-only config `/root/.config/rclone/backup.conf` (the
  `[hermesr2]` stanza) to `hermesr2:biglobster-backups/VolumeBackups/<stamp>`. Other projects'
  data never touches the Hermes container or its volume, where every agent has file tools
  and the rclone binary itself is writable. The bucket is readable with the token the
  container holds, which is one reason the files go up encrypted (next section). Installed as `/root/backup-volumes.sh` on the host.
  **Scheduled nightly at 19:00 host time (Europe/Berlin)** by `/etc/cron.d/backup-volumes`
  through `backup-volumes-cron.sh` (this directory, installed as
  `/root/backup-volumes-cron.sh`), which appends one `OK` / `FAILED exit=N` line per run
  to `/var/log/backup-volumes.log` (logrotate weekly, 8 kept). Check it with
  `ssh netcup-nue 'tail -n 20 /var/log/backup-volumes.log'`. **The incident
  watcher checks the outcome** (`volume_backup_incidents` in `incidents/backups.py`): the
  newest dated folder in R2 must be under 50h old and hold the three Postgres dumps,
  or the Incidents topic gets a brief. A night whose final `rclone check` failed after
  the dumps had landed still shows only in this log. **Retention** (Brais,
  2026-11-25): 3 stamps in R2, the oldest purged before the upload once every
  staged dump has passed its checks; 14 days of stamps on the host, pruned only after that
  night's upload verified. All three dumps were restored from Drive into
  throwaway containers on 2026-11-05, row counts equal to live.
- **Coolify also uploads the three Postgres databases to R2** (`vps-db-backups`, 03:00 UTC,
  30 days). It does not cover the volumes above, and the watcher does not read it.

### In Cloudflare R2, encrypted; on the server, plain

Brais, 2026-12-23: the off-host copies moved from a free Google Drive account, which has no data
processing contract, to R2, and they go up encrypted (until then they were plain). Both scripts
encrypt each file with [age](https://age-encryption.org) to the public key in
`ops/backup-recipient.txt` and upload `<name>.age`. **The private key is only in Brais's password
manager**: neither this server nor Cloudflare can open the copies. Nobody else can either, so losing
it makes them useless. The server's own copies stay plain and need no key: 2 Hermes zips, 14 days of
dumps, and Coolify's 30 days of the databases in its own bucket.

- Without age or the key the scripts upload nothing and fail. They never fall back to a plain upload.
- **The bucket** is `biglobster-backups`, private, created with **European Union jurisdiction**, which
  cannot be changed later. An EU bucket answers only on its own endpoint, with `.eu.` in it. The API
  token has Object Read & Write on that bucket only. Both rclone configs hold the same section
  (`no_check_bucket` because such a token cannot create or look up buckets):

  ```ini
  [hermesr2]
  type = s3
  provider = Cloudflare
  access_key_id = ...
  secret_access_key = ...
  endpoint = https://<account id>.eu.r2.cloudflarestorage.com
  acl = private
  no_check_bucket = true
  ```

  In the container's `rclone.conf` it goes beside `[hermesdrive]`, which the Flow shorts still use.
- **The key is post-quantum (`age1pq1…`), which needs age 1.3 or later**; Debian trixie has 1.2.1 and
  refuses it. Use the official v1.3.2 `age-v1.3.2-linux-amd64.tar.gz` from the project's GitHub
  releases, sha256 `cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10`, checked
  before unpacking.
- **The host uploads with its own rclone v1.75.0**, `/usr/local/bin/rclone-r2` (root's, 0755), the version
  the container has. With Debian's 1.60.1 a test upload to the bucket got HTTP 501 on 2026-12-23. From the
  official `rclone-v1.75.0-linux-amd64.zip`, sha256
  `aa2804e08f48250e71009c727124b6341cd0288465804a9a09d14663cabafbaa`, checked before unpacking.
- **To install:** on the Hermes volume, `age` in `/opt/data/scripts/bin/`, and `backup-full.sh` with
  `backup-recipient.txt` in `/opt/data/scripts/`, all `10000:10000`. On the host, `age` in
  `/usr/local/bin/`, and `backup-volumes.sh` with `backup-recipient.txt` in `/root/`, all root's.
  Add the rclone section to the container's config last, just before the first run of
  `backup-volumes.sh`: the incident watcher reads R2 as soon as that section exists, and Drive until
  then. A Hermes from before that change reads Drive only, and would call the backup stale after 50h, so
  deploy it first.
- **The old copies in Drive are not touched by these scripts.** They stay there, plain, until someone
  deletes them.
- **To restore from R2**, on a computer that has the private key (`brew install age`), never on
  the server: `age -d -i key.txt -o backup.zip backup.zip.age`, then delete `key.txt`.
- **To change the key:** new pair, new `backup-recipient.txt` in both places. Keep the old private key
  until the last copy made with it is gone.

## Coolify app drift (every git-deployed app)

Every git-deployed app on the host (Lead Bot, biglobster-web, FlyWell, SocialAgenda,
grow-shop, bl-site-package, ...) can fall behind its branch unnoticed — the Lead Bot sat a
month behind in December 2026 because its auto-deploy never fired. A host cron snapshots
Coolify's Postgres (read-only, no env vars or secrets) into
`/data/hermes/opt-data/incidents/coolify-apps.json`; the watcher (`app_drift_incidents`)
compares each app's `deployed_commit...branch` on GitHub, counting only files the app
watches. Hermes never holds a Coolify credential.

Install by hand on the host: copy `ops/coolify-apps-snapshot.sh` to `/root/`, `chmod 700`
it, and create `/etc/cron.d/coolify-apps-snapshot` with the `SHELL`/`PATH` header from
`/etc/cron.d/backup-volumes` plus `*/10 * * * * root /root/coolify-apps-snapshot.sh`. Check
with `ssh netcup-nue 'head -c 300 /data/hermes/opt-data/incidents/coolify-apps.json'`.

Private repos (biglobster, FlyWell, SocialAgenda, experiencianatural-home) need
`HERMES_DEPLOY_DRIFT_GITHUB_TOKEN` (fine-grained, Contents: read) on the Hermes app, else a
daily `app-drift-blind:api-404`.

**Auto-deploy needs the app's Git source to be the `br41s-coolify` GitHub App**: an app
created as "Public GitHub" (`source_id=0`, no `repository_project_id`) never matches a push
webhook (`app/Http/Controllers/Webhook/Github.php`), so its auto-deploy silently never runs.

## Sites runner (pool restock)

`ops/sites-runner.py` keeps the Site Launch pool at 3 free instances, at most 10 on this server. It
runs as root from host cron because it holds a **Coolify API token**, which must never be in Hermes
(any default-profile agent with a terminal could read it). Every 5 minutes it asks Hermes for work
(`POST https://hermes.biglobster.top/api/bl/ops/pending`), creates the instance on Coolify with the
hand recipe (app from `br41s/bl-site-package` through the GitHub App, project `sites`, auto-deploy
off, `/app/data`, `TRUST_PROXY_HOPS=1`, `RENTAL_AUTOMATION_KEY` and the shared Turnstile widget's
`TURNSTILE_SITE_KEY`/`TURNSTILE_SECRET_KEY`, the secrets read from the Hermes container's
`BL_SITE_AUTOMATION_KEY` and `BL_SITES_TURNSTILE_SECRET`, and the shared SMTP relay
`RELAY_SMTP_*` from the runner's own config), waits until `/api/setup/status` answers `configured: false`, and reports
(`POST .../api/bl/ops/result`). Both calls are signed with `BL_OPS_RUNNER_SECRET`, which lives in
the Hermes app's Coolify env and in the runner's config only. A failed instance is never deleted: it
is reported with its app uuid and left for a look. Hermes decides and registers
(`hermes_cli/bl_site_ops.py`); the "Pedidos — barrido" job (every 10 minutes) alerts, once each, when the
runner has not checked in for 30 min, restock failed twice, the pool has been empty over an hour,
or the cap is reached. Every pool instance and bl-site profile is also probed hourly for "down"
(`incidents/site_probes.py` `registry_probes`), and `app_drift` flags one that lags its branch.
A `could not ask Hermes for work: HTTP Error 502` line right after a Hermes deploy is expected, not a
fault: the first boot, and about 20 minutes later the dashboard's self-restart onto the new dependency
generation (`agent.log`: «still pins dependency generation(s) … restarting»), each leave the panel
unreachable for a minute. The next run, 5 minutes later, takes the work (2026-12-20).

It also does the customer-domain step's work (`AGENT_RENTAL_SETUP.md` "The customer's own domain"),
queued by Hermes and handed out before any restock, still one task at a time:

- **`add_domain`** `{site_url, domain, www}`: finds the one Coolify app whose domains include that
  pool address (anything else, or two apps, is refused untouched), adds `https://<domain>` and,
  with `www`, `https://www.<domain>` plus `redirect: non-www`, keeps every domain it had, then
  restarts with `POST /applications/<uuid>/restart`, on every call, so a retry also restarts. It
  reports the app's domains. A `biglobster.top` name is refused, and so is a name any other app,
  or any application inside a Coolify service (`GET /services`), already serves: pointing at this
  server proves nothing, every site here does. A service list it cannot read refuses too.
  Hand-written Traefik files (`hook.biglobster.top`) are not in Coolify's API, so this check
  cannot see them; Hermes covers that before any task is queued: a domain that already points
  here when it is typed must prove ownership with a TXT record (`AGENT_RENTAL_SETUP.md`).
- **`set_turnstile`** `{site_url, site_key, secret}`: sets `TURNSTILE_SITE_KEY`/`TURNSTILE_SECRET_KEY`
  on that app (a widget other than the shared one) and restarts it. Coolify's answer is never
  forwarded, since the request carried the secret; Hermes drops the secret once it is handed out.

- **`create_chat_inbox`** `{order_id, company_name, customer_email, site_url, bot_webhook_url}`: the
  Chat Assistant's Chatwoot side (`hermes_cli/bl_connect/chat.py`). Chatwoot CE refuses a
  platform-app token on its account API, so the runner creates, through the Platform API, one
  service user of its own (`chatwoot-runner@biglobster.top`, shown as "BigLobster" in each
  customer's agent list), makes it administrator of the customer's account and takes its token
  for that run only. Then the account (found again by the custom attribute `bl_order_id`), the
  Agent Bot "BigLobster" pointed at `bot_webhook_url`, the website inbox for `site_url` with that
  bot, and the customer invited as administrator. A retry finds what an earlier run made. It
  reports `{account_id, inbox_id, website_token, base_url, agent_bot_token}`; Hermes keeps the bot
  token apart from the task (`bl_ops_state.json` `secrets`, 0600, never on `/estado`) until the
  bot's registry holds it. The log and the error text name the Chatwoot call and its status, never
  a body or a token.

- **`redeploy_app`** `{site_url, version}`: brings a FREE pool instance to a bl-site-package release
  that passed on the reference (Hermes's `redeploy_sweep`, below). The same `pool_app` check, and it
  also refuses an app that serves anything besides its pool address (a customer's site, or the
  reference `s-he6wun` with `cliente.biglobster.top`) and one whose `/api/setup/status` does not
  answer `configured: false` (a customer still on their pool address). It re-reads `main`'s `package.json` and
  refuses unless it is still `version` (a release merged meanwhile has not passed yet), then
  `POST /deploy?uuid=…`, polls `GET /deployments/<uuid>` until `finished` (15 min at most) and waits
  for `/api/setup/status` to answer `configured: false`. Coolify's deploy may start the new container
  before stopping the old one: Hermes must never be deployed that way (one Telegram token, two
  pollers), but a pool instance holds no bot and no customer. A refusal before the deploy call is
  reported `untouched`.

The phone receptionist's tasks (`voice.py`, E2 of the self-service plan): `create_phone_inbox`
makes a receptionist-only customer's Chatwoot account with only the «Teléfono» inbox;
`create_voice_flow` makes, in Dograh, the customer's Bearer credential, their OpenRouter provider
connection, copies of the template's tools and their flow, cloned from the template and published;
`set_voice_number` gives the customer a Twilio SIP user with `/opt/voz/sip_clientes.py alta
<profile>` (E3; `clave-nueva` when a retry finds the line made; `VOZ_SIP_CLIENTES=` moves the
script) and routes that user to the flow (refused, untouched, when Dograh already routes it to
another flow); the user and its password go back in the report, the password into Hermes's task
secrets only, and the log line says only ok or the error; `check_voice_test` counts the flow's phone calls of 10 s or
more since the number was set. All four find what an earlier attempt made and create only what is
missing.

**`connect_whatsapp`** `{order_id, account_id, profile, phone_number_id, waba_id, whatsapp_token,
workflow_id}` (`bl_connect/whatsapp.py`): checks the token and both ids at Meta, makes or updates the
number's inbox in that order's Chatwoot account, puts the Agent Bot on it when there is one and has
Chatwoot set the webhook. With a `workflow_id` it then turns on Meta's calls over SIP towards
`VOZ_TLS_HOST=` (`/etc/bl-sites-runner.env`, the same name as in `/opt/voz/.env`; without it calls
are reported `unavailable`), gives Meta's SIP password to `sip_clientes.py alta-whatsapp` on stdin and
routes that user in Dograh. A failure after Meta turned calls on turns them off again. The token
and the password never reach argv, the log or the report.

None of those deletes anything. These do, or undo, for a customer who cancelled
(`hermes_cli/bl_offboarding.py`, `AGENT_RENTAL_SETUP.md` "Removing a client"):

- **`switch_voice`** `{workflow_id, order_id, active}`: the customer's line in Dograh off or on again.
- **`delete_site`** `{site_url, coolify_uuid}`: deletes the Coolify app with its volume, waits until
  Coolify no longer lists it, then deletes `/root/backups/<s-xxxxxx>` (copies made by hand before an
  update: name that folder after the app, or the deletion misses it) and the app's Docker images. Refused unless one app serves that pool address, has that uuid, is
  built from bl-site-package and serves no other `biglobster.top` name; the reference never passes.
- **`delete_chat_account`** `{account_id, order_id}`: only an account whose `bl_order_id` is that
  order. The customer's users come off first (Chatwoot deletes a user left without accounts; it does
  not when the account goes), then the account with its conversations.
- **`delete_voice`** `{workflow_id, order_id, profile}`: only a flow whose name ends in `(<order_id>)`.
  Drops the line, deletes recordings and transcripts, empties the calls, the keys, the tools and the
  flow (the rows stay, as in `voz/olvido`), then `sip_clientes.py baja`. Waits while a call is open.

Something already gone counts as done, so a retry finishes. Hermes asks for them only after the
owner's button, but the runner cannot see that button, so it also stops at 5 of each kind in 24 h
(`/var/lib/bl-sites-runner/deletions.jsonl`, dates and ids only; unreadable means no deletion).

Updating the runner means copying `ops/sites-runner.py` and
`ops/dograh_voice.py` to `/root/` again (step 2 below); the cron entry stays.

**The free pool follows each release** (since 2026-12-16; pool apps have auto-deploy off, and on
2026-12-16 they sat on 1.38.1 while the chat widget needed 1.39.0). On the "Pedidos — barrido" job,
`bl_site_ops.redeploy_sweep` checks the gate: the Coolify snapshot above is under an hour old, the
reference app `s-he6wun` (`https://cliente.biglobster.top`) has its last deployment `finished` on a
commit whose `package.json` is `main`'s version, and its public `/api/setup/status` answers
`configured: true`. Then each `free` instance whose own last finished commit carries an older
version gets one `redeploy_app` task, once per version and one instance at a time (the rest stay
claimable), and is marked `updating` in
`bl_site_instances.json` so no order claims it mid-rebuild (it counts as free for restock). Done →
`free` again; refused untouched → `free` on its old version, alerted, retried at the next release;
any other failure or no report in 30 min → `broken`, alerted, and restock replaces it. `claimed`
and `broken` instances are never touched: customer sites follow bl-site-package's `RELEASE.md` step
7 by hand. The gate is "the reference runs it and is up", not the smoke test of `RELEASE.md` step 6.

Install by hand on the host:
1. `/etc/bl-sites-runner.env`, root 0600, with `BL_OPS_RUNNER_SECRET=<same as Hermes>`,
   `COOLIFY_TOKEN=<a Coolify API token>` with the `read`, `write`, `deploy` and `delete` abilities
   (without `delete`, a leaving customer's site and its volume stay when `/bajas` deletes them; found
   2026-12-23; the live token, "bl-sites-runner (netcup host cron)", expires on 2027-12-15), and for
   the Chat Assistant `CHATWOOT_URL=<Chatwoot's
   public origin, https>` and `CHATWOOT_PLATFORM_TOKEN=<a Platform App's token>` (Chatwoot super
   admin → Platform Apps → New), and `CHATWOOT_READER_USER_ID=<the id of «WhatsApp Bot Integration»>`,
   the Chatwoot user whose token the lead bot holds as `CHATWOOT_USER_API_TOKEN`: Chatwoot does not
   let an Agent Bot read messages, so that user is made administrator of every account, and without
   it the assistant receives a message and answers nothing (2026-12-26). Without the three Chatwoot
   lines every `create_chat_inbox`, `create_phone_inbox` and `connect_whatsapp` fails with a message naming them, and the order sweep retries and alerts. And the SMTP relay every
   new site sends through until its owner sets their own SMTP (bl-site-package `mailer.js`):
   `RELAY_SMTP_HOST=smtp-relay.brevo.com`, `RELAY_SMTP_PORT=2525` (this server drops 587 and
   465), `RELAY_SMTP_USER=<Brevo SMTP login>`, `RELAY_SMTP_PASS=<a Brevo SMTP key used for nothing
   else, so it can be revoked alone>`, `RELAY_SMTP_FROM=<an address on a domain authenticated in
   Brevo>`. All five or none: with some, `create_instance` fails naming the missing ones; with
   none, it logs that the new site has no mail. The relay is not in Hermes's env on purpose.
   Sites made before it get it by hand, the reference first:
   `python3 /root/sites-runner.py --add-relay https://cliente.biglobster.top`, then the pool
   addresses (it restarts each app; any bl-site-package app, and the site's own SMTP still wins).
   For the phone receptionist (`hermes_cli/bl_connect/voice.py`) also
   `DOGRAH_TEMPLATE_WORKFLOW_ID=<the template flow's id in Dograh>` (without it every
   `create_voice_flow` fails naming it); optional `DOGRAH_TELEPHONY_CONFIG_ID` (default `2`,
   «Asterisk netcup») and `DOGRAH_CONTAINER` (default `voz-api-1`).
2. Copy `ops/sites-runner.py` and `ops/dograh_voice.py` to `/root/`, `chmod 700` (the runner pipes
   `dograh_voice.py` into Dograh's container, with the task's secrets inside it, on stdin only).
3. `/etc/cron.d/bl-sites-runner` with the `SHELL`/`PATH` header from `/etc/cron.d/backup-volumes`
   plus `*/5 * * * * root /usr/bin/python3 /root/sites-runner.py >> /var/log/bl-sites-runner.log 2>&1`.
4. Check with `python3 /root/sites-runner.py --dry-run`: it asks for work and prints it.

## Owner status page (`/estado`)

`https://hermes.biglobster.top/estado` is the owner's read-only HTML status page (no JavaScript, no
network calls; it only reads local files under `HERMES_HOME`). It shows the incidents from the last
hourly watcher sweep (`incidents/last-sweep.json`, written by `incidents/sweep.py`), the Site Launch
pool and its host runner (`hermes_cli/bl_site_ops.py`), each site's last backup (`/opt/data/bl-site-backups/`), and paid orders still waiting for the
customer (`hermes_cli/bl_connect/notices.py`). It sits behind the panel's Nous login and must never
be added to the dashboard-auth public-path allowlist. Code: `hermes_cli/bl_status.py`.

## Owner control page (`/control`)

The panel's **Control** tab (`plugins/control`, a frame around `https://hermes.biglobster.top/control`) is the
owner's dashboard: what needs looking at, the last 30 days as bars, spend by day, the publishing switches, customers.
Everything on it is a link: a day opens `/control/dia`, a name `/control/perfil` or `/control/agente`, and the lists are
`/control/agentes`, `/control/metricas`, `/control/webs`, `/control/gasto` and `/control/ajustes`. Local files only, no JavaScript,
behind the panel login; never add it to the public-path allowlist. Pages and their order (`SECTIONS`) are in
`hermes_cli/bl_control_pages.py`, tables in `bl_control.py` (a new switch or limit is a line in `SWITCHES` or `LIMITS`),
bars in `bl_control_charts.py`.

**Agents are shown by project, not by store** (`bl_control.py` `Agent.group`): BigLobster's are those of `biglobster`,
`team` and the main store, whose housekeeping (its backup, the watchers, the phone's key: `_HOUSEKEEPING`, by name) goes under
«Hermes por dentro». It is only how the page shows them; YouTube's and Meta's keys live only in the main store, so its jobs
stay there. An agent's name opens `/control/instrucciones`: its prompt and its profile's `SOUL.md`.

**Switches and limits are changed on `/control/ajustes`**, in two steps (the second says what will happen: `EFFECTS` in
`bl_control_settings.py`), and count from the agent's next read without a restart.
`hermes_cli/bl_owner_settings.py` `SETTINGS` lists which and the values allowed; the choice is kept in
`/opt/data/owner_settings.json` with its history, and wins over Coolify until it is given back on the same page. So when a
switch or limit does not follow Coolify, look there. `plugins/shorts/_env.py` reads it for the shorts and the networks, and
`bl_owner_settings.service_value` for what acts for the whole service (the SEO mail, WhatsApp, Google's button); a new one
needs its reader to do the same. If the file cannot be read the switches stay quiet (`QUIET`), whatever Coolify says.
Keys stay in Coolify.

A hatched bar is a day nobody wrote down, never a good one. Runs come from each store's `executions.db`, which keeps its
newest 1,000, a few days for a busy store; `incidents/history.py` saves those counts every hour in
`incidents/history.json` with the incidents, the hourly look at each site and OpenRouter's spend of the day, for 120
days. Incidents, sites and spend have no days before that file's first sweep. A customer's site has its own daily check
(`bl_site_health_history.json` in the profile); its bar joins that with the hourly look, and a day with only the daily
check is pale green, because an outage at another hour would not be in it. The spend caps come from `incidents/last-sweep.json`.

It is read in the Webapp: `https://app.biglobster.top/#/control`, entry **Control** in its menu. The gateway
serves the same routes there, behind the Webapp's own sign-in. Boot copies `plugins/control/webapp/plugin.js` to
`/opt/data/desktop-plugins/bl-control/` (`boot_reconcile.place_app_page`), the only folder the Webapp loads plugins
from. If the entry is missing, look for `Control page` in the boot log, then in the app's Hermes Market > Plugins,
where it can be switched off. `/reglas` and `/bajas` save from there too: `bl_rental_webhook._StateLock` is a file
lock, because dashboard and gateway now both write the `bl_*.json` files. A deletion confirmed in the Webapp is carried
out by the dashboard's order sweep, within 10 minutes.

## Each project's metrics (`/control/metricas`)

What the web, Google, the shop, the messages, the networks, the blog and the AI bill did for biglobster.top and for each
customer: the last 30 days against the 30 before, any month (`?mes=2026-12`), or month by month (`?vista=meses`). Pages:
`hermes_cli/bl_control_metrics.py` (all projects) and `bl_control_project.py` (one). Figures: `hermes_cli/bl_metrics/`, one file
per site in `/opt/data/project-metrics/<host>.json`: daily sums and money, plus what is public (our posts, article titles, page
addresses, product names) and Google's own searches; never a person's data. **biglobster.top's history is kept for good, a
customer's 400 days** (Brais, 2026-12-29; `store.oldest`), and `bl_purge.py` deletes a customer's. A figure nobody counts says
why; it is never shown as 0.

| Figure | Where it comes from | Needs |
|---|---|---|
| Visits of biglobster.top | its own cookie-free counter (`src/visits.js` in that repo), sent every 10 min to `POST /api/bl/visits`, signed with `BL_RENTAL_WEBHOOK_SECRET` | nothing new |
| Visits of a customer | the same counter in their site (bl-site-package 1.56.0), read with the panel's password | their site updated, and the counter on (panel, first screen; new sites come with it on) |
| Pages opened, kind of origin, phone or computer | the same two counters, as separate sums of the day, never crossed | the site's counter from 2026-12-29 on (bl-site-package 1.57.0); earlier days have none |
| Google clicks, position, searches, pages, countries, devices | Search Console, with the accounts the weekly watch uses. The tables once a day; each whole month once, back to Google's 16 months | nothing new |
| Orders and forms of a customer | their site's panel API, with the profile's own password | a bl-site-package site; not WordPress |
| Products ordered | each order of a customer opened once, 60 a run; only product, units and price are kept | as above |
| Articles and their clicks | a customer's `/api/blog/posts`; ours, the two feeds. Clicks: Search Console's `/blog/` pages | nothing new |
| AI spend, outages | the hourly watcher's `incidents/history.json`, since 2026-12-27. Spend is per OpenRouter key: BigLobster's includes the projects that share its key | a customer: their own key, and a site the watcher probes |
| Orders and forms of BigLobster | the subjects of the notices its web e-mails to `hola@`, counted over IMAP by the script, headers only | Prospector's Gmail to receive that mail. The daily `TEST:` mail proves it; without one in 3 days the page says so |
| Chats | the lead bot counts them in Chatwoot (`scripts/whatsapp-lead-bot/src/stats.js`) and sends them every 3 h to `POST /api/bl/chat/stats`, signed with `BL_CHAT_REGISTRY_SECRET` | nothing new |
| Networks, and each post (30 days back, once a day; older ones keep their last figures) | Meta and YouTube, BigLobster's own accounts | the keys the shorts already use |

The collector runs inside `incident_sweep.sh`, after the sweep, at most every 6 hours. By hand, as the hermes user:
`.venv/bin/python -m hermes_cli.bl_metrics.collect`. What failed is on the page and in `project-metrics/last-run.log`.

## Deploy button (`/control/desplegar`)

The owner deploys from the panel or the Webapp, without the Mac: **Despliegues** shows what `main` has that is not
running, and asks to confirm. Hermes cannot restart itself, so the page only writes `/opt/data/deploy/request.json`;
`ops/hermes-deploy.py`, root's, once a minute on the host, does the rest and tells him on Telegram. It opens no port
and needs no new credential (the Coolify token is the sites runner's). What it refuses, and how it goes back, is in its
docstring. An agent with a terminal in the main profile could write that file too: it could only get a commit already
on `main` with its image published, 8 times a day at most, and the owner would be told (his choice, 2026-12-28, over
a code from his phone).

It waits for running jobs and for Coolify's queue with Hermes still up, up to 30 min, and reads the volume's file
tree and `state.db` before the stop, so the boot finds them in memory. Measured before it (2026-12-26/27, 11 deploys,
all clean exits): 3:29 to 6:19 without Telegram, and 12:23 once, of which 157 s behind another site's build.

Install by hand on the host:
1. `/etc/bl-sites-runner.env` must exist (above). Copy `ops/hermes-deploy.py` to `/root/`, `chmod 700`.
2. `python3 /root/hermes-deploy.py --check`: prints the running version and what is new, and acts on nothing.
3. `/etc/cron.d/hermes-deploy` with the `SHELL`/`PATH` header from `/etc/cron.d/backup-volumes` plus
   `* * * * * root /usr/bin/python3 /root/hermes-deploy.py >> /var/log/hermes-deploy.log 2>&1`.

A change to that file reaches the server only by copying it again. The Telegram group it writes to is `CHAT`
in it, out of the agents' reach: if the group moves, change it there too. Without the program, or if it stops,
the page says so and `scripts/deploy.sh` from the Mac still works; never run both at once.

## Server access

`ssh netcup-nue` (`62.83.91.62`, Debian 13) logs in as root with the key `~/.ssh/netcup-nue`
on Brais's Mac: Coolify needs root SSH, so `/etc/ssh/sshd_config.d/00-hardening.conf` sets
`PasswordAuthentication no` and `PermitRootLogin prohibit-password`.

- **Docker bypasses ufw.** `docker-user-firewall.service` runs
  `/usr/local/sbin/docker-user-firewall.sh`, which drops 8000/6001/6002 in the DOCKER-USER
  chain. Coolify's panel and API are therefore reached only through SSH:
  `ssh -N -L 8000:127.0.0.1:8000 -L 6001:127.0.0.1:6001 -L 6002:127.0.0.1:6002 netcup-nue`, then
  http://localhost:8000. All three ports are needed, or the panel says "Cannot connect to
  real-time service". Use `127.0.0.1`: port 6001 resets over IPv6 on the server.
- **Traefik files Coolify does not manage**, in `/data/coolify/proxy/dynamic/`:
  `hermes-webhooks.yaml` (`hook.biglobster.top` to `hermes:8644`), `coolify-webhooks.yaml`
  (`deploy.biglobster.top`, only `/webhooks/`, to Coolify for GitHub pushes) and
  `www-redirects.yaml` (301s for `www.`, since Coolify's own redirect is a 302).
  The two webhook routers name `tls: certResolver: letsencrypt` (since 2026-12-15; backups in
  `/root/traefik-backup-20261215/`): Cloudflare runs `biglobster.top` in **Full (strict)**, so a
  proxied name served with Traefik's default self-signed certificate answers Cloudflare 526.
  `www-redirects.yaml` keeps a bare `tls: {}` and verifies only because Coolify's apps already
  hold certificates for those `www.` names. A new hand-written router needs the resolver.
- **The Webapp (browser-hosted Desktop) at `app.biglobster.top`**, apart from the panel. The
  gateway serves it on `hermes:9120` when the service env has
  `HERMES_WEBAPP_PUBLIC_URL=https://app.biglobster.top` (boot pins main's `webapp:` block,
  `boot_reconcile.reconcile_webapp`; unset turns it off). It needs, once: a proxied Cloudflare
  record; `/data/coolify/proxy/dynamic/hermes-webapp.yaml`, a router for that host with
  `tls: certResolver: letsencrypt` to `http://hermes:9120` (copy `hermes-webhooks.yaml`); and,
  in the pod as hermes, `hermes webapp register --public-url https://app.biglobster.top`, which
  registers the Webapp's own Nous portal client (the panel's `HERMES_DASHBOARD_OAUTH_CLIENT_ID`
  is untouched) and needs the pod's Nous login. The gateway reads that client when it starts.
  Sign-in admits only the owner's Nous account, and whoever signs in gets the server's terminal.
- **`hermes.biglobster.top` is off the old dashboard since 2026-12-28: `ops/panel-switch.sh`** (`on` run that day; public checks right).
  Upstream is removing `hermes dashboard` (9119). The gateway mounts the same app on 9120, so the move is a route, not
  a port of our code. From the Mac, with this repo at the commit that is live:
  `ssh netcup-nue bash -s check < ops/panel-switch.sh`, then `on`; `off` goes back in seconds. No deploy, no restart.
  - `on` writes `hermes-panel.yaml` in the Traefik folder above: `/conectar`, `/api/bl/` and `/api/status` stay on the
    address, served by the gateway; every other path redirects to the same one on `app.biglobster.top`, because the
    Webapp's sign-in only works on its own host. It checks the answers through Traefik and undoes itself if one is wrong.
  - It also touches `/opt/data/panel-on-gateway`, which makes `scripts/bl_order_sweep.py` ask the gateway: the locks
    between the sweep and an open customer page are per process. **Run `on` only once the deployed image has that
    script** (`grep -c panel-on-gateway /opt/hermes/scripts/bl_order_sweep.py` in the pod says 1), or the sweep stays on 9119.
  - `/kanban`, the link the Explorador puts in Telegram, opens the app's own Kanban, on the same boards: comment, move to
    Ready to approve, archive to refuse. The app ships it switched off, once per browser, and lets no plugin switch it on;
    until then `plugins/control/webapp/plugin.js` shows how at that address. Its first visit opens the Default board: choose
    Explorador. The link is `/?abrir=kanban` because the app loses `#/kanban` when signing in or opening cold.
  - While it is on, the CRM (an address book; empty and enabled nowhere on 2026-12-28) and Cron tools tabs, which only
    the old dashboard has, are not reachable; `off` brings them back. The customers' pages are down whenever the gateway is, where before they had their own process.
  - The old process is off since 2026-12-28 (`HERMES_DASHBOARD=0` in Coolify, Brais's yes). `off` needs it: set the variable
    to 1 and, in the pod, `/command/s6-svc -u /run/service/dashboard`, before running it. `hermes:9119` inside the Docker network (`/api/delegate`, unused since 2026-12-16) goes with it.
- **Env values:** Coolify app env, never in a transcript. Secrets are runtime-only where
  possible, because build-time env becomes a Docker ARG.
