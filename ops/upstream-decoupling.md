# Upstream decoupling — from fork to "upstream as a dependency"

Owner's goal (Brais, 2026-12-10): BigLobster capability never patches an upstream file
(`CLAUDE.md`, "Our capability never patches an upstream file"). This file is the living plan
for removing the patches we already carry. Update a row when its item lands.

## Where we start (inventory of 2026-12-10)

Fork vs merge-base `a6d60eda2aa`: 512 files added (+118k lines, ours, no conflict cost) and
240 upstream files patched. Leaving CI, tests and docs aside, **121 upstream runtime/build
files, ~2,800 changed lines**. Each was classified (three Sonnet reviewers, checked against
`upstream/main`):

| Class | Meaning | Where it goes |
|---|---|---|
| A | Movable to a plugin now with an existing `register_*` / hook | Wave 1 (us) |
| B | Generic bug fix any Hermes user wants | Wave 2: upstream PR, drop ours when it lands |
| C | Ours, but needs a new upstream extension point | Wave 3: ask upstream for the hook |
| D | Build / image / dependency pins | Wave 4: our own image layer |
| E | 1–5 line seam into a fork module | Follows the class of what it calls |
| X | Dead, cosmetic or already upstream | Wave 1: delete |

## Wave 1 — ours alone, no upstream needed (lowest risk first)

| Item | Core files freed | Plugin API | Status |
|---|---|---|---|
| Rental site tools (`bl_site_*`, `product_enrich`) | `tools/registry.py` | `register_tool` | PR #597 |
| Memory curator (CLI + idle digest) | `hermes_cli/main.py` (2 hunks), `hermes_cli/cli_tui_runtime_mixin.py`, `gateway/run.py` | `register_cli_command`, `register_idle_task` | PR (`plugins/memory_curator/`, default profile only) |
| `shorts` toolset in built-in TOOLSETS | `tools/toolsets.py`, `hermes_cli/plugins.py` (`_FORK_TOOLSETS`) | plugin toolset (already registered by `plugins/shorts`) | PR #599; explicit-only since 2026-12-21 (every shorts job names it, pod check), which also returned the `- {"shorts"}` hunks in `tests/cron/test_cron_plugin_api_agent_scheduling.py` and `tests/hermes_cli/test_tools_config.py` to upstream |
| Cron Copy / Export in the panel | `web/src/pages/CronPage.tsx`, `web/src/lib/api.ts`, 17 `web/src/i18n/*.ts` | bundled dashboard-only plugin `plugins/cron-tools/` (own "Cron tools" tab, copies through upstream's `POST /api/cron/jobs`, no backend) | **done** (2026-12-10); the per-row button moved to the tab, Brais OK'd it |
| `video_gen` model key | `plugins/video_gen/openrouter/__init__.py` | config only (`video_gen.model`; `docker/config.yaml` is first-boot only, so a `boot_reconcile` override) | todo; the file stays patched for the data policy until wave 2 item 8 lands, so do both together |
| Dead (X): `holds_messaging_adapter` wrapper, stale hy3 "recommended" tag | `gateway/profile_routing.py`, `hermes_cli/models_catalog_static.py` | — | PR #600 |
| `social` toolset off by default | `tools/toolsets.py` (one of its two hunks; `_DEFAULT_OFF_TOOLSETS`) | `register_tool(default_platforms=("explicit-only",))`, as `plugins/bl_site` | PR (2026-12-21) |
| Dead (X): Seedream 4 in the FAL image catalog (#325) | `tools/image_generation_catalog.py` | — | PR (2026-12-21): unreachable since boot forces `image_gen.provider: openrouter` on every profile (FAL dropped, 2026-12-16) |
| Cosmetic (X): 3 i18n rewordings, `api.ts` type reorder, terminal log keys | `web/src/i18n/{af,ga,hu}.ts`, `web/src/lib/api.ts`, `terminal_backends/*` | — | i18n done (2026-12-21, leftovers of the cron Copy/Export patch); `api.ts` already upstream's; terminal log keys todo |

## Wave 2 — upstream PRs (each needs Brais's OK: it publishes under his account)

Checked against `upstream/main` of 2026-12-09 (read, not run). Upstream closes a PR whose fix is already
on main (`implemented_on_main`), so re-check each item against a fresh `upstream/main` right before
porting it, and reproduce it there first.

**PR candidates, in order** (small, high-confidence and generic first):
1. ~~Host-less HTTP/1.0 probes on a `0.0.0.0` bind~~: dropped, not sent (2026-12-21). Upstream refuses a
   request with no Host on purpose since #13530, and our reason (Zeabur's probes) left with Zeabur.
   Items 2 and 3 already have open upstream PRs (#63121 cron, #144344 auxiliary, #155597 timezone):
   nothing to send, ours goes when they land.
2. `provider_routing.data_collection` missing on cron and auxiliary calls (`cron/scheduler.py` builds the
   agent without `provider_data_collection`; `agent/auxiliary_client.py` never sends it), then image/video.
   A privacy leak for anyone who sets `deny`.
3. Timezone cache keyed on the config file's stat (`hermes_time.py` caches until `reset_cache()`).
4. Truncated tool-call arguments get "write smaller" retries (`agent/turn_tool_validation.py` gives up at once).
5. Cron: per-run wall-clock ceiling + stack dump when it fires (`HERMES_CRON_MAX_RUNTIME`; upstream has
   only the idle watchdog). As config (`cron.max_runtime_seconds`), not an env var: upstream rejects
   new `HERMES_*` env vars for behaviour. Then: fail a run ending on a leaked DSML tool call; mark a job
   `interrupted` after a SIGKILL (upstream only flips the ledger row).
6. SQLite exit-safe connections + registry `atexit` close (interpreter-exit hang; ~15 files, split it).
7. Skills: an over-budget SKILL.md may shrink; whole-file writes need a read mark with a digest; then the
   curator's per-skill size flags (upstream has one prompt sentence).
8. Dashboard: HTML 503 when the auth provider is down, security headers on login pages, public URL
   authoritative for prefix/origin. `?profile=` on public read routes goes to their security channel
   first (`SECURITY.md`), never a public PR.
9. Small ones: models.dev offline snapshot; quiet BrokenPipe in `hermes_cli/main.py`; desktop toast
   teardown guard; terminal snapshot must not re-export HOME/HERMES_HOME; web_search backoff on the
   configured provider before the keyless rescue.
10. Turn-start "message received" ack: upstream acks by emoji reaction on Discord/Photon/Relay only, never
    Telegram, no text, no config key. Offer it off by default. Moved here from wave 1: no plugin hook fits
    (`pre_gateway_dispatch` runs before auth, `post_gateway_admission` binds no session, `pre_llm_call`
    comes after the agent build).

11. `tests-js/windows-bundled-helpers.test.mjs`: the wrapper gives its `node --test` child a 30 s
    `execFileSync` budget but keeps vitest's 5 s test timeout, so the vitest timeout fires first on a slower
    runner (red on two of three runs of our PR 645, 4 vCPU). Fork patch since the v1.0.3 merge: the test
    passes `30_000` as its timeout. Draft PR text: *"test(js): let the Windows helper wrapper wait as long as
    its child. The wrapper runs `node --test` with a 30 s `execFileSync` timeout, but vitest's default 5 s
    test timeout fires first on runners smaller than Blacksmith's 16 vCPU. Pass the same 30 s to the test."*
12. `tests/e2e/core/dashboard/test_dashboard_auth.py` `test_public_exemptions_hold_their_own_contract`:
    its docstring allows a public route that refuses an uncredentialed call itself (401/403), but the
    code allows that only for non-GET methods and demands 200 from every public GET. Our five public
    GETs carry their own credential (`/conectar*`: signed order link or session cookie, 403 without;
    `/api/bl/knowledge*`: per-client bearer token, 401 without), so e2e was red on `main`.
    Answering 200 anonymously would expose client data, so the fix is the test.
    Fork patch since 2026-12-14 (PR 645): a public GET may answer 200, 401 or 403; the leak check still
    reads every body. Draft PR text: *"test(e2e): let a public GET refuse a caller without its own
    credential. The contract's docstring allows a public route that returns 401/403 itself, but the
    GET branch demanded 200, so a public GET that carries its own token (a signed link, a bearer
    header) fails it. Accept 200/401/403 for GETs; the secret-leak check is unchanged."*
13. `tests/agent/prompt_cache_lifecycle/test_warmer_races.py`
    `test_a_reset_never_lands_between_the_epoch_check_and_the_add`: flaky on our 4-vCPU runners since
    the v1.0.3 merge (3 of ~15 full CI runs, always `assert paused.wait(5)`). Its `worker_trace` and
    `reset_trace` returned themselves for every frame, so `sys.settrace` line-traced the whole OpenAI
    SDK round trip; locally that made the worker 3x slower to reach the pause (0.67 s vs 0.23 s), and a
    loaded shared runner overran 5 s. The file's two other traced tests return `None` and never flake.
    Fork patch since 2026-12-15: each trace returns itself only for the frame it watches; the same
    events reach it, and with the lock removed the test still fails. Draft PR text: *"test(prompt-cache):
    trace only the watched frames in the reset/add race test. worker_trace and reset_trace returned
    themselves for every frame, line-tracing the whole SDK round trip, which overruns the 5 s waits on
    a loaded small runner. Return the trace only for _add_to_session_totals, session_totals_lock and
    reset_session_state; the same call/line/return events arrive, and the test still fails without
    the shared lock."*
14. `tests/gateway/test_shutdown_spool_limits.py`
    `test_recovery_payload_memory_does_not_scale_with_backlog`: fails alone on upstream's own v1.1.2
    tree (18.5 MB against 4 MB). `recover_pending_to_db` imports `gateway.session_transcript` on first
    use, and `tracemalloc` counts those ~630 modules as payload memory. Fork patch since the v1.1.2
    merge: import it before tracing starts; the 4 MB limit is unchanged. Draft PR text: *"test(gateway):
    import the transcript module before measuring spool recovery. Run on its own, the test measures the
    first import of gateway.session_transcript (~18 MB), not the payloads. Import it before
    tracemalloc.start(); the limit stays at 4 MiB."*

15. `tests/terminal_backends/test_plugin_shell_lifecycle.py`
    `test_kill_and_stream_clients_get_the_sessions_environment_outside_its_scope`: failed on both full
    CI runs of the v1.1.2 merge, passes on Ubuntu 24.04. It symlinks `env` under another name, and our
    `ubuntu-latest` is 26.04, whose coreutils is one multi-call binary that picks its applet by name
    (upstream runs on 24.04). Fork patch since that merge: a two-line `exec env "$@"` wrapper. Draft PR
    text: *"test(terminal): wrap env instead of symlinking it. On Ubuntu 26.04 coreutils is a multi-call
    binary, so env under another name exits 1 and the session never starts."*

**Check before writing anything:** `_ALWAYS_STRIP_KEYS` vs passthrough (run upstream's
`_sanitize_subprocess_env` with `GITHUB_TOKEN` first); Slack word-boundary continuation (upstream PR
#124241 may still be open: support it, do not duplicate).

**Checked and rejected as a swap (2026-12-10):** `agent.stream_max_lifetime` does not replace our
streaming call deadline (`_kill_at_deadline`). Upstream's cap is per stream attempt and a cut counts as
transient, so the stream reopens up to `HERMES_STREAM_RETRIES` (2) more times, each with the full cap:
one call could again run 3 x 600s = the 1800s run ceiling, the 2026-09-30 auditor failure. Ours bounds
the whole call and hands the error to the turn loop. Keep it; offer upstream an option that makes the
cap cover the call, if ever.

**Drop ours, nothing to send:** the k8s serviceaccount check (PR #600; Coolify is Docker). Not droppable
after all: the image-modality retries are tangled with the fallback model and the data policy in one
file; the version-probe fix still has a caller on our base (it goes away at the next upstream merge);
the python-multipart floor is a CVE pin upstream does not hold in core; ddgs left no code.

**Keep fork-only:** cross-turn repeat-tool-call notice (upstream's stall guard is per turn, 3rd
consecutive repeat; ours is cross-turn from the 2nd, a threshold argument upstream would close);
SIGUSR1 stack dump (SIGUSR1 is upstream's in-band restart); `hermes cron --profile` parser break
(upstream honours `-p` after a subcommand on purpose; verify the reason still holds now that the
per-job `profile` field is gone, then drop it).

## Wave 3 — extension points to ask upstream for (open a discussion/issue first)

| Hook to request | Unblocks |
|---|---|
| `register_http_router(router, public_paths=…)` at root, and a way to queue (not run) "Run now" | `hermes_cli/web_server.py` + `public_paths.py` seams; `fork_ext/web.py` (`/api/delegate`, rental webhook, cron trigger, `/health`) |
| Cron lifecycle: `on_cron_job_start/end`, `cron_pre_run` guard, job `metadata` dict, `cron_workdir_provider` | kickoff ping, run guard / profile dispatch, isolated `git clone --local`, `prompt_source`, `progress_ping` (`cron/scheduler.py`, `cron/jobs.py`, `tools/cronjob_tools.py`) |
| `register_cron_cli_extension` | `hermes_cli/cron.py`, `hermes_cli/subcommands/cron.py` (6+2 seams) |
| Webhook route modes | `trigger_cron_job_id` in `gateway/platforms/webhook.py` (auditor) |
| Terminal spawn wrapper + file-access policy | tenant Landlock sandbox (`terminal_backends/*`, `agent/file_safety.py`, `tools/file_operations.py`). Highest risk: last |
| `MessageEvent.topic_profile` | Telegram topic → profile routing (`plugins/platforms/telegram/adapter.py`) |
| Extra hardline (never-approvable) command patterns from config or a plugin | `git commit --no-verify` / `-n` block in `approval/detection/patterns.py`. Not a `pre_tool_call` plugin: the hardline is fail-closed core, a plugin that fails to load fails open |
| A "default off" flag for plugin toolsets (`register_tool(..., default_enabled=False)` or a manifest key) | `plugins/bl_site` (#597) and `plugins/social` register with `default_platforms=("explicit-only",)` to stay off |
| Secret source for the frozen launch env / child env overlay | `agent/secret_scope.py`, `gateway/run.py`, `terminal_backends/local.py` (multiplex launch scope); try `register_secret_source` first |

## Wave 4 — the image and the package

- Own Dockerfile `FROM` upstream's image (or a pinned build of it) with our layer: apt extras, cont-init `03-biglobster-config`, s6 grace, build-sha stamp, baked catalog plugins, `pyproject` constraint floors.
- Our plugins and modules leave the repo as a pip package on the `hermes_agent.plugins` entry point; Hermes pinned by tag and bumped by a bot PR that waits for the next batched deploy (like `ops/model-watch.md`).

## Upstream merges — what each one freed or added

Every upstream merge (the weekly sync, `ops/upstream-merge/weekly-sync-routine.md`) records its line
here. Counted with `scripts/ci/count_upstream_patches.sh <tag>` (upstream files the fork patches; runtime
leaves out tests, CI and docs, CI is `.github/`).

| Merge | Runtime files | `.github/` | Freed | Added (why unavoidable) |
|---|---|---|---|---|
| v1.0.3 (PR 645) | 99 → 98 | 48 → 47 | `cron/scheduler_preflight.py`: the fork's `satellite_delivery_adapters` wrapper, now upstream's per-platform `cron_delivery_adapters`. Also a stale `_check_disk_usage_warning` call an older merge had kept in `tools/terminal_tool.py`, and our `azure/login` pins in two upstream-only workflows | `lint.yml`: a 2-line seam (the ty gate step calls the fork drop-in `scripts/ci/upstream_merge_ty_gate.py`; the step takes no base input). `tests-js/windows-bundled-helpers.test.mjs`: a timeout, until wave 2 item 11 lands. `tools/file_operations.py` moved upstream to `tools/builtin/files/operations.py` with our tenant-sandbox hunk; same patch, new path |
| v1.0.8 (PR 715) | 98 → 95 | 51 → 51 | `apps/desktop/src/store/notifications.ts` (upstream now uses `globalThis.clearTimeout`, which never throws without a jsdom window), `hermes_cli/sqlite_util.py` (upstream moved `open_db` into `sqlite_support.py`, which already carried our `ExitSafeConnection` factory), `plugins/platforms/photon/sidecar/package.json` (upstream's pins and lock cover our `@grpc/grpc-js` floor: the lock resolves 1.14.7). `tests/gateway/test_journey_compress_restart_fifo.py`: upstream rewrote the test our flake fix patched; theirs taken | None new. `agent/secret_scope.py`: the process-env seam re-anchored, still 5 lines; upstream moved the scope build into `hermes_cli/secret_snapshot.py` and added `Layer.LAUNCH_ENV`, so the seam now passes the frozen launch env as that layer (`process_env_scope.launch_env_layer`) instead of `setdefault`-ing into a dict. `agent/tool_executor.py` (#236 duplicate-call notice), `gateway/platforms/webhook.py` (`run_event_job`, `trigger_cron_job_id`), `terminal_backends/local.py` (`wrap_argv` now wraps upstream's new `_launch_prefix`) re-anchored onto upstream's refactors |
| v1.1.2 (PR 789) | 97 → 96 | 52 → 51 | `hermes_cli/config.py` (upstream #133709 caches the defaults of a home without config.yaml, our test-speed patch; theirs taken with its test), `hermes_cli/dashboard_auth/request_utils.py` (upstream now checks the external origin of every signed-in dashboard write, which our "dashboard with a public URL" rule did for one case; `middleware.py` keeps only our provider-unreachable page), `.github/workflows/e2e-desktop-core.yml` (an old checkout pin; upstream's copy whole) | `agent/read_deny_index.py`: a 3-line E-class seam. Upstream's search filter (`tools/builtin/files/result_paths.py`) now calls `read_block_error` there directly, skipping `get_read_block_error` where our tenant check sat, so a symlink in a rental's home surfaced another profile's file names; the check moved down into `read_block_error`, which `get_read_block_error` also calls. A plugin hook on the read denylist would retire it (wave 2 candidate). `agent/turn_tool_validation.py`: upstream moved the invalid-arguments path into `_recover_invalid_json_args`; our #211 "write smaller" retries moved out to `hermes_cli/fork_ext/truncated_tool_args.py`, leaving a 4-line seam (was ~50 inline lines). `agent/chat_completion_helpers.py`: upstream moved the stream watchdog into `chat_completion_stream_monitor.py`; only `_kill_at_deadline` stays. `terminal_backends/local.py` / `process_registry.py`: `wrap_argv` now wraps upstream's new `agent_job_prefix` (nice) too. Shrunk to fit upstream's 2,000-line file cap: `persistence/sqlite/_holder.py` (fork exit-time close, 80 → 6 lines; the rest is `persistence/sqlite/_fork_exit.py`, ours, inside the storage layer because only that may import the backend) and `agent/tool_executor.py` (#236, 9 → 3 lines; `duplicate_calls.raw_result_notice`). `tests-js/install-e2e-red-tracker.test.mjs`: 2 lines, not counted here. Its new job walk follows `stable-release.yml` into upstream's `ci.yaml`, which the fork deleted; a called workflow missing from the checkout now counts as one job, so the test keeps running (retires if upstream tolerates a missing workflow). `tests-js/product-builders.test.mjs`: one timeout, 30 s to 90 s (seven compiles took 23 s and 31 s on the fork's 4-vCPU runners). |

Noted on v1.1.2: upstream's opt-in `agent.stream_max_lifetime` cuts a stream that never ends, per attempt; our
`_kill_at_deadline` bounds the whole call by `request_timeout_seconds`, retries included. Adopting upstream's
would retire that seam if a per-attempt cap is enough (wave 2 candidate). The 13 `plugins/skill_drafts/` seams
from PR 783 were not in the baseline on main; this merge records them with its own three.

Noted on v1.0.8: upstream's `Layer.LAUNCH_ENV` is the layer our frozen-launch-env seam needs; upstream passes it
only from `launch_secret_scope`, never from `build_profile_secret_scope` (the authorization and cron-delivery
paths). An upstream PR that passes it there for the process's own home would retire the seam (wave 2 candidate).

Noted on v1.0.3: the frozen-launch-env seam in `agent/secret_scope.py` broke without a conflict (upstream
renamed `_is_process_home`; a `NameError` that would have silenced Telegram under multiplex). That is the
cost of the wave 3 "secret source" row, so it moves up.

## Private-name seams: the silent breaks

A fork file cannot conflict, but it can import or read an upstream name with a leading underscore,
which upstream may rename at any time (the `_is_process_home` break above). `scripts/fork_private_seams.py`
lists every such reach: 64 seams in 22 fork files when it landed (2026-12-22, baseline in
`scripts/fork_private_seams.json`). It runs as a fork guard in the nightly rehearsal (`FORK_GUARDS` in
`scripts/upstream_rehearsal.py`). It reports a baselined name that the merged upstream no longer binds, and any
new seam. It is not in upstream's `scripts/check`, because adding it there would patch an upstream file.
`agent._attr` seams are runtime state and cannot be judged statically, so tests cover them. The
baseline is a burn-down list: replace a seam with a public API, or ask upstream for one (wave 3), and
run `--update`.

## CI side effect to remember

A patch in a hub module widens CI: the test selector follows imports, so a fork module named by a core file pulls the whole suite. Measure with `CHANGED_FILES='["<path>"]' python3 scripts/ci/select_tests.py --out /tmp/sel.txt`.

Measured 2026-12-10 (after #597-#600). The goal is narrow selection for the files we change often, not for every file:

| Changed file | Selection | Why / status |
|---|---|---|
| `tools/bl_site_*_tool.py`, `plugins/shorts/*`, `agent/memory_curator.py` | 7-16 test files | done (#597-#599) |
| `hermes_cli/fork_ext/boot_reconcile.py` | 36 test files | done: `.env` helpers moved to `fork_ext/env_pins.py`, so `process_env_scope` (reached from `agent/secret_scope.py`) and `provision_bl_client` no longer import it |
| `scripts/provision_bl_client.py` | full suite | `web_server.py` → `fork_ext/web.py` → `bl_rental_webhook` → provision. Left as is (Brais, 2026-12-10): a full run now and then is acceptable. If it ever matters: the webhook as a dashboard plugin route (`/api/plugins/<name>/`) or `register_http_router` (wave 3); payment path, URL changes |
| `cron/fork_ext/max_runtime.py` | full suite | patch inside `cron/scheduler.py`, no plugin hook. Left as is (Brais, 2026-12-10): 2 commits in 3 months. Wave 2 candidate as `cron.max_runtime_seconds` |
| `hermes_cli/fork_ext/env_pins.py`, `process_env_scope.py` | full suite | by design: they are part of the secret scope every run reads |
| `hermes_cli/fork_ext/config_pins.py` | full suite | by design, like `env_pins`: the per-profile half of the boot's config reconcile, imported by `provision_bl_client` so a new rental's config matches the next boot (2026-12-16); `boot_reconcile` re-exports it |
