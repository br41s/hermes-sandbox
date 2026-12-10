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
| `shorts` toolset in built-in TOOLSETS | `tools/toolsets.py`, `hermes_cli/plugins.py` (`_FORK_TOOLSETS`) | plugin toolset (already registered by `plugins/shorts`); stays default-on, the rented Social Shorts job sets no toolsets | PR #599 |
| Cron Copy / Export in the panel | `web/src/pages/CronPage.tsx`, `web/src/lib/api.ts`, 17 `web/src/i18n/*.ts` | plugin dashboard tab or `cron:top` slot + `register_locale_dir` | todo; **UX changes (row button → toolbar): ask Brais** |
| `video_gen` model key | `plugins/video_gen/openrouter/__init__.py` | config only (`video_gen.model`; `docker/config.yaml` is first-boot only, so a `boot_reconcile` override) | todo; the file stays patched for the data policy until wave 2 item 8 lands, so do both together |
| Dead (X): `holds_messaging_adapter` wrapper, stale hy3 "recommended" tag | `gateway/profile_routing.py`, `hermes_cli/models_catalog_static.py` | — | PR (`chore/drop-dead-fork-hunks`) |
| Cosmetic (X): 3 i18n rewordings, `api.ts` type reorder, terminal log keys | `web/src/i18n/*`, `web/src/lib/api.ts`, `terminal_backends/*` | — | todo; check each with Brais's panel use before dropping |

## Wave 2 — upstream PRs (each needs Brais's OK: it publishes under his account)

Ordered by value; each is self-contained and has an incident behind it.

1. Overall request deadline for streaming and non-streaming calls (`agent/chat_completion_helpers.py`, stream monitor). OpenRouter trickle, 2026-09-22/30.
2. SQLite `ExitSafeConnection`, atexit close of holders (~15 files: `sqlite_support.py`, `persistence/sqlite/*`, `hermes_cli/sqlite_*`, `gateway/platforms/api_server_*`, `kanban_db_connect.py`, code-health rule HX901). Interpreter-exit hang.
3. Skills: size cap lets an over-budget SKILL.md shrink, whole-file writes need a current read mark, curator flags intra-skill bloat, review prompts patch SKILL.md (`tools/skill_manager_*`, `agent/curator.py`, `agent/background_review.py`). Auditor skill frozen at 100,529 chars.
4. Cron robustness: per-run max runtime, watchdog stack dump, visible "interrupted" state, jobs.json pre-write backup, fail on a leaked DSML tool call (`cron/scheduler.py`, `cron/scheduler_provider.py`, `cron/jobs.py`).
5. Truncated tool-call arguments get "write smaller" retries (`agent/turn_tool_validation.py`, `agent/turn_context.py`).
6. Dashboard hardening: security headers on login pages, `?profile=` requires a session, HTML 503 when the auth provider is down, public URL authoritative for prefix/origin/status, Host-less HTTP/1.0 probes (`hermes_cli/dashboard_auth/*`, `web_routers/status.py`, `webapp_page_policy.py`, `web_server_boundary.py`, `web_server_dashboard.py`).
7. Turn-start "message received" ack (`display.turn_start_ack` / `_text`, tier defaults, normaliser in `gateway/display_config.py`; fire-and-forget send in `gateway/run.py` + `gateway/run_inbound.py`; our patches in upstream's `tests/gateway/conftest.py` and `tests/e2e/` go with it). Moved here from wave 1 on 2026-12-10: no plugin hook fits — `pre_gateway_dispatch` runs before auth, `post_gateway_admission` binds no session (so `ctx.post_message` refuses) and also fires for queued messages, `pre_llm_call` comes after the agent build and would block it.
8. Cross-turn repeat-tool-call notice (`agent/tool_executor.py` + `hermes_cli/fork_ext/duplicate_calls.py`; 14–44% of tool calls in long runs are exact repeats). Moved here from wave 1 on 2026-12-10: `transform_tool_result` runs BEFORE persistence, so an appended notice is hidden inside an oversized result's file and breaks JSON-aware paging; our hunk appends after persistence on purpose.
9. `hermes cron … --profile` no longer switches the store it edits (`hermes_cli/_parser.py`, #57).
10. Smaller ones, batchable: `provider_routing.data_collection` on auxiliary and cron calls; terminal snapshot must not override HOME/HERMES_HOME; `_ALWAYS_STRIP_KEYS` beats passthrough; web_search in-call retry and fallback; vision fallback when the model lacks image input; Moonshot free-form object params; models.dev offline snapshot; satellite delivery adapters (verify what v0.23 already fixed); timezone cache keyed on config stat; version probe without inherited pipes; k8s detection via serviceaccount; SIGUSR1 stack dump; quiet BrokenPipe; config defaults cache; Nous dashboard-auth User-Agent; Slack word-boundary continuation; ddgs lazy install; OpenRouter image_gen modality negotiation / Image-API redirect / 404 text; fal Seedream 4 catalog entry; python-multipart floor; desktop toast teardown guard.

## Wave 3 — extension points to ask upstream for (open a discussion/issue first)

| Hook to request | Unblocks |
|---|---|
| `register_http_router(router, public_paths=…)` at root, and a way to queue (not run) "Run now" | `hermes_cli/web_server.py` + `public_paths.py` seams; `fork_ext/web.py` (`/api/delegate`, rental webhook, cron trigger/copy, `/health`) |
| Cron lifecycle: `on_cron_job_start/end`, `cron_pre_run` guard, job `metadata` dict, `cron_workdir_provider` | kickoff ping, run guard / profile dispatch, isolated `git clone --local`, `prompt_source`, `progress_ping` (`cron/scheduler.py`, `cron/jobs.py`, `tools/cronjob_tools.py`) |
| `register_cron_cli_extension` | `hermes_cli/cron.py`, `hermes_cli/subcommands/cron.py` (6+2 seams) |
| Webhook route modes | `trigger_cron_job_id` in `gateway/platforms/webhook.py` (auditor) |
| Terminal spawn wrapper + file-access policy | tenant Landlock sandbox (`terminal_backends/*`, `agent/file_safety.py`, `tools/file_operations.py`). Highest risk: last |
| `MessageEvent.topic_profile` | Telegram topic → profile routing (`plugins/platforms/telegram/adapter.py`) |
| Extra hardline (never-approvable) command patterns from config or a plugin | `git commit --no-verify` / `-n` block in `approval/detection/patterns.py`. Not a `pre_tool_call` plugin: the hardline is fail-closed core, a plugin that fails to load fails open |
| A "default off" flag for plugin toolsets (`register_tool(..., default_enabled=False)` or a manifest key) | `plugins/bl_site` registers with `default_platforms=("explicit-only",)` to stay off (#597); `social` in `_DEFAULT_OFF_TOOLSETS` (`tools/toolsets.py`) |
| Secret source for the frozen launch env / child env overlay | `agent/secret_scope.py`, `gateway/run.py`, `terminal_backends/local.py` (multiplex launch scope); try `register_secret_source` first |

## Wave 4 — the image and the package

- Own Dockerfile `FROM` upstream's image (or a pinned build of it) with our layer: apt extras, cont-init `03-biglobster-config`, s6 grace, build-sha stamp, baked catalog plugins, `pyproject` constraint floors.
- Our plugins and modules leave the repo as a pip package on the `hermes_agent.plugins` entry point; Hermes pinned by tag and bumped by a bot PR that waits for the next batched deploy (like `ops/model-watch.md`).

## CI side effect to remember

A patch in a hub module widens CI: the test selector follows imports, so a fork module named by a core file pulls the whole suite. Known remaining case: `hermes_cli/web_server.py` → `fork_ext/web.py` → `bl_rental_webhook` → `scripts/provision_bl_client.py` (wave 3, `register_http_router`).
