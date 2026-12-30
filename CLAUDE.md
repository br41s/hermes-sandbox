# Hermes Sandbox — Claude Code Instructions

Brais's fork of [NousResearch/hermes-agent](https://github.com/nousresearch/hermes-agent),
running in production as the COO for BigLobster and its customers. Repo: `br41s/hermes-sandbox`.

Extends the workspace `CLAUDE.md`. Rules here are fork- and deployment-specific only.

**This repo is the control plane for the other projects.** Changes here can affect
FinView, biglobster, grow-shop and every other repo Hermes touches. Treat production
changes accordingly.

## Upstream guide — read on demand, never whole

`AGENTS.md` (1,434 lines) is upstream's core development guide, written by NousResearch
contributors for people working on hermes-agent itself. Read the relevant section when a
task touches that subsystem; do not read it front to back.

| Working on | Read in AGENTS.md |
|---|---|
| A model tool | `## Adding New Tools`, `## Toolsets` |
| Plugins or skills | `## Plugins`, `## Skills`, `## Curator (skill lifecycle)` |
| Agent loop / prompts | `## AIAgent Class (run_agent.py)` |
| CLI or TUI | `## CLI Architecture`, `## TUI Architecture` |
| Config or env | `## Adding Configuration` |
| Scheduled jobs | `## Cron (scheduled jobs)` |
| Profiles | `## Profiles: Multi-Instance Support` |
| Tests | `## Testing` |
| Anything surprising | `## Known Pitfalls` |

Skip `## Contribution Rubric` unless opening an upstream PR — we run a fork.

## Two invariants — apply to every change

- **Per-conversation prompt caching is sacred.** A long-lived conversation reuses a cached
  prefix every turn. Anything that mutates past context, swaps toolsets, or rebuilds the
  system prompt mid-conversation invalidates the cache and multiplies cost. The only
  exception is context compression.
- **The core is a narrow waist; capability lives at the edges.** Every core tool is sent on
  every API call. New capability goes in a plugin or skill unless there is a concrete
  reason it cannot.
- **Our capability never patches an upstream file (Brais, 2026-12-10).** The goal is upstream
  as a dependency: every upstream file we patch is a merge conflict with a ~680-commit/day
  upstream, and a patch in a hub module widens CI (fork tools listed in `tools/registry.py`
  made every fork-only PR run the full ~30-min suite). Add tools, hooks, routes and commands
  through upstream's plugin API (`hermes_cli/plugins_context.py`, ~38 `register_*`, ~40
  hooks): a bundled `plugins/<name>/` with `kind: backend` loads on every profile, like
  `plugins/shorts` and `plugins/bl_site`. When no hook fits, or the fix is a core bug, open an
  upstream PR and keep the fork patch only until it lands; say in our PR why a core patch was
  unavoidable. `git diff --diff-filter=A $(git merge-base HEAD upstream/main)` lists our files.

## How Hermes manages the other projects

**A customer or project is a Hermes profile.** Native profiles (`hermes_cli/profiles.py`)
give per-profile isolated memory, workspace, git credentials, skills and cron. We do not
build a namespacing layer on top. Live profiles: `default`, `grow-shop` (real client),
`team` (BigLobster's internal roles moved off the Buzz fleet from 2026-11-15; topic 9014;
plan in the workspace's `tasks/buzz-to-hermes-migration.md`), and the `hermes-*` role profiles.
A new profile needs `hermes profile create <name>` in the pod before the deploy that ships
its `docker/profiles/<name>/`: boot only acts on profiles that already have a `SOUL.md`, and
never replaces one, so the bundled SOUL is copied over the default by hand once.

**Prospector's inbox is a script, not an agent** (`growth/inbox.py`, job "Prospector — bandeja" in the
`team` store, since 2026-11-16). The Gmail app password (`PROSPECTOR_GMAIL_APP_PASSWORD`, Coolify, pinned
into the `team` `.env` only) can send mail, so no LLM ever reads the inbox. Mail from strangers is
prompt-injection input. Do not hand the inbox to an agent or a tool, and keep the password in
`_ALWAYS_STRIP_KEYS`. Sending is not ported; if it ever is, the approval must check the sender's
Telegram user id. `BIGLOBSTER_SETUP.md` "Prospector — bandeja".

Profile-scoped delegation runs in a **subprocess** with `HERMES_HOME=<profile home>` — the
web server is pinned to `default`, and in-process env mutation would race.

**Multiplex is on: one gateway serves every profile, bound topics run in-process.**
It is upstream's default, not a fork pin (stage 3 step 4): config.yaml carries
`gateway.multiplex_profiles: true` and upstream treats unset as on. An explicit `false` is
retired: boot rewrites it to `true` (`normalize_retired_multiplex_false`), because upstream
does so only when nothing blocks multiplex and would otherwise leave the file at `false`
with a standalone gateway. Boot
(`hermes_cli/fork_ext/boot_reconcile.py`) still writes one `gateway.profile_routes` entry
per bound topic. Multiplex shipped once before, on 2026-09-28, and silenced Telegram. Under multiplex every allow/deny list is
read from the profile's secret scope only (`gateway/platforms/_shared.py`
`platform_gate_env`), never `os.environ`. Upstream builds the launch profile's scope from
`/opt/data/.env`, but `TELEGRAM_ALLOWED_USERS`, `TELEGRAM_GROUP_ALLOWED_CHATS` and
`TELEGRAM_BOT_TOKEN` live only in the Coolify app's env. So the adapter logged `Blocked
unauthorized user` for every sender, and default-profile cron failed `platform 'telegram'
not configured/enabled`.

`hermes_cli/fork_ext/process_env_scope.py` fixes that. With
`HERMES_FORK_SCOPE_PROCESS_ENV=1`, set in the Dockerfile, the launch profile's scope
falls back to the env it was launched with, frozen when multiplex turns on; `.env` still
wins, and no secondary sees it. Never copy `TELEGRAM_BOT_TOKEN` into a profile: a satellite
holding its own token is a fatal duplicate credential.

**There is no config lever to turn multiplex off any more; rollback is a code revert and a
redeploy.** The fork's opt-out (`fork_ext/multiplex.py`) and the boot pins went in stage 3
step 4. A topic bound to a profile in `group_topics` that no `gateway.profile_routes` entry
routes is dropped with a warning (`TelegramAdapter._drop_unrouted_bound_topic`), never
answered by the default profile; a topic bound since the last boot stays quiet until the
next one generates its route. The read-only probe stays the health check for the launch
scope, after any change to the service env or a revert. `docker exec` lacks `/command` on its PATH,
and `with-contenv` needs it:
`/usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes env PYTHONPATH=/opt/hermes /opt/hermes/.venv/bin/python -m hermes_cli.fork_ext.process_env_scope --check`.
It must say `VERDICT: OK`. It also lists jobs in `profiles/*/cron/jobs.json`, which the gateway
ticks whether multiplex is on or off (`gateway/run.py` `_cron_tick_profile_homes`). Then prove
it with a plain message in General; tests alone passed both stages the first time.

### Cron jobs with a workdir inject that repo's context file

`tools/cronjob_tools.py` — a job with `workdir` set injects the project context file from
that directory into its system prompt, and points terminal/file/code_exec at it.

Resolution order (`agent/prompt_builder.py` `build_context_files_prompt`), **first type
found wins, only one type loads**:

1. `.hermes.md` / `HERMES.md` — walks up to the git root
2. `AGENTS.override.md` / `AGENTS.md` / `agents.md` — every directory from the git root
   down to cwd, one file per directory (override first), all of them loaded
3. `CLAUDE.md` / `claude.md` — cwd only
4. `.cursorrules` / `.cursor/rules/*.mdc` — cwd only

Consequences to hold in mind:

- **Editing another repo's `CLAUDE.md` changes what Hermes injects into jobs run there.**
  A large project doc lands in that job's cached prefix on every turn — see the caching
  invariant above.
- `.claude/rules/` is a **Claude Code** mechanism. Hermes does not read it. A repo split
  into a lean `CLAUDE.md` plus rules gives Hermes only the lean core; it must use its file
  tools for the rest. This is deliberate for FinView.
- In this repo, `AGENTS.md` outranks `CLAUDE.md`, so **this file is inert to the Hermes
  runtime** — it is read by Claude Code only. Adding a `.hermes.md` here would not be:
  it would outrank AGENTS.md and change the agent's own context. Don't, without a reason.

### One cron job at a time per profile; profiles run side by side

Since stage 3 step 5 (`ops/multiplex-stage3-plan.md`), every cron job runs on upstream's
**per-profile** parallel pool, which boot sizes to `cron.max_parallel_jobs: 1` on every
named profile (`hermes_cli/fork_ext/config_pins.py` `PROFILE_OVERRIDES`, applied by `boot_reconcile.py`). A profile's
jobs stay serial and in submit order; different profiles run at the same time. Main is
not pinned: its jobs (backups, the incident watcher, the Infographic Engineer's `workdir`
runs, each in its own checkout) run unbounded. Both webhook entry points queue a profile's
job on the same pool, behind its tick jobs (`cron/fork_ext/dispatch.py`).

Before the widening, the fork's own single-thread lane held every profile and `workdir`
job, and a slow run blocked all the others. On 2026-09-12 a 38-minute auditor run held it while the BigLobster Gap Hunter
(`ce583d11dedd`) sat silent for 20+ minutes, which read on Telegram exactly like a crash.
**Within one profile that can still happen**: a queued run sits in `claimed` with no log
output, indistinguishable from a dead one.

Widening moves the risk rather than removing it. **Spend lands at once**: content jobs
share one OpenRouter key and weekly limit, and several profiles running together reach it
sooner (it 402'd the auditor for a day once). **Pod load stacks**: agent loops, `git clone
--local` checkouts and MCP stdio servers pile up in one container with no liveness probe.
So **bounding each agent still matters**. Upstream's agent loop is unlimited by default
since v2026.8.31; cron takes its cap from `agent.max_turns`, which boot pins to 90 on main
and every profile (`config_pins.py` `OVERRIDES`). The ceiling is ~90 tool calls, and a
job's queue must fit inside it; `auditor.pending`'s `DEFAULT_LIMIT` exists for exactly that.

**Every cron agent run also has a wall-clock ceiling: `HERMES_CRON_MAX_RUNTIME`,
default 1800s, `0` = off** (`cron/fork_ext/max_runtime.py`). The 600s inactivity
watchdog cannot catch a hung model call: a waiting stream refreshes the activity
clock every 30s. On 2026-09-29 an `auditor-review` run hung after its fourth model
call and held the fork's old single-thread lane for 95 minutes, with nothing logged. `merge-on-green` and a
rental's Product Sheet Writer queued behind it, and the auditor looked down. At the
ceiling the run dumps every thread's stack to the log, is interrupted and fails,
and the profile's pool moves on. A job that legitimately needs longer is a job to split, not
a reason to raise the ceiling for everyone.

**Each model call has its own, tighter deadline: `request_timeout_seconds`** (600s
for OpenRouter, 420s on the auditor, pinned in `config_pins.py`). It bounds the whole
call, streaming or not (`_StreamingCall._kill_at_deadline`, `_InlineRequest._on_deadline`),
because OpenRouter can trickle real chunks forever: on 2026-09-30 three
`auditor-review` runs each sat in one stream until the 1800s ceiling, the last chunk
arriving 1s before it. Neither the per-read httpx timeout nor the stale detector,
which measures the gap *between* chunks, can see that. Past the deadline the call
fails as a retryable timeout and the turn loop retries or falls back. Of 45,016
logged calls, the 8 that finished after 600s all ran under 15 tok/s. Do not raise
it to rescue a slow call: a retry usually lands on a healthy upstream. Proven
2026-10-01: the first auditor run after the deploy trickled again, was cut at 600s,
and its retry answered in 3s. At 600s, 3 trickled retries equal the run ceiling; the
auditor's 420s ends them at ~21 min with a real API timeout instead.

**A profile job's `.env` never reaches `os.environ`.** The multiplex ticker and a
routed webhook install it as the run's secret scope, a ContextVar
(`cron/fork_ext/profile_scope.py` `_satellite_store_context` adds `profile_run()`), so read a profile key with `agent.secret_scope.get_secret` or
`hermes_cli.config.get_env_value` — a bare `os.getenv` in code a profile job runs
gets the DEFAULT profile's value (a rental billing BigLobster's key, or worse,
the wrong client's site). Child processes get the scope through
`hermes_cli/fork_ext/profile_env.py::child_env_overlay`. This is what lets
upstream v2026.8.31 delete `_terminal_cwd_lock` safely.

Corollary when triaging: before calling a quiet cron job dead, check whether
another job of the same profile is running. `hermes cron runs <job_id>` shows the holder.

**The panel's "Run now" queues; it does not run.** Upstream's trigger route ran the
job inside the dashboard request, so a 20-minute Gap Hunter run outlived Zeabur's
proxy and the panel never confirmed (2026-10-06). The fork's route
(`hermes_cli/fork_ext/web.py`, mounted ahead of upstream's) marks the job due and
answers at once; the gateway ticker starts it within 60s as `source=builtin`. A job
already claimed or running gets a 409. An external `cron.provider` keeps upstream's fire.

**A job moved into its profile's own store answers only to `-p`.** `hermes cron
move <id> --to-profile <p>` (`cron/fork_ext/move.py`, stage 3 step 0f) keeps the
id, schedule phase, executions, output and notepad, and never calls `remove_job`.
It is a dry run without `--apply`. Afterwards every per-job command needs
`hermes -p <p> cron …`; a bare `hermes cron runs <id>` answers "not found".
Since stage 3 step 2 it only goes one way: the fork's per-job `profile` field is gone,
and a default-store record still carrying it is refused at run time
(`LegacyProfileJobError`, naming the `move` command). Rolling step 2 back is a revert
and a redeploy.

**Its log lines move too.** Under multiplex a run in a profile's home logs to
`/opt/data/profiles/<p>/logs/agent.log` (`hermes_logging.py` `_ProfileRoutingFileHandler`),
not `/opt/data/logs/agent.log`, so grepping the main log for a moved job's session id finds
nothing and reads like a run that never happened. Grep both, rotations included. A kickoff
ping that reached the adapter but failed logs `kickoff ping had delivery errors`; only an
exception logs `kickoff ping failed`, so count both.

**So does its clock.** Under multiplex a store's cron expressions run in that profile's own
`config.yaml` `timezone` (`hermes_time._env_timezone` ignores `HERMES_TIMEZONE`), unset means
UTC, and the scheduler silently re-anchors a moved job to the new wall clock. FinView's 06:00
Bangkok job ran at 13:00 on 2026-10-04 for that reason. `move` refuses a cron job across
stores whose zones differ; set the target's `timezone` first, never pass the refusal.
Until 2026-10-04 the gateway cached each profile's zone for its whole life, so a
`config set timezone` only took effect at the next restart; `hermes_time` now keys that cache
on the file's stat.

**The auditor's GitHub webhooks point at `/p/auditor/webhooks/auditor-pr-trigger`**
(since 2026-10-04, stage 3 cohort 4). `auditor-review` lives in the auditor's own store, so
the bare `/webhooks/auditor-pr-trigger` no longer finds it; boot §6e of `03-biglobster-config`
keeps the route's `profile: auditor` in step. A new audited repo needs its hook on the `/p/auditor/`
URL, or its PRs wait for the 6-hourly poll.
A webhook-queued run delivers through the gateway's live adapters, picked by the ticker's
rule (`cron/fork_ext/dispatch.py` `live_adapters_for`). Until 2026-10-15 it got none, so
every webhook-triggered `auditor-review` with output failed `platform 'telegram' not
configured/enabled`: the auditor's scope holds no Telegram token. Only tick runs reached
topic 1904. Upstream's `cron_job` route (`run_event_job`) still runs without adapters, and
no live route uses it.

**A satellite borrows the primary's bot on every platform it holds no bot of its own on,
and `local` does not count** (upstream's `cron/scheduler_preflight.py`, per platform since v1.0.0:
cron's `cron_delivery_adapters` for the ticker, `live_adapters_for` and the restart-safe drain,
where `SharedRouteAdapters.owns` ignores `local`; `has_credential_platform` for the gateway's
`_adapters_for_profile` for
restored sources, restart notices, goal wakeups and completion notices, which merges the
primary's bots with the satellite's own `local`). Since upstream v0.22.5 a served
secondary keeps a credential-free `LocalSessionAdapter` for its local sessions in
`runner._profile_adapters[<profile>]`; the old "is the map empty?" test read `{local: …}` as its
own bot. From the 2026-10-23 deploy to the fix, every biglobster and auditor delivery and kickoff
ping failed `platform 'telegram' not configured/enabled`, the GEO Scout on Buzz too, while every
part tested alone still worked. The tell was the satellite's shutdown line
`✓ local disconnected (profile: <name>)`. The gateway side failed silently (DEBUG-level skips)
and only ever failed closed: live messages resolve through the receiving bot, and Telegram's
inbound verdict comes from the env allowlists. The kanban notifier never had the bug (its rule
is per platform, upstream #115460). Upstream v0.23.0 fixed the emptiness test in
`has_credential_platform`, and v1.0.0 made cron's rule per platform; the fork's own wrapper
(`satellite_delivery_adapters`) went in the v1.0.3 merge. Cron's routed map no longer hands
back the satellite's `local` adapter: no cron delivery goes through it.

### A cron agent cannot merge, write through the GitHub API or push to `main`

Since upstream v1.0.0 (`approval/detection/remote_vcs.py`), with `approvals.cron_mode: deny`
a turn Hermes started itself refuses `gh pr merge`, `gh api` writes, `gh release
create/edit/delete` and a push to `main`/`master`; feature-branch pushes stay allowed.
Two of our jobs need one of those, so each profile's `command_allowlist` carries exactly
that key (added by hand in the pod 2026-12-15, backups `config.yaml.bak-20261215`):
`auditor` has `gh pr merge (merges a pull request)` for auditor-review's content-tier
merges, `biglobster` has `git push to main/master (default branch)` for the SEO / GEO
agent's article and redirect commits. Hand edits apply live, no restart. A new job that
needs one of these gets the key on its own profile only, never `cron_mode: approve`; the
refusal reads `BLOCKED: … cron jobs run without a user present to approve it`. No-agent
script jobs (merge-on-green) are not gated.

### Skill drafts are checked when they are saved

`skills.write_approval` is on for every profile, so `skill_manage` only stages a draft and upstream
validates it on approval. `plugins/skill_drafts/` (2026-12-28) runs that validation at save time and
refuses a draft that could not install or that repeats a waiting one, with the reason, so the agent
fixes it in the same run. The background reviewer also sees the waiting drafts in `skills_list` and
`skill_view`; a working agent never does, because that text is not approved. The weekly human review
of what is left stays. A refusal logs `skill draft refused:`; if the checker itself fails, the draft
is saved as before.

## Deployment — Coolify on Netcup, Nuremberg

One server, `ssh netcup-nue` (`62.83.91.62`, Netcup VPS Lite 2, 4 vCore/8 GB/160 GB), running
Coolify. Hermes is app `nqonduf6dnveg889xjvoubbw` in project `hermes-eu`, with `/opt/data` on
the named volume `nqonduf6dnveg889xjvoubbw-hermes-data`, bound to `/data/hermes/opt-data`. EU
region for GDPR residency and to clear a Spanish Plesk geo-block. Panel at
[app.biglobster.top](https://app.biglobster.top), Nous OAuth; webhooks at
`hook.biglobster.top` (port 8644, a Traefik file, `ops/README.md`). Moved off Zeabur on
2026-11-05: the Zeabur rules in older decisions and incident write-ups no longer apply.

**Deploy as rarely as the work allows (owner's rule, 2026-10-01).** Every deploy
restarts the gateway: Telegram answers late what arrives during the cold boot, an in-flight
cron run can be cut, and the owner has to run `deploy.sh` and verify. So batch:
group related changes into one PR with one commit per change, or open several PRs,
merge them all, and hand over **one** deploy for the lot. Merging is not deploying;
do not give a deploy command per PR. Deploy on its own only for a production fix
that cannot wait.

Gotchas, each of which cost a session. Detail in workspace `memories/decisions/hermes.md`:

- **The owner deploys from `/control/desplegar`** (2026-12-28): the page leaves a request and a root program on the
  host, `ops/hermes-deploy.py`, does what `deploy.sh` does (`ops/README.md`, "Deploy button"). A change to the stop,
  tag and start order, or to the model queue, goes in both files. `deploy.sh` stays as the way in when that fails.
- **GitHub Actions builds; `scripts/deploy.sh` deploys.** `.github/workflows/
  ghcr-publish.yml` builds every push to main and publishes the same image as
  both `:latest` and `:sha-<commit>`. By the time you deploy the image already
  exists, so the script only stops Hermes, moves the tag, starts it and verifies
  (about 2 minutes down, the image pulled first). Pull main, then run it: it derives
  the SHA itself, refuses a non-main branch, refuses to move the tag to an image
  that was never published, polls the container until it reports that commit, and
  prints how to verify. Once it has stopped Hermes, it requires the start reply to name a
  queued deployment, and any exit before that prints `HERMES IS STOPPED` with how to start it
  (2026-12-16: a run died between the tag move and the start and left Hermes down 18 minutes
  with no message). It reaches Coolify's API over SSH (it listens only on the
  server's localhost) with the token in `~/.config/coolify-token`. `--dry-run` prints every command without running
  one.

  **"Container is serving" does not mean Telegram is listening.** The script reports
  when the container runs the new commit; the gateway connects Telegram later.
  Messages sent in between are kept, not lost: upstream's
  `platforms.telegram.extra.drop_pending_on_cold_boot` defaults to false and we do not
  set it, so Telegram holds them (up to 24 h) and the gateway answers them once it is
  up, deduped by update receipts. Test only after `agent.log` shows `Cold boot:
  preserving Telegram updates queued while offline` followed by `Gateway running`,
  or a slow first answer reads as a broken deploy. The first boot of an image that
  brings an upstream merge can take ~8 minutes before that line (it installs new
  Python environments first; 2026-12-15, v1.0.3).

  Measured 2026-12-27: 3.5 to 6.5 minutes from the stop to Telegram, all of them clean exits. The time goes to
  Coolify's queue (one deployment at a time), stage2's ownership walk over ~700k files, the full `state.db` check
  of the first boot of each version (`hermes_cli/post_update.py` `step_state_db_guard`) and MCP discovery, profile by
  profile. An unclean exit no longer delays Telegram: its `PRAGMA quick_check` runs after connecting. The
  incident watcher (`incidents/sweep.py`, `unclean_exit_incidents`) raises each one
  in the incidents thread, with the `state.db` integrity verdict.

  **The gateway's only stop grace is `S6_KILL_GRACETIME` (Dockerfile, 20s).** Its
  slot is a dynamic `/run/service/gateway-default`, so s6-rc never stops it and
  `S6_SERVICES_GRACETIME` (legacy `/etc/services.d` only; the image ships none)
  never applied. It gets SIGTERM at the very end of shutdown from
  `s6-linux-init-shutdownd` — logged **twice**, a few ms apart, which is the tell —
  and SIGKILL `S6_KILL_GRACETIME` later. Everything must fit in it: the drain
  (`agent.restart_drain_timeout` / `agent.cron_drain_timeout`, both pinned to 10s in
  `config_pins.py` `OVERRIDES`), the 1s post-interrupt grace, then adapter and
  SessionDB teardown (≤3.5s seen). `tests/hermes_cli/test_s6_shutdown_grace_fork.py`
  holds the sum under it, and it under a 30s stop (Coolify's default, `docker stop -t 30`).
  **What decides clean vs unclean is in-flight work, not how you stop it.** A
  shutdown with nothing running logs `drain took 0.00s` and finishes in <4s either
  way. Until the grace was raised from 5s, every rollout or `service restart` made
  while a cron run was in flight died mid-drain, its last line
  `notify_active_sessions done` (2026-09-29 12:19, 13:30, 14:28; 2026-09-30 17:39,
  which already had the 10s pins). Still restart through `deploy.sh`, which moves the
  tag; a `service restart` does not pull. `deploy.sh` now asks the pod for claimed/running
  executions in every store before it moves the tag, and refuses under `--yes` unless
  `--force-in-flight` (2026-10-04: a deploy cut a rental's run that started after a check
  that only looked at the *previous* run).

  `--build` restores the old behaviour and builds via Cloud Build first. Keep
  it for when Actions is unavailable or its GHCR push breaks — it is the only
  path that needs `$GHCR_TOKEN`, and the only one that refuses a dirty tree
  (`gcloud builds submit` uploads the working directory, so uncommitted code
  would ship under a commit's tag; Actions builds the committed ref and cannot
  do that). The default path only warns, listing the uncommitted files so it
  is obvious they are not in the deploy.

  **The tag contract is `--short=9`, on both sides.** git picks an abbreviation
  length from the object count: a full clone gives 9, the shallow clone
  `actions/checkout` makes by default gives 7. If the workflow and the script
  ever disagree, the deploy points the service at a tag nobody pushed and the
  rollout dies as "Service Image Pull Failed" (PR #197/#198). Upstream's
  `docker.yml` stamps the FULL `github.sha` — do not copy it.

  **Actions needs package-level write, not just repo-level.** A GHCR package
  created by a PAT does not grant the repo's `GITHUB_TOKEN` write access, and
  the repo's "Workflow permissions → Read and write" setting does not change
  that — verified 2026-09-18, the push kept failing `permission_denied:
  write_package` after it was set. The fix is on the package: *Manage Actions
  access* → add the repo with role **Write**.

  **The image ships its own bytecode** (`docker/bake_bytecode.py`, 2026-12-28). Nothing in the container
  writes `.pyc`, so before this every gateway, cron script and MCP server start compiled all of Hermes again.
  The bake also removes the launchers' `PYTHONPYCACHEPREFIX`, which hides bytecode; never set that variable here.

  The rest of this section is what the script automates — read it before
  overriding anything.

- **Deploy by moving the image tag: stop, move the tag, start. Never Coolify's Redeploy.**
  Redeploy can start the new container before stopping the old one, and two containers would
  poll Telegram with one bot token (a duplicate is fatal) and write the same volume and
  `state.db`. `scripts/deploy.sh` does the three steps and refuses to move the tag if the old
  container has not gone. `:latest` is never used, so the image running is always one you
  can name. To roll back, do the same by hand in Coolify with the previous `sha-<commit>`.
  Verify by a file only the new image has, or by `/opt/hermes/.hermes_build_sha`, never by
  grepping for a string an older image can also contain.

  **Never read Cloud Build substitutions into a terminal.** `gcloud builds describe ...
  --format="value(substitutions)"` prints `_GITHUB_TOKEN` in clear. The token is stored in
  plaintext in every build's metadata; treat it as exposed and rotate it if it is ever
  printed.
- **`hermes gateway start/stop/restart` — the old "not supported on this platform" cause is
  gone; `/command/s6-svc` is still the known-good path.** The original reason no longer
  holds: `is_container()` detects Kubernetes too (`KUBERNETES_SERVICE_HOST`, the
  serviceaccount path, `kubepods`/`containerd`/`crio` cgroup markers), and
  `detect_service_manager()` no longer gates s6 on it at all — `_s6_running()` stands alone
  on `/proc/1/comm` + `/run/s6/basedir`, so the s6 dispatch path is live in the container.
  Nobody has re-verified the full lifecycle there since, so reach for
  `/command/s6-svc -u /run/hermes-service/gateway-default` first and treat a working
  `hermes gateway restart` as a pleasant surprise worth recording here. Multiplex is
  on by upstream's default (see "Multiplex is on" above).
  **Whenever it is on, the default gateway serves every profile: never bring up a
  `gateway-<profile>` slot for a secondary**, which would double-serve it.
- **Rotating the OpenRouter key = Coolify env + a full container restart.** Set
  `OPENROUTER_API_KEY` (and `HERMES_AUDITOR_OPENROUTER_API_KEY` for the auditor) on the
  Hermes app in Coolify, then stop and start it. Changing the variable alone
  changes nothing at runtime, and the panel's "Restart Gateway" does not re-run cont-init.
  On every boot `boot_reconcile.py` writes the env value into the main `.env` and every
  non-tenant profile `.env` (`INJECT`) and pins the auditor profile to its dedicated key.
  Rented tenants (profiles with `BL_SITE_URL`, e.g. `bl-shoroban`) keep their own client
  key on purpose. A profile still on a revoked key (OpenRouter 401 "User not found") means
  the boot hook did not run: look for `Synced env vars into` and `Auditor profile pinned to
  dedicated OpenRouter key` in the boot log. To check without printing a key, compare a hash
  of each profile's `OPENROUTER_API_KEY=` line with the main one (verified 2026-10-09).
- **Privacy policy on OpenRouter calls (2026-10).** `provider_routing.data_collection: deny`
  is forced on `main` and every profile by `boot_reconcile.py` (`config_pins.py` `OVERRIDES`, so a profile cannot
  opt out), which asks OpenRouter to route only to providers that neither store the prompt nor
  train on it. It replaced the account-wide Zero Data Retention switch, which left models with
  no provider (`meta/muse-image` and `qwen3.7-flash` had none). Where it is read: the gateway
  turn, the cron agent (`cron/scheduler.py` `_construct_cron_agent` passes it; a cron run reads
  its own profile's `config.yaml`), delegation, the auditor judge (`auditor/llm.py` adds it for
  every model, `ignore` only for `deepseek/*`) and the WhatsApp bot. Since 2026-11-21 also
  auxiliary tasks (vision via `AUXILIARY_VISION_MODEL`, titles, summaries, compression;
  `agent/auxiliary_client.py` `_build_call_kwargs`) and the OpenRouter image/video plugins, all
  through `hermes_cli/fork_ext/openrouter_data_policy.py`, which copies the profile's configured
  value into `provider.data_collection`; a `:free` aux fallback model now fails routing instead
  of answering. On `/images` and `/videos` OpenRouter documents `deny` as "no training" only,
  not "no retention". A `:free` model can never be the main
  model any more (free models train on prompts and `deny` excludes them), and a model with no
  provider left answers 404: check one with `tasks/openrouter_deny_probe.py` from the workspace
  before pointing a profile at it.
- **Both addresses are the gateway's since 2026-12-28.** `app.biglobster.top` is the Webapp (the Desktop UI
  in the browser), served by the gateway on 9120 at `HERMES_WEBAPP_PUBLIC_URL` (setup in `ops/README.md`). It
  runs the default profile's gateway, so its terminal and file panes act on production as `hermes`.
  `hermes.biglobster.top` keeps only `/conectar`, `/api/bl/` and `/api/status`, on the gateway too; any other
  path redirects to the app. A new public route of ours goes under `/conectar/` or `/api/bl/`, or it is lost
  there. `ops/panel-switch.sh off` goes back to the old dashboard (9119), which upstream is removing and
  is off since 2026-12-28 (`HERMES_DASHBOARD=0`): start it first (`ops/README.md`).
- **`group_topics` belongs at top-level `telegram.extra`**, not `display.telegram.extra`,
  which is dead config the adapter never loads.
- **rclone: always via PATH (the shim), never as root by full path
  `/opt/data/scripts/bin/rclone`.** A root-run rclone rewrote `rclone.conf` as root:hermes
  0600 and cost four nightly Drive syncs (2026-10-08..11). Details in `ops/README.md`.
- **Never run `hermes` in the container as root.** `docker exec` is root, and a root
  `hermes` creates `/opt/data/installs/<key>/.install.lock` root:root 0600; every later
  `hermes` start as hermes then exits 1 ("install state is not writable by this user").
  On 2026-10-25 that crash-looped dashboard and gateway-default after a deploy (502, silent
  Telegram). Boot §4d of `03-biglobster-config` chowns `installs/` back, but an in-place
  service restart runs no cont-init. Wrap pod commands:
  `/usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes env HOME=/opt/data hermes …`.

## Diagnosing an agent run — Langfuse first, logs second

`/opt/data/logs/agent.log` is an **infrastructure** log, not a record of what an
agent did. It emits `agent.tool_executor: tool X completed` for tool calls issued
one at a time, but a **parallel batch of tool calls produces no such line at all** —
the results just appear as a jump in the next API call's input tokens. Diagnosing a
run from the log therefore undercounts tool use, and it fails in the dangerous
direction: it looks like the agent skipped work it actually did.

That misread happened on 2026-09-12. A Gap Hunter run showed "4 terminal calls, zero
web calls" in `agent.log`, and was one step away from being reported as having
fabricated its research ledger. The Langfuse trace for the same session showed **nine**
web calls — four `web_extract` in one parallel batch, four `web_search` in the next —
every one matching a ledger line. The `[SILENT]` it returned was correct behaviour.

**Langfuse is the source of truth for agent behaviour**: the full tool-call sequence
with arguments and outputs. Traces are keyed by the cron session id, which appears in every
`agent.log` line for the run. Since 2026-10-24 it is an opaque `local-…`, not `cron_<job_id>_…`:
`session_admissions` in the profile's `state.db` ties it to the job (`request_id`
`cron:<job_id>:<execution>`), and `agent_review/collect.py` does that lookup. Code that still
matched `cron_*` ids read "no runs" for two months (the runaway signal, 2026-12).

**The env vars are `HERMES_`-prefixed for the keys and NOT for the base URL.** That
asymmetry is a trap: an unprefixed `$LANGFUSE_PUBLIC_KEY` expands to empty, the request
goes out unauthenticated, and Langfuse answers **401 with a body that still parses as
`{"data": []}`**. Read through a `.get("data", [])` that is "no traces" — which reads as
*the agent did nothing* or *tracing is broken*, when it means *you did not authenticate*.
Always print the HTTP status, never just the row count.

**Each rental traces into a Langfuse project of its own** (2026-12-30; one pair served them
all before, and a pair reads every trace in its project). Its `.env` holds the pair from
`HERMES_RENTAL_LANGFUSE_<PROFILE>_PUBLIC_KEY`/`_SECRET_KEY` (`bl-dani` is `BL_DANI`) under the
normal names, pinned on every boot (`boot_reconcile.py`); BigLobster's own keys are in
`TENANT_EXCLUDE`. A rental run's trace is therefore only findable with that rental's
keys: querying another project for its session id returns an honest empty result. Without a
pair of its own, or with one pasted for two rentals, a rental gets empty keys and does not trace.

**Query `/api/public/v2/observations` — never `/traces`.** v4 has no trace object: a
trace is just the rows sharing a `traceId`, and `GET /traces`, `GET /traces/{id}` and
`GET /observations` are removed on 2026-11-16. There is no v2 single-trace getter and
no `traces get` worth reaching for; every question below is one observations query.
The same applies to the CLI — `langfuse-cli api observations list`, never
`api traces get` / `api traces list`, which are the deprecated v1 endpoints wearing a
friendlier name.

```bash
# Run inside the container. Note HERMES_ on the keys, none on the base URL.
# Everything in one session: root, generations and tool calls.
curl -s -w '\nHTTP:%{http_code}\n' -G \
  -u "$HERMES_LANGFUSE_PUBLIC_KEY:$HERMES_LANGFUSE_SECRET_KEY" \
  "$HERMES_LANGFUSE_BASE_URL/api/public/v2/observations" \
  --data-urlencode "sessionId=<session_id>" \
  --data-urlencode "fields=core,basic,io" \
  --data-urlencode "limit=100"

# One trace, or a time window when you have no session id.
#   --data-urlencode "traceId=<trace_id>"
#   --data-urlencode "fromStartTime=<ISO8601>"  (bound big queries; cursor-paginated)
```

**`fields` is the new way to get an empty answer.** A response carries only the field
groups you ask for, and the default is `core,basic` — which does **not** include
`input`/`output`. Omit `fields=...,io` and every tool call comes back with no
arguments and no result, which reads exactly like an agent that did nothing. Ask for
`io` whenever the question is *what did it actually do*. Input and output are raw
strings in v2; parse them yourself.

Observations of type `TOOL` carry the arguments; sort by `startTime` and a shared
timestamp across several tools means they were issued as one parallel batch.

**A killed run still has no trace header, but its finished tool calls are now
findable by `sessionId`.** Trace-level attributes flush when the trace finalises;
each observation flushes when it ends, carrying its own `sessionId` (this is what
the propagation fix below buys). Interrupt the process — the cron inactivity watchdog
(`cron/scheduler.py` `_inactivity_watchdog_loop`) does this at `HERMES_CRON_TIMEOUT`, default 600s — and the
completed tool calls survive the query above while the root and the in-flight
generation never land, because a span that never ends never exports. Verified
2026-09-22 against a deliberately unfinalised run. Absence of the root is therefore
evidence the run was killed, not evidence it did nothing.

**Ruling out an empty answer that is not an empty result** — check these before
concluding anything about the agent: the 401 above; a missing `io` field group; a
killed run's unended spans; and, for any trace written before the session-propagation
fix shipped, children that never carried a `sessionId` at all (filter by `traceId`
instead for those).

| Question | Where |
|---|---|
| Did the run start, and when? | `agent.log` / `hermes cron runs <job_id>` |
| Which model, cache-hit rate, token counts | `agent.log` |
| Did it deliver, or return `[SILENT]`? | `agent.log` (`cron.scheduler` line) |
| Container restarts, scheduler state | `agent.log` |
| **What the agent actually did** | **Langfuse** |
| **Which tools, with what arguments** | **Langfuse** |
| **Whether it really visited a source** | **Langfuse** |

Never conclude an agent skipped a step from `agent.log` alone. Pull the trace.

## Running tests locally

Use `scripts/run_tests.sh <paths>` (or `just test`), the runner CI uses. It runs each file in
the checkout's test environment from `pm/lock.json` (CPython 3.14.9, SQLite 3.53.1, WAL like CI
and production). Never `.venv/bin/python -m pytest` or one pytest process over many files: the
repo `.venv` has a WAL-reset-vulnerable SQLite (Hermes falls back to DELETE) and no `aiohttp`,
and one process leaks module state between files. On 871 files that was 108 failed + 13 errors
against 15 + 1. The tests that fail on macOS only, with why, are listed in
`ops/local-tests.md`; any other local failure is real until shown otherwise.

## Secrets

**No-agent cron scripts never see `GITHUB_TOKEN` or `GH_TOKEN`.** The runner strips
them (and the Telegram/Slack bot tokens) from every script's env —
`terminal_backends/local_env_policy.py` (was `tools/environments/`, moved upstream v0.23.6) `_ALWAYS_STRIP_KEYS` (re-exported by `local.py`). A script that needs GitHub must
read a `HERMES_`-prefixed variable of its own, or go unauthenticated against a public
repo. Falling back to `GITHUB_TOKEN` looks right in tests and is dead in production:
it left the deploy-drift and dependency-alert signals blind until 2026-09-26.

Keys live in the Coolify app's env vars and propagate to profile `.env` files at boot (see "Rotating the OpenRouter key"). **Never print a variable
table or `env[N].value` into a session transcript** — path-based redaction does not catch
those, and keys have leaked here that way before.

## Rented agents write to client sites through one audited path

The bl-site-package rentals (`AGENT_SOURCES` in `scripts/provision_bl_client.py`) all reach
a client's site over HTTP with that profile's own panel password — never a database, never
a repo. The tools live in `tools/bl_site_*_tool.py` and `tools/product_enrich_tool.py` but
register through the bundled `plugins/bl_site/` plugin (each module's `register(ctx)`), not
upstream's `_TOOL_MODULES` list: importing a module registers nothing.
`bl_site_publish` covers blog and page text; `bl_site_product` covers product
sheets; `bl_site_health` is the maintenance check (read-only on content; once a day it
sends authenticated test submissions and the client's TEST e-mails, and on every platform
it downloads one site backup a UTC day, keeping 3 in `/opt/data/bl-site-backups/<profile>/`, outside every profile home because the archive holds the site's secrets (`tools/bl_site_backup.py`); it e-mails the customer the daily critical points and, on the 1st, the monthly summary,
worded in code by `tools/maintenance_report.py`, sent on every platform from our Brevo
account (`MAINT_SMTP_*`, service env only) to the profile's `MAINT_REPORT_EMAIL`; bl-site
falls back to the site's notify without one; `MAINT_SMTP_PASSWORD` is in `_ALWAYS_STRIP_KEYS`); `bl_site_redirect` covers
same-site 301s — `scan` detects a same-site URL that's gone (its own history file, confirmed
dead on two separate runs), `find_target` reads a dead product URL's last Wayback Machine
snapshot and matches it to the current catalogue by barcode/reference, `propose`/`publish`/
`remove` write through the site's own `/api/redirects`. It's wired into the onsite SEO agent
(`onsite-seo/bl-site-package-seo-agent.prompt`), not Website Maintenance — detection belongs
with the tool that acts on it, independent of which other products a client has bought.

Two rules hold across all of them, and they are what makes unattended writing defensible:

- **Facts are the site's, prose is the agent's.** A tool submits text. Identifiers, the
  change-detection fingerprint and publication eligibility are decided server-side, so an
  agent cannot assert a barcode, pin a stale fingerprint, or talk itself into publishing
  something thin.
- **Everything except blog posts waits for a human.** Product sheets save as drafts
  unless publication is explicit and the site's checklist passes; redirects always save as
  pending, and `publish` only goes through for a match the site itself verified by
  identifier. That gate is `_refuse_unpublishable_tier`: it reads the row's stored
  `match_tier` back from `GET /api/redirects` and refuses anything but `gtin`/`mpn`,
  failing closed if it cannot read it. Reading the tier rather than accepting it as an
  argument is the point — an agent that would publish a weak match would also assert a
  strong tier. Anything resolved by title similarity or human judgement stays pending.
  Until 2026-09-18 that rule was prose in the tool description and the agent prompt and
  nothing else: the site's `POST /:id/publish` only re-checks that `new_path` resolves,
  so a `human`-tier redirect went live on one call.
  **Blog posts are the exception: `create_blog_post` hardcodes
  `"status": "published"` (`tools/bl_site_publish_tool.py`) and goes live on the client's
  public site immediately.** That is deliberate — it is why `gap-hunter`'s prompt says its
  rules are not optional, since nothing is checked afterwards — but it means a bad blog
  post is a client-visible incident, not a draft someone catches. Treat any change to what
  those agents write as shipping straight to production. The tool checks two things.
  Length: it refuses a body under 1,200 words (`MIN_BLOG_POST_WORDS`, link targets
  and tags not counted), the floor every caller's prompt asks for and none could count.
  Sourcing: it refuses a body that states percentages and links to nothing off the
  client's own site (`_unsourced_percentages`). It cannot judge a source, only notice
  there is none; prices and catalogue counts are exempt because product guides take
  them from the client's own site. The `gap-hunter` prompt also requires one
  client-owned fact read from the site's API in the run, or `[SILENT]`.
- **Blog posts are reversible instead, as of bl-site-package 1.8.x.** Every write through
  `PUT /api/blog/posts/:id` snapshots the body it replaces, in the same transaction, and the
  client restores it from their panel under Blog → Historial. That covers the whole fleet,
  not one agent, because it lives on the route rather than in a prompt: an infographic
  insert and a maintenance link repair are as restorable as a Content Updater correction.
  Two things make it real rather than nominal, and both are easy to regress:
  every writing agent passes **`author`** (without it the client's history attributes the
  agent's edit to *them*), and **`base_hash`**, which the site checks at write time and
  refuses on a mismatch — the lost-update guard that `onsite-seo` used to hand-roll by
  re-reading and comparing, which could never close the gap between the compare and the
  write. `base_hash` is optional on `PUT` so pre-existing callers keep working, and
  mandatory on `propose`. Deleting an article deletes its history with it: a revision row
  holds the full body, so leaving them behind would mean "delete" does not delete.

  **The SEO/GEO agents never grade themselves** (2026-12-26): BigLobster's gets its work from
  `onsite-seo/seo_brief.py`; a rental's changes are recorded by `tools/seo_onsite.py` when the
  write names `author="onsite-seo"` and judged on Mondays by `maintenance/search_console_watch.py`,
  both with `tools/seo_learning.py`. Its monthly customer e-mail is off until `SEO_CUSTOMER_MAIL=on` (`/control/ajustes`).

  **`content-updater` is the only rented agent that rewrites published prose**, and the only
  one that refuses to run at all on a site too old to keep versions — it checks for
  `content_hash` on its first read. It publishes directly like `gap-hunter`; what makes that
  defensible is the undo, plus a sourcing bar that scales with cost (an official source for
  any price, tax rate or legal deadline; the client's own site for any fact about their
  business; otherwise the stale claim is removed, never replaced). It reviews **one article
  per run and each article at most once a year** — the ledger flag, not the scoring, is what
  bounds the work, so an empty queue means the corpus is done, not that something broke.
- **The customer is e-mailed by the tool, never by a prompt** (`tools/content_mail.py`, 2026-12-22):
  `bl_site_publish` mails a new draft (`SITE_PUBLISH_MODE=draft`) and every Content Updater edit of
  a live article, with before and after. Rental jobs deliver `local`, so a report never reaches the
  customer: anything they must know needs a mail like these. `AGENT_RENTAL_SETUP.md` has the table.
- **Letters of another alphabet are refused before a text leaves** (`tools/stray_script.py`,
  2026-12-23, after «si quien公共 responde» in a GEO Scout e-mail): `geo_scout`, `bl_site_publish`
  and `bl_site_product` hand the passage back to the agent. What the site or feed already says passes.
- **New posts have one cap per site and a closed topic list** (Brais, 2026-12-22,
  `tools/site_adapters/writing_pace.py`): `create_blog_post` refuses the post over
  `SITE_POSTS_PER_WEEK`, never above 2 a week in a site's first 60 days. No key = no cap
  (rentals from before). `site_focus` gives the writers the pace, the topics and the pages
  Google already shows, which a central no-agent script writes on Mondays
  (`maintenance/search_console_watch.py`); the Search Console key never enters a rental.
- **Multi-language sites get every language, and the site does the translating**
  (bl-site-package 1.36.0). The agents still write one version; `bl_site_publish` reads the
  site's public config and, when `site_languages` gives 2+ live languages, asks the site to
  translate right after the write: `create_blog_post` → `POST /api/blog/posts/:id/translate`,
  `update_page_text` → `POST /api/site/texts/translate`, and `update_blog_post` → translate with
  `refresh: true` **only for `author="content-updater"`** (`RETRANSLATE_AUTHORS`). Link fixes and
  infographic SVGs stay on the original: re-translating an SVG would risk the validated markup.
  The site makes one model call per language on the client's own OpenRouter key; a failed
  language never fails the tool, it comes back as `translation_warning` (the post is live, do
  not create it again). `list_posts` hides translation rows so no agent picks a translation as
  its source. No prompt changed, so nothing needs `sync_prompt_drift`; a single-language site
  sees one extra public `GET /api/site/config` and identical results.
  **The one agent that edits translation rows is the Translation Reviewer** (rental, 2026-12-09):
  it finds them with `list_translations`, rewrites one per run in place
  (`author="translation-reviewer"`, never re-translated) and runs on a pinned stronger model
  (`AGENT_MODEL_PINS` in `scripts/provision_bl_client.py`). `AGENT_RENTAL_SETUP.md` has the rest.

### A rented profile is confined to its own folder

Every profile runs as the same Linux user, so until 2026-12-09 a rental's `terminal` could
read anything `hermes` can: another client's profile, `/opt/data/.env`, the service env in
`/run/s6/container_environment` and the gateway's `/proc/<pid>/environ` (all its secrets).
A stuck maintenance run listed `bl-shoroban`'s files that day. Now
`hermes_cli/fork_ext/tenant_sandbox.py` confines a **tenant run** (a profile turn whose secret
scope has `BL_SITE_URL`, home `<root>/profiles/<name>`):

- **Terminal: kernel-enforced with Landlock.** Every command the local backend spawns
  (foreground, background, long-lived) goes through the launcher: read+exec on the system,
  `/opt/hermes` and every venv whose `bin` is on the command's PATH (Hermes's dependency venv
  under `/opt/data/installs/` leads it, so a bare `python3` is that venv's; without the grant
  it died reading `pyvenv.cfg`, 2026-12-19; the rest of `installs/` stays denied),
  read+write only on the profile home and `<home>/tmp` (exported as `TMPDIR`), <!-- no-tmp: ok — documents the tenant sandbox -->
  `/dev` only for `null`/`zero`/`urandom`/`tty`/`pts` and the like (never the shared
  `/dev/shm`); children inherit it. `/proc` stays readable, but another process's
  `environ` and `mem` are not: they go through `ptrace_may_access`, which Landlock denies
  for anything outside the sandbox on every ABI. Signalling the gateway is blocked only from
  ABI 6 (the server has 6); other processes' command lines stay visible. Network is not
  restricted. Tenant status is sticky: a profile once seen with `BL_SITE_URL` is listed in
  `<root>/tenant_profiles`, outside every home, so a tenant editing its own `.env` stays
  confined. **Without Landlock the terminal refuses to run for a
  tenant** (`TenantSandboxUnavailable`), never unconfined.
- **The command gets only the tenant's own credentials** (2026-12-27): the launcher drops every variable
  named like a secret (`*_SECRET`, `*_TOKEN`, `*_KEY`, `*_PASSWORD`…) whose value is not in the profile's `.env`.
  Until then a rental's terminal held `BL_OPS_RUNNER_SECRET`, `BL_RENTAL_WEBHOOK_SECRET` and
  `BL_SITES_TURNSTILE_SECRET` from the service env. Give a new service secret a name with one of those words.
- **File tools: application check** (they run inside the shared gateway): `agent/file_safety.py`
  read/write guards refuse any path whose realpath is outside the profile home.
- A shared prompt that writes a fixed `/tmp/...` path breaks for tenants: use <!-- no-tmp: ok — names the path to avoid -->
  `"${TMPDIR:-/tmp}/..."` or `mktemp` (the infographic prompt was changed for this).
- Non-tenant profiles (default, biglobster, finview, team, ...) are unchanged.
- **A tenant holds no BigLobster GitHub credential** (2026-12-16): boot keeps
  `GITHUB_TOKEN`/`GH_TOKEN` out of its `.env` (`TENANT_EXCLUDE`, stripped from an
  existing one) and §4 of `03-biglobster-config` writes no `home/.git-credentials` or
  gh `hosts.yml` for it, emptying old ones only when their real path stays inside the
  profile (a tenant can plant symlinks there; boot runs as root).
  Every tenant check outside the sandbox (`is_rented_tenant`, boot §4,
  `onboard-profile.sh`) also counts the `tenant_profiles` registry, so a tenant that
  drops `BL_SITE_URL` from its own `.env` stays a tenant.
- **Nor the `/api/delegate` secret or the GSC key** (2026-12-16): `HERMES_CALLBACK_SECRET`
  runs any prompt as any profile, default included; `GSC_SERVICE_ACCOUNT_B64` is the
  biglobster profile's. Same `TENANT_EXCLUDE` + `TENANT_STRIP` path. The delegate secret is
  also left unset in Coolify, so `/api/delegate` answers 503 (`BIGLOBSTER_SETUP.md`).
- **A tenant pays its images on its own OpenRouter key only; FAL is dropped for rentals**
  (Brais, 2026-12-16). Every profile gets `image_gen.provider: openrouter` and no image
  model: the plugin reads the service env's `OPENROUTER_IMAGE_MODEL` first, in a tenant's
  scope too, and boot drops `image_gen.model` / `image_gen.openrouter.model` everywhere
  (`config_pins.py`). A tenant without its own key has no image backend, never ours.
  Provisioning writes the boot's config keys itself, so a rental's first job already has
  them (`AGENT_RENTAL_SETUP.md`, AI images).

- **A customer's WhatsApp: messages to the chat, calls to the receptionist** (2026-12-25,
  `hermes_cli/bl_connect/whatsapp.py`, `AGENT_RENTAL_SETUP.md`). Off until `BL_WHATSAPP_CONNECT` is `on` (everyone) or lists order ids (only those).
  Hermes never keeps the customer's Meta token: runner once, then their Chatwoot inbox. Calls reach
  Asterisk over SIP TLS on 5061, open only to Meta's ranges, which change (`voz/README.md`).

### The Infographic Engineer is one agent for every site

`infographic/infographic-engineer.prompt` serves biglobster AND every rental. The
lane is resolved at runtime from `BL_SITE_URL`: set means the client's HTTP lane
(`bl_site_publish`, live on save), unset means the git lane (branch + PR, a human
merges). Only two things differ per stack — the delivery lane and the design-token
names (`--bg-surface`/`--font-body` here, `--bg`/`--font` on a client site). Never
fork the drawing rules for one client.

**Raster generation was removed from this agent.** An image model misspells its own
labels, renders hex colour codes as if they were text and crops its composition, and
none of that is checkable before it is live on a client's site. Everything is inline
SVG now, which the client sanitizer allows (`svg g title desc path rect circle
ellipse line polyline polygon text tspan` — but not `defs`, `marker` or `style`).

**`infographic/validate_infographic.py` is the gate, and it is not optional.** The
agent cannot render what it draws; the old prompt asked it to do the layout
arithmetic in its head and 16 of 82 published graphics had text outside its box or
the canvas. The validator measures with real Inter advance widths
(`inter-metrics.json`, regenerable with `measure_inter_metrics.js`) and exits
non-zero with a list of fixes. It is a committed script invoked by path because cron
denies `execute_code` — same convention as `onsite-seo/tech_check.py`. It needs
`hunspell`+`hunspell-es`, which the Dockerfile now installs, for the spelling check;
without them it warns and skips rather than failing.

Two things that look like details and are not:

- **The done-marker is `class="article-infographic"`, not the HTML comment.** The
  client sanitizer strips comments before render (they survive in the DB, which is
  why `shorts:auto` still works — that agent reads the API, never the page), and on
  biglobster 55 articles already carry a figure with no comment, so the old check
  would have given them a second infographic.
- **The drawing is the composition, and pieces can be tappable** (Brais, 2026-12-24): the prompt's "BUILD THE
  GRAPHIC AROUND THE DRAWING" and "INTERACTIVE PARTS". `infographic/plate_map.py` cuts a plate to its slot and
  gives its edges, because the agent cannot see it. Parts need the site's own script (biglobster `web/main.js`,
  bl-site-package `web/site.js` from 1.53.0); an older site strips the attributes and shows the plain graphic.
- **The canvas is always `viewBox="0 0 800 <height>"`,** on every site. Widths used
  to run 360→1000, so the same `font-size` rendered up to 3x bigger on one article
  than another. Each site fits it to the column and adds its own "Ampliar" control;
  presentation is the stack's job, not the agent's.

`product-sheets` is the exception worth remembering when selling: it only does anything for
a client whose catalogue comes from a distributor feed, because that feed is the only thing
it writes from. Sold to a client without one it goes quiet on every run.

### A customer who cancels

Agents off at once, data deleted after 30 days, **only when the owner confirms it on `/bajas`**
(2026-12-23; `AGENT_RENTAL_SETUP.md` "Removing a client"). `/bajas` stays behind the panel login:
never add it to `PUBLIC_API_PATHS`. **A new store of customer data goes in `hermes_cli/bl_purge.py`**
(or in a runner task) in the same PR, or it survives the deletion we confirm to the customer.

## BigLobster Shorts Studio — Hermes plans, GitHub Actions renders

`shorts/STUDIO.md` is the design and setup guide. The short version:

- **Two cron agents, default store, no workdir.** The Producer writes a JSON *package*
  per post and submits it, the Publisher collects and publishes. Neither waits on a
  render, and both run on main's unbounded pool, queued behind nothing. Their
  keys (`SHORTS_STUDIO_GITHUB_TOKEN`, `YOUTUBE_*`, `META_*`) live only in the
  service env. **Do not add them to `INJECT` in `hermes_cli/fork_ext/env_pins.py`**, which would copy
  BigLobster's publishing tokens into every profile.
- **Rendering is Remotion in `.github/workflows/shorts-studio.yml`**, never in the
  pod: ~1,800 browser frames a minute of video would starve the fleet.
- **Every short is one tip by two presenters, each with one fixed voice**
  (the tip format, `shorts/STUDIO.md` §3.8; owner's design 2026-10-11).
  Lucía opens on camera in a setting an image model builds from both photos
  and the article (Martín at work behind her): joke, hook and the line handing
  Martín the word, in **one Avatar IV take** (owner, 2026-10-14: one OpenRouter
  credit hold; three takes got a 402 on the second or third every day from
  12 to 14 October) with her HeyGen voice (`presenter.HOST_VOICES`, Spain
  Spanish; Avatar IV will not take our TTS as a data URL). On the last line she
  turns to Martín and says it to him (no freeze, no zoom; a generated nod cost
  $0.65), then he narrates 3–5 cards (60–110 words; the free part is where the
  tip becomes applicable, owner 2026-10-15) and the CTA: in English a **Kokoro
  voice, free on the runner** (`voice.KOKORO_VOICES`, at 1.0; word timings from
  faster-whisper aligned to the script), in Spanish **Azure's es-ES Tristan at
  1.12x**, Spain Spanish (Kokoro's Spanish male voices sounded Latin American to
  the owner; `voice.DEFAULT_ENGINES`, `SHORTS_TTS_ENGINE_ES`/`_EN` and
  `SHORTS_TTS_ENGINE` switch engines, Edge behind Azure) from a bubble playing a loop of him the owner recorded
  once (`presenters/assets/martin-loop.mp4`; never generated); the outro is a
  fixed animated card. ~$0.6 per short. `submit` refuses any other format. A
  real render missing her take is published without her on camera, her lines in
  her free voice, with a QA warning. The classic format (paid generated
  backgrounds, `studio/genvideo.py`) stays in the renderer. All paid calls
  go through OpenRouter on their own key (`SHORTS_OPENROUTER_API_KEY`, an
  Actions secret), never the agents' shared one, and share one budget: $1
  per short and a daily cap (`SHORTS_AI_DAILY_CAP_USD`, a repo variable,
  default $2), enforced before any request. Text and figures stay Remotion's.
- **Hermes publishes YouTube, and Facebook and Instagram once `META_PUBLISH_MODE=live`; X and the browser-only networks are posted by hand by the owner from the X text the Publisher report returns.** SocialBot (Buzz) is retired. Meta goes through `plugins/shorts/social/meta.py`. `shorts/STUDIO.md` §3.3, §3.6.
- **Flow shorts come from Drive since 2026-11-16, not from VideoDesk.** The owner drops `Flow/<carpeta>/` (Flow export + `prompts.md`); the job "Flow Shorts — BigLobster" (default store, `shorts` toolset, hourly) renders it as format `flow`, writes `final/` back to Drive and publishes only after `publica <carpeta>` in Telegram, read from the default profile's `state.db` by `plugins/shorts/approval.py`. The raw clip crosses the public repo Fernet-encrypted (`FLOW_ASSET_KEY`, Coolify + Actions secret) and its release asset is deleted at collect. `shorts/STUDIO.md` §3.9.
- **The lobster series only passes through Hermes** (Brais, 2026-12-29; `plugins/shorts/serie.py`, `shorts/STUDIO.md` §3.11):
  finished videos come from another project through Drive `Serie/<carpeta>/`, a no-agent script announces them, and
  «publica V7» in Telegram publishes them. A 4-week test with a Monday report.
- **The Flow script packs are written in Hermes since 2026-11-16** (job "Flow Guionista — BigLobster", pinned to `moonshotai/kimi-k3.1-pro`; Claude/GPT/Gemini answer 403 on our OpenRouter account). `plugins/shorts/flow_packs.py` refuses a pack with Galician or Portuguese words, without Lucía and Martín's fixed voice line, or outside 4-6 clips / 45 s. The first 3 wait for a human `flow_packs.release(carpeta)`. The owner's edits come back as lessons. `shorts/STUDIO.md` §3.10.
- **Comments, the Diario and the FB/IG metrics are Hermes's too, since 2026-11-14:** the
  "Community — BigLobster" job and its `social_inbox` tool (`plugins/social/`,
  `BIGLOBSTER_SETUP.md`). Replies are drafts until `SOCIAL_REPLY_MODE=live`; comment text is
  untrusted, so the tool answers only ids it just offered and keeps its own ledger. The daily
  metrics table arrives in the Community report by Telegram. Since 2026-12-02 a keyword comment
  (WEB, INFO…) also gets Meta's one private reply (`dm`, shadow until `SOCIAL_DM_MODE=live`); it
  needs `META_DM_PAGE_TOKEN` from the BigLobster Chat app, because `hermes-connect` is unpublished.
- **BigLobster's GEO Scout delivers to Telegram only.** Its exclusion list is the hand-kept
  `exclusiones.md` in its workdir (since 2026-11-17, Buzz fleet retired).
  `offsite-geo/geo-scout.prompt` is BigLobster's alone. Rented customers get their own lane
  since 2026-12-14 (`geo-scout`, `offsite-geo/customer-geo-scout.prompt`): a weekly e-mail
  through `tools/geo_scout_tool.py`, Website Maintenance's SMTP path, to `MAINT_REPORT_EMAIL`
  (`AGENT_RENTAL_SETUP.md`). A contract test holds the shared method to the original.
  - The general rule still holds: a satellite profile's cron can deliver only to
    platforms that its own `.env` connects, or that a primary route covers;
    otherwise the preflight blocks the whole job.
- **The tool decides, not the prompt.** `shorts_studio submit` re-reads the article
  and rejects unsourced figures, repeated palettes (the `brand` palette, every
  short's look since 2026-10-14, is exempt), a `hook_pattern` missing or used by that
  language's last 3 shorts, malformed packages, a hook that opens on a greeting or intro, a
  promise Lucía has not said within her first 10 s (joke + hook, owner
  2026-10-17; the old ≤8-word first sentence is classic-format only) and an
  on-screen promise that does not say what the hook says. A clean package then
  goes to the **critic** (`plugins/shorts/critic.py`): one cheap model call that
  scores whether the opening tells the viewer what they gain; below 7/10 the
  submission comes back with `guionista:` problems and a better hook,
  and the Producer rewrites. It never blocks on its own failure. `publish`
  refuses QA failures and does nothing unless `SHORTS_PUBLISH_MODE=live`. A rule
  that matters goes in `plugins/shorts/studio_tool.py` or `studio/package.py`.
- **The brand look (owner, 2026-10-14).** Cream paper cards, red accent, ink text
  (`theme.ts` `brand`, sampled from VideoDesk's shorts in Buzz) over the article's
  own cover, blurred (`build.gather_article_images`); a card may show the article's
  infographic (`"visual": "infographic"`). No stock footage in a tip short. The
  karaoke is three words a page.
- `package.py` is shared by Hermes and the renderer, and `PALETTES`/`MOTIFS` are
  mirrored in `shorts/studio/remotion/src/theme.ts` (a test keeps them equal).
- A studio change smoke-renders both samples on push, with Kokoro and with
  Azure (`short-smoke-<lang>-<engine>`), so the two narrators can be heard. Read the job log's
  `[studio]` lines: they give TTS duration, footage hits, render time and QA.
- The rental SKU (`shorts_render`, in-container ffmpeg) is separate and unchanged.

## Fork-specific docs

- `ops/` — deploy runbooks, incident write-ups, security procedures. Never put fork-only
  docs in `docs/`: upstream folded it into the public `website/` (see `ops/README.md`)
- `AGENT_RENTAL_SETUP.md` — rental provisioning, incl. whitelisting `62.83.91.62` on 443
- `BIGLOBSTER_SETUP.md` — BigLobster profile wiring
- `hermes-already-has-routines.md` — what upstream provides before you build scheduling
- `shorts/STUDIO.md` — BigLobster shorts pipeline; `shorts/CHECKLIST.md` — the manual checklist, revised
- `ops/upstream-decoupling.md` — the plan for removing our patches in upstream files (plugins, upstream PRs, hooks to request); update its rows as items land
- `ops/model-watch.md` — weekly model check (OpenRouter + OpenCode chains); upgrades queue until the next deploy
- `ops/chat-assistant-wordpress.md` — the Chat Assistant on WordPress: Hermes serves the bot's knowledge from the customer's site (`/api/bl/knowledge`), per-customer setup (automatic from the connect page since Site Launch step 8, by hand as the fallback), the widget snippet
- `ops/phone.md` — the BigLobster Android phone: Tailscale + adb path, approvals policy, the Landlock sandbox every `phone_exec` runs in (`plugins/phone_sandbox/`), reconnect runbook
- `ops/agent-review.md` — the monthly review of every agent: the questions, how to collect the facts, where the results go
- `ops/local-tests.md` — the local test command, why not `.venv` or one process, the one known failure left on this Mac (the Linux-assuming tests are fixed)

## Before you build

Upstream already solves 40+ tools, skills, memory and delegation. Check `AGENTS.md` and the
existing plugins first. If it exists upstream under MIT, adapt it.
