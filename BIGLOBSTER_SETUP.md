# Hermes Architect Agent — BigLobster Integration

Hermes runs as a Coolify app on the same server as BigLobster and communicates over the internal Docker network (`coolify`). The COO delegates long-running tasks to it asynchronously.

## How it works

```
BigLobster COO
  → POST http://hermes:9119/api/delegate
                               └─ runs agent in background thread
  ← POST https://biglobster.top/api/hermes-callback  (async, when done)
BigLobster sentinel.js
  → notifyCeo() → Telegram message to CEO
```

---

## Infrastructure

| Component | Value |
|-----------|-------|
| Service name | `hermes` (Coolify app `nqonduf6dnveg889xjvoubbw`, same server as BigLobster) |
| Internal URL | `http://hermes:9119` |
| Public URL | `https://app.biglobster.top` (panel, Nous OAuth); `https://hermes.biglobster.top` for customers and machine calls (`ops/README.md`) |
| Repo | `github.com/br41s/hermes-sandbox` |
| Docker image | `ghcr.io/br41s/hermes-sandbox:latest` |
| Deploy method | **Docker image from GHCR** (not git autodeploy — see Deploy section) |

---

## Deploy Process

⚠️ Hermes does NOT autodeploy from git push. It is a prebuilt image: GitHub Actions (`.github/workflows/ghcr-publish.yml`) publishes it to GHCR on every push to `main`, and `scripts/deploy.sh` is the only way it reaches the server.

### Why
The image is 2.7GB (Playwright + Chromium + Python + Node), so it is built once and published rather than built by the host.

### Current flow

1. Merge changes to `main`
2. `git checkout main && git pull`, then `scripts/deploy.sh`. Actions has already published the image, so the script stops the app, moves the image tag to `sha-<commit>`, starts it and verifies. `--dry-run` prints every command without running one. `--build` builds via Cloud Build first (needs `$GHCR_TOKEN`), only for when Actions is unavailable; that path packages the *working tree*, so verify with `grep ENTRYPOINT Dockerfile` → `/init`. Details: "Deployment" in `CLAUDE.md`.

### Config-only changes (no rebuild needed)

For model changes or env var updates, use the Coolify app's Environment Variables instead:
- `HERMES_DEFAULT_MODEL` — overrides model in config.yaml on every boot
- Takes effect on the next restart of the app (no image rebuild needed)

### Three different "restarts" — don't confuse them

(Cost a long debugging session on 2026-06-09.)

- **Restarting the app in Coolify** recreates the container on the image tag it already has. It brings **no new code**: that takes `scripts/deploy.sh`. Restarting after a code change without deploying = nothing changes.
- **A full container restart re-runs the cont-init hooks** (`01-hermes-setup`, `03-biglobster-config`, …) before the dashboard/gateway start.
- **"Restart Gateway" in the web panel** only restarts the `main-hermes` s6 service — it does **not** re-run cont-init. So **`config.yaml` edits + a panel gateway-restart are safe and fast**; use that for model/config changes, not a container restart.

### Boot-hang risk in cont-init (fixed in #18)

`03-biglobster-config` clones/pulls each profile's `repos.txt` on every container boot. Before #18 those git calls had no timeout and no `GIT_TERMINAL_PROMPT`, so a network stall or an expired token **hung the entire boot** — cont-init blocks before the dashboard starts, so the panel never comes up. #18 wrapped them in `timeout` + `GIT_TERMINAL_PROMPT=0` + `GIT_HTTP_LOW_SPEED_*`. Symptom of the bug: boot log stalls right after `[03-biglobster] Synced env vars…` with no following `exited 0`. Make sure the running image includes #18 (rebuild after merging it — the running image only has it once rebuilt).

---

## Troubleshooting: panel slow / "not loading"

Observed 2026-06-09 and root-caused to **model latency, not infrastructure**. Triage in order:

1. **Edge health (no auth):** `curl -sS -o /dev/null -w "%{http_code} %{time_total}s\n" https://app.biglobster.top/api/dashboard/plugins`. Fast 200 ⇒ backend is alive; the problem is downstream (authenticated endpoints or the browser).
2. **Browser cache:** a stale cached app bundle shows old nav while plugins still appear (plugins load at runtime, so they're not a reliable tell). Hard-refresh / incognito. Confirm the loaded bundle in DevTools console: `[...document.scripts].map(s=>s.src).filter(s=>s.includes('/assets/index-'))`.
3. **Metrics (Coolify panel, or `docker stats` on the server):** **CPU ~0% + RAM not maxed** while data pages hang ⇒ the backend is *waiting*, not working — it is **not** resource pressure.
4. **Volume:** in the container, `time dd if=/opt/data/state.db of=/dev/null bs=4M` and `cat /proc/loadavg`. Fast read + low load ⇒ the volume is fine (don't blame infra).
5. **The real cause (this incident):** a slow model. `owl-alpha` ran **7–25 s per call**; after a gateway restart the gateway drains a cron/telegram backlog, each turn blocking on slow LLM calls (network wait → 0% CPU), and `/api/status` (a synchronous DB query on the async event loop) queues behind it → panel hangs ~20 min then self-recovers. **Fix: switch to a fast model** (e.g. `deepseek/deepseek-v4-flash-0731`). Always name the **dated** OpenRouter slug: the undated `deepseek/deepseek-v4-flash` alias resolves to the *oldest* snapshot (0423, $0.087/M input) — `-0731` is $0.065/M for the same speed. "No version" means "most expensive version". Note the `auxiliary.*` models (`title_generation`, `compression`, `skills_hub`, `session_search`, `curator`, …) are configured **separately** and must be switched too.
6. **Catch it live:** `pip install py-spy && py-spy dump --pid <dashboard_pid>` during a hang shows the exact stuck line.

`dashboard.show_token_analytics` (default **off**) gates the **Analytics** tab and the **Models** cost/token breakdown — set it `true` if those look "missing" from the panel.

## Cron prompt security guard

Cron prompts are scanned (`tools/cronjob_tools.py`). A `curl`/`wget` combined with a secret variable (`$…KEY/TOKEN/SECRET/API…`) in the URL, in `--data`, or in an `Authorization` header is **blocked** (`exfil_curl_*` patterns) and the job won't run. To hit GitHub or any API from a cron job, use the **native tools** — `gh pr create`, the github skills, `web`/exa — since git and `gh` are already authenticated in the container. Never hand-roll a `curl` with a token in a cron prompt.

## Agent git commit guard

A client-side pre-commit guard (`scripts/git-guard/`, installed into every agent clone via `core.hooksPath` in `03-biglobster-config` §6c) blocks the **blind `git add -A` mass-deletion** class that 404'd the blog for ~22h on 2026-06-22 (commit `dd0e1f5`, 48 deleted cover images). It blocks any commit deleting more than `N` tracked files (default 10; override `HERMES_ALLOW_MASS_DELETION=1`) and chains to each repo's own `.githooks/pre-commit` for per-project broken-ref checks (biglobster's `validate-assets.sh`). Blocked commits alert the incidents Telegram thread via the watcher. `git commit --no-verify` is hard-blocked so the guard can't be bypassed. The account is GitHub Free + private, so this client-side hook is the **only** enforcement path (no Actions / branch protection / server hooks). Full design: [`ops/security/git-commit-guard.md`](ops/security/git-commit-guard.md).

---

## Coolify environment variables (Hermes app)

| Variable | Required | Description |
|----------|----------|-------------|
| `OPENROUTER_API_KEY` | Yes | OpenRouter API key |
| `HERMES_CALLBACK_SECRET` | **No, left unset on purpose** (2026-12-16) | Gate on `/api/delegate`: its holder runs any prompt in any profile, default included. Nothing calls the endpoint any more (BigLobster dropped its COO integration), so unset keeps it closed: 503 to any request carrying `x-hermes-secret`, 401 without. Unsetting it in Coolify is not enough: boot never removes a line, and `/opt/data/.env` overrides the service env, so the old line there must be deleted by hand (as `hermes`) before the restart. To reopen, set a new value and restart; boot keeps it out of rented tenants (`TENANT_EXCLUDE`). |
| `HERMES_CALLBACK_URL` | Yes | `https://biglobster.top/api/hermes-callback`. Its origin is the only one that receives the raw `x-hermes-secret` on a callback (see *Delegate callbacks*). |
| `HERMES_DEFAULT_MODEL` | Yes | Active model. Target: `deepseek/deepseek-v4.1-flash` (see *Model* below) |
| `HERMES_MAX_ITERATIONS` | No | Max agent turns per task (default: 60) |
| `HERMES_DASHBOARD` | Yes | Set to `1` to start the web dashboard on port 9119 |
| `HERMES_DASHBOARD_OAUTH_CLIENT_ID` | Yes | Nous Portal OAuth client ID (`agent:{id}`). Required for the non-loopback `0.0.0.0` dashboard bind (see [`ops/security/dashboard-auth-lockdown.md`](ops/security/dashboard-auth-lockdown.md)). (`HERMES_DASHBOARD_INSECURE` is retired and ignored.) |
| `HERMES_DASHBOARD_PUBLIC_URL` | Yes | `https://hermes.biglobster.top` (no trailing slash). Drives the OAuth callback URI, `Host`/`Origin` validation, and the public-dashboard hardening: own-origin cookie writes, `X-Forwarded-Prefix` ignored, anonymous `/api/status` redacted. Cookie `Secure`/`__Host-` comes from `dashboard.trusted_proxies` (pinned on `main` at boot). |
| `TELEGRAM_BOT_TOKEN` | No | Token for direct CEO ↔ Hermes Telegram chat (@b_l_hermes_bot) |
| `TELEGRAM_ALLOWED_USERS` | No | CEO's Telegram user ID for direct access |
| `EXA_API_KEY` | No | Exa web search API key — activates the `web` toolset |
| `HUGGINGFACE_API_KEY` | No | HuggingFace token — activates `video_gen` (text-to-video) |
| `PEXELS_API_KEY` | No | **BigLobster's own** Pexels key — stock B-roll when the `shorts` agent runs against biglobster.top's blog. Rented clients need none (Mixkit's free footage) or bring their own (`--pexels-key`, optional), so `03-biglobster-config` holds this back from rented tenant `.env` files exactly like `OPENROUTER_API_KEY`. Only needed if BigLobster itself runs `shorts`. |
| `GITHUB_TOKEN` | No | GitHub PAT (fine-grained, `contents:write` + `pull_requests:write`). At boot, `03-biglobster-config` writes it into `~/.git-credentials` so `git push/clone` over HTTPS works without prompts. Refresh = rotate the token in the Coolify app's env + restart. |

## Coolify environment variables (BigLobster app)

| Variable | Value |
|----------|-------|
| `HERMES_URL` | `http://hermes:9119` |

---

## Model

`deepseek/deepseek-v4.1-flash` via OpenRouter — the standing default (CEO, 2026-09-20), superseding `openai/gpt-5.6-luna`.

> **The table below is the TARGET, not a verified reading.** The last verification against the live service was 2026-10-09 (model roles above). The Coolify app's env is the source of truth, so these values are only true once the vars are set there — confirm with `hermes doctor` after a full container restart.

Set via env vars in the Coolify app — the `03-biglobster-config` boot hook reconciles `config.yaml` on the persistent volume at **every boot**. `docker/config.yaml` in the repo is only the *first-boot seed*: an existing volume keeps its own file, so the env var is the source of truth, not the repo.

| Role | Env var | Value |
|---|---|---|
| Main | `HERMES_DEFAULT_MODEL` | `deepseek/deepseek-v4.1-flash` |
| Fallback | `HERMES_FALLBACK_MODEL` | `z-ai/glm-5.3-flash` |
| Auditor orchestrator | `HERMES_AUDITOR_ORCHESTRATOR_MODEL` | `deepseek/deepseek-v4.1-flash` (live value; the older `-0731` slug in this table was never what the live service held) |
| Auditor system reviewer | `HERMES_AUDITOR_SYSTEM_MODEL` | `moonshotai/kimi-k2.6` |
| Auditor content reviewer | `HERMES_AUDITOR_CONTENT_MODEL` | `moonshotai/kimi-k2.6` |
| Vision (auxiliary) | `AUXILIARY_VISION_MODEL` | `deepseek/deepseek-v4.1-flash` |

**Role changes of 2026-10-09/10 (set in the live service; the model env vars act at the next full container restart):** the reviewers use a different model family than the main model on purpose, so the judge does not share the author's blind spots. `xiaomi/mimo-v2.6-flash` was tried first and **failed as a judge** on the judge's real request (3 useful answers in 9: tool-call stubs from Novita, 51-character preambles from DeepInfra, with and without `data_collection: deny`), so both tiers moved to `moonshotai/kimi-k2.6` (4 of 4 verdicts on the same request). Fallbacks that passed: `deepseek/deepseek-v4.1-flash` (10 of 10, the main family) and `minimax/minimax-m3` (4 of 4). **Check a candidate before pointing a tier at it:** replay the judge's request with `tasks/judge_provider_probe.py` from the workspace, which flags stubs, preamble-only answers and a missing `APPROVE`/`BLOCK`. A reviewer model must also allow `reasoning: {enabled: false}` (`HERMES_AUDITOR_JUDGE_REASONING_EFFORT=off`): `z-ai/glm-5.3-flash` has mandatory reasoning, so it is a valid **fallback** and an invalid judge. The orchestrator stays on the deepseek default (its job pin in `jobs.json` also names it). `OPENROUTER_IMAGE_MODEL` is `microsoft/mai-image-2.7-flash`, with `OPENROUTER_IMAGE_FALLBACK_MODEL=krea/krea-2-medium-turbo`, since 2026-11-22: `bytedance-seed/seedream-5-0-flash` (set by hand) and `seedream-4.5` both answered 404 `ZDR violation (guardrail)`, and Google's image models answer 403 (provider ToS) on this account. Before that it was `bytedance-seed/seedream-4.5` since 2026-10-12: it was `meta/muse-image`, which has no zero-retention provider, so once the account kept ZDR on (2026-10-10) every cover generation answered 404 `ZDR violation (guardrail)` and the Gap Hunter shipped no article for two nights. Any image model set here must appear in `GET https://openrouter.ai/api/v1/endpoints/zdr`; the OpenAI, FLUX, Grok and Meta image models do not.

Code defaults, used only when a var above is unset, are `deepseek/deepseek-v4.1-flash` for **both** tiers — the standing Hermes default. The content default was `openrouter/owl-alpha` until 2026-09-20; that model no longer exists on OpenRouter, so the default was a guaranteed 404 — harmless only because the env var is set. Keep both defaults **live**: a dead default turns a missing env var into a broken gate instead of a degraded one.

Two rules the reconciler enforces, both from incidents:

- **The auditor profile is exempt** from `HERMES_DEFAULT_MODEL` *and* `HERMES_FALLBACK_MODEL`. It drives a tool-calling orchestrator loop, not prose, and has the three separate knobs above. Changing the main model does **not** move the auditor.
- **`fallback_model` must never equal `model.default`** — a fallback pointing at the same upstream is a no-op retry against the same dead/rate-limited provider. Swapping the main model once clobbered both keys on five profiles, silently disabling fallback account-wide (2026-07-02).

Model env vars are read by a **cont-init hook**, so they take effect on a full restart of the app in Coolify only — the panel's "Restart Gateway" does not re-run cont-init. See *Three different "restarts"* above.

### Judge generation bounds (read before touching the deadline)
Both candidate system-reviewer models (`deepseek-v4.1-flash`, `deepseek-v4-flash-0731`) are **reasoning** models with completion budgets of 384k and 943k tokens. The judge call originally sent no cap and did not stream, so its latency had no ceiling and the gate timed out on whatever PR happened to draw a long thinking run — including `biglobster#550`, a 3-file prose diff (2026-09-20). Raising `HERMES_AUDITOR_JUDGE_DEADLINE_SECONDS` from 300 to 420 did not help and could not: the tail was unbounded.

| Knob | Default | What it does |
|---|---|---|
| `HERMES_AUDITOR_JUDGE_MAX_TOKENS` | `8000` | Hard cap on reasoning **plus** verdict — it is one budget. A truncated verdict **fails the gate closed** (exit 4), never returns partial. Floor 256. Measured 2026-09-20: a verdict-only call uses ~900 tokens; a `low` call needs ~22k, so turning reasoning on means raising this and the deadline together. |
| `HERMES_AUDITOR_JUDGE_REASONING_EFFORT` | `off` | `off` sends `reasoning: {enabled: false}` — explicit, because deepseek-v4.1-flash reasons **by default** at `high` when the field is absent. `low`/`medium`/`high` send `reasoning_effort` (this model honours `max/high/low` as qualitative levels, not a share of the cap: `low` = ~22k tokens, ~13 min). `none` sends nothing, for a model that rejects the field. |
| `HERMES_AUDITOR_JUDGE_DEADLINE_SECONDS` | `420` | Outer backstop for a hung socket. Fits a verdict-only call (39s measured) and a full 8000-token cap at ~27 tok/s. A `low` call took 812s, past this and past the terminal tool's 600s foreground ceiling — the reason reasoning is off. |

If the gate times out, read the `auditor.llm: judge call ... in Ns (deadline Ns, N% used)` line on stderr first: near 100% means the model ran long (raise the token cap or lower the effort), well under it means the socket stalled upstream.

### owl-alpha instability window (HISTORY — the model is retired)
**`openrouter/owl-alpha` no longer exists on OpenRouter** (absent from the live model list, confirmed 2026-09-20). Everything below is the record of why the chain moved, kept because several guards in the code cite it. It is not configuration.
`openrouter/owl-alpha` was the original model. It hit a stretch of "Provider returned error" failures on OpenRouter around 2026-05-21, so we temporarily switched the default to `deepseek/deepseek-v4-flash`. owl-alpha recovered (2026-06-02) and ran as the active model until superseded by `tencent/hy3` (2026-07-10), then by `openai/gpt-5.6-luna`, and finally by `deepseek/deepseek-v4.1-flash` (2026-09-20). hy3 remains the `fallback_model`. deepseek, which had left the main chain and survived only in the auditor's knobs, is now back at the head of it.

### Vendor segment vs. provider auto-detection (read before changing any model here)
Every model above is served **through OpenRouter**, but the vendor segment of a model ID (`tencent/`, `openai/`, `deepseek/`) is also a provider name in Hermes' alias table (`hermes_cli/models.py`). Any path that *auto-detects* a provider from that segment resolves to the direct vendor API, not OpenRouter, and fails on the missing key:

- `tencent` → `tencent-tokenhub` (TokenHub API), needs `TOKENHUB_API_KEY` — not set here.
- `openai` → the OpenAI provider (Codex CLI / direct API) — same class of hazard, and it now applies to the **main** model.

It's safe for the env-var-driven defaults because they flow through `03-biglobster-config`'s reconciler, which always pairs the model with an explicit `provider: openrouter` in `config.yaml`. The hazard is real for **interactive** switches — `hermes model openai/gpt-5.6-luna` with no `--provider openrouter` — and for any new profile created by hand. Always pass `--provider openrouter`, and confirm with `hermes doctor` (all profiles green) plus the OpenRouter connectivity check.

---

## Direct CEO ↔ Hermes Telegram

The CEO can talk directly to Hermes without going through BigLobster/COO:
- Bot: `@b_l_hermes_bot`
- Configured via `TELEGRAM_BOT_TOKEN` + `TELEGRAM_ALLOWED_USERS` in the Coolify app's env
- After adding/changing these vars, click **Restart Gateway** in the Hermes web panel (not just an app restart)

---

## Gateway

The Hermes gateway handles Telegram messages and BigLobster delegation. It starts **automatically** on every container boot — no manual step needed.

**Boot sequence (s6-overlay, since the 2026-06 upstream upgrade):**
1. `/init` (PID 1) brings up the s6 supervision tree and runs the `cont-init.d` hooks:
   `01-hermes-setup` (UID remap, volume chown, config/SOUL seed, skills sync) →
   `015-supervise-perms` → `02-reconcile-profiles` (recreates per-profile gateway s6
   slots from the volume and **auto-starts any whose last `gateway_state.json` was
   `running`** — this is what restarts the gateway across restarts) →
   `03-biglobster-config` (env sync for main + all per-profile .env files, config key enforcement, MEMORY seed, per-profile template seeding from `docker/profiles/`, per-profile repo sync into `workspace/`, egress check).
2. s6 then starts the supervised `dashboard` service (when `HERMES_DASHBOARD=1`) on port 9119
   and the (no-op) `main-hermes` slot; the container's `CMD` (`sleep infinity`) runs as the
   s6 "main program" so the container stays alive while the dashboard + gateways serve.

The pre-s6 entrypoint that polled `/health` then ran `hermes gateway restart` is gone; the
gateway is now restored natively by `container_boot.py` (cont-init `02`) from the persisted
`gateway_state.json` on the volume.

**To manually restart the gateway** (e.g. after changing Telegram env vars):
the old dashboard's **Restart Gateway** button went with its address (2026-12-28). Stop and start the app in
Coolify; for the gateway alone, the s6 path in `CLAUDE.md` ("Deployment", `/command/s6-svc`).
Changed Coolify variables only arrive with the full stop and start.

---

## Mounted workspaces

The Hermes container's only writable volume is `/opt/data/` (persistent volume, `HERMES_HOME=/opt/data`). The `stage2-hook.sh` cont-init step pre-creates `/opt/data/workspace/` on boot.

> ⚠️ `/workspace/` does **not** exist at the container root. All paths must be under `/opt/data/`.

**Main agent workspace** (manually cloned, used by the default/main profile):

| Container path | Purpose |
|----------------|---------|
| `/opt/data/workspace/FinView` | FinView repo working directory |
| `/opt/data/workspace/WorldHawk` | WorldHawk repo working directory |
| `/opt/data/workspace/grow-shop` | Grow Shop repo working directory |
| `/opt/data/workspace/bl-site-package` | bl-site-package repo working directory |
| `/opt/data/workspace/biglobster` | BigLobster repo working directory |
| `/opt/data/biglobster/` | BigLobster output files (images, reports, exports) |
| `/opt/data/cache/images/` | Auto-saved images from `image_generate` tool |

**Per-profile workspaces** (auto-managed by `03-biglobster-config` section 6 at every boot):

| Container path | Repo | When |
|----------------|------|------|
| `/opt/data/profiles/grow-shop/workspace/grow-shop-api` | `br41s/grow-shop-api` | cloned on first boot, pulled on subsequent boots |
| `/opt/data/profiles/grow-shop/workspace/grow-shop-landing` | `br41s/grow-shop-landing` | cloned on first boot, pulled on subsequent boots |

To add repos for a new profile: create `docker/profiles/<name>/repos.txt` (one `owner/repo` per line) and rebuild the image.

**Isolated BigLobster site checkouts** (auto-managed by `03-biglobster-config` section 6b at every boot):

| Container path | Repo | Used by |
|----------------|------|---------|
| `/opt/data/checkouts/biglobster-seo` | `br41s/biglobster` | SEO/GEO cron (job `20ec3607f2c6`) |
| `/opt/data/checkouts/biglobster-gaphunter` | `br41s/biglobster` | Content Gap Hunter cron (job `ce583d11dedd`) |
| `/opt/data/checkouts/biglobster-infographic` | `br41s/biglobster` | Infographic Engineer cron (job `2988bba27c73`) |
| `/opt/data/checkouts/biglobster-translation` | `br41s/biglobster` | Translation Engineer cron (job `e197e33b0f00`) |

Each is an independent clone (separate `.git`, index, `HEAD`, and locally pinned
`user.email=hermes@agent.local`). Boot clones these repos in full (never shallow):
`git clone --local` cannot hardlink from a shallow source, and the full object copy
timed out the auditor's isolated checkouts (2026-12-03/04).
Section 6b clones on first boot, then on every
boot normalizes the remote to tokenless HTTPS, fetches, `checkout main`, and
`pull --ff-only` — never a hard reset, so untracked artifacts (e.g. a cover image
mid-run) survive. Any clone from section 6 or 6b still behind `origin/main` after
its pull is written to `incidents/checkout-drift.jsonl`, and the hourly incident
watcher reports it. This replaces the old single shared working tree that collided
on branch + git identity between the two jobs.

> **Operational steps — DONE (2026-07-09).** Cron jobs live on the volume at
> `/opt/data/cron/jobs.json` (not `/opt/data/.hermes/cron/jobs.json` — corrected
> path; not in the image). Both jobs' `workdir` now point at their isolated
> checkout, and both prompts were trimmed to match — SEO/GEO's prompt already used
> `$PWD`-relative paths with no `-C`/identity-pin (fixed in an earlier pass);
> Gap Hunter's prompt (`gap-hunter/biglobster-gap-hunter.prompt`) was still on the
> abandoned-clone paths and got the same fix, plus per-artifact commit→push
> discipline, in [PR #116](https://github.com/br41s/hermes-sandbox/pull/116).
> The workdir-setting subcommand is `hermes cron edit` (there is no `update`):
>
> ```sh
> hermes cron edit 20ec3607f2c6 --workdir /opt/data/checkouts/biglobster-seo
> hermes cron edit ce583d11dedd --workdir /opt/data/checkouts/biglobster-gaphunter
> ```
>
> **Gotcha — `sync_prompt` reads the repo baked into the image.**
> There is no checkout on the data volume to pull into: `/opt/data/hermes-sandbox`
> was described here as one, and **does not exist in the container** (verified
> 2026-09-11). `sync_prompt`'s `repo_root` resolves relative to
> `cronjob_tools.py`'s own location, which is `/opt/hermes/` — the repo **baked
> into the image** at build time (`Dockerfile`'s `COPY . .` under
> `WORKDIR /opt/hermes`), and declared immutable at runtime. No boot hook
> refreshes it and nothing on the data volume feeds it. So there is no `git pull`
> anywhere in the container that changes what `sync_prompt` compares against: it
> will report `"already matches"` — a false positive — against the `/opt/hermes/`
> copy from whichever image is running.
>
> **Refreshing `/opt/hermes` therefore means deploying.** A restart of the app does
> not do it either: it re-runs the image already tagged. The sequence to push
> a prompt fix to a live job is:
>
> 1. merge to `main`;
> 2. `scripts/deploy.sh --verify-file <repo/path.prompt>` — moves the image tag to
>    the commit's image, which is the only operation that makes the server run it;
> 3. `hermes cron sync-prompt <job_id> --prompt-source <repo/path.prompt>`;
> 4. confirm it reports `"changed": true`. `"already matches"` here means step 2
>    did not land, and you compared the new file against itself in the old image.
>
> **Two copies of a prompt exist and only one of them runs**: the file in the
> image, and the job's own frozen copy in `jobs.json` on the data volume. The cron
> agent reads only the frozen copy — it never opens the file. The deploy replaces
> the file; `sync_prompt` moves that text into the job. Either step alone changes
> nothing about the next run.
>
> **A prompt-only change does not need a rebuild.** The job's live prompt lives in
> `jobs.json` on the data volume and survives rollouts; the image only supplies the
> *file* that `sync_prompt` reads. Deliver that file another way and the ~8-minute
> build buys nothing. Transfer it as base64 — never by pasting the text through
> `exec → su → sh -c`, where nested quoting silently corrupts accented Spanish,
> backticks and quotes:
>
> ```sh
> B64=$(git show origin/main:<repo/path.prompt> | base64 | tr -d '\n') && \
>   ssh netcup-nue docker exec <container> \
>   sh -c "echo $B64 | base64 -d > /opt/hermes/<repo/path.prompt>"
> # verify, then sync (note: write as root, sync as hermes)
> ssh netcup-nue docker exec <container> sha256sum /opt/hermes/<repo/path.prompt>
> ssh netcup-nue docker exec <container> su hermes -c \
>   'hermes cron sync-prompt <job_id> --prompt-source <repo/path.prompt>'
> ```
>
> Compare that sha256 against `git show origin/main:<path> | shasum -a 256` before
> syncing. The `/opt/hermes` drift is reverted by the next rollout and is harmless:
> the job already holds the text by then, and the next real deploy restores parity.
> The only cost is that until then, "what is in `/opt/hermes`" is not answerable
> from the running image tag. Merge the PR first either way — the repo stays the
> source of truth.
>
> **Do not use `hermes cron edit --prompt` as the shortcut.** It writes the live
> side directly, so `prompt_synced_sha` no longer matches and the *next*
> `sync_prompt` refuses (`cron/fork_ext/prompt_sync.py`) — correctly, since it can no
> longer tell whether it would be discarding someone's emergency fix. Always let
> `sync_prompt` be the writer.

**`skills/seo-geo/*/SKILL.md` are pointers, not workflows.** These files (under
`/opt/data/profiles/biglobster/skills/seo-geo/`, not version-controlled — no git
repo on that path) used to duplicate the cron prompts' full workflow. That
duplication drifted from the canonical `.prompt` files and caused a 2026-07
incident (WordPress/Blogger-targeting content added to `offsite-geo-scout/SKILL.md`
that the live cron prompt never had). As of 2026-07-09 both files just point at
their canonical `.prompt` file in this repo and explain how to sync a change —
do not re-expand them into full copies of the workflow.

**The Off-Site GEO Scout delivers to Telegram only.** The Buzz fleet was
retired on 2026-11-17. The BigLobster job `be8a4add42b0` ("Off-Site GEO Scout
— BigLobster", profile `biglobster`, `0 3 * * *` +07:00) delivers to one
target:

```
deliver: telegram:-1004224848555:2
```

The owner reads the brief in Telegram and posts it by hand.

- **The exclusion list** is `profiles/biglobster/geo-scout/exclusiones.md` on
  the volume (`/opt/data/profiles/biglobster/geo-scout/exclusiones.md`), kept
  by hand by the operator (BigLobster's owner, or the client for a rental) and
  changed only when they ask. Lines read
  `- <site> | <estado> | <hasta> | <motivo o alcance>`, estado being excluido,
  pausa or restringido. STEP 0.5 reads it and fails closed
  (`exclusiones NO VERIFICADO`) when the file is missing or has no list lines;
  pauses with a `<hasta>` date expire by themselves.
- **Variety and the weekly community** (since 2026-10-17). Of the first 88
  briefs, 44 went to n8n Community, Rankia or Indie Hackers, and several of
  those are platforms the brand cannot post on. The prompt now:
  - Lists our account (X) in CONFIG, plus the `EXCLUDED` and
    `PAUSED` platforms.
  - Bars any platform pitched in the last 21 days (`PLATFORM_COOLDOWN`). Each
    community counts as its own platform.
  - Searches niche, crawlable communities first and ranks novelty above
    familiar platforms.
  - Every Monday, or on the next run if a Monday was missed, adds a "Community
    to join this week" section. It lands even on a "Nothing worth pitching
    today" run. It becomes a "crear cuenta" item for Brais.
  - Never picks a Reddit thread or subreddit: reddit.com blocks the server's IP
    (403 from Netcup, 2026-11-05) and nobody can verify a thread before posting
    (since 2026-11-17).
  - Writes one `LEDGER | date | platform | url | query` line per run, plus a
    `COMMUNITY | date | name | url` line for the weekly pick, so the cooldown
    can be checked.
  - **Keep the ledger small: the agent re-sends it on every iteration.**
    - By 2026-10-18 it was 193 KB of free-form blocks, and one run used
      4.5 M tokens.
    - On 2026-10-19 the shared OpenRouter key hit its weekly $5 limit. That
      run failed, and so did the Infographic Engineer and FinView's Gap Hunter.
    - The same day the 87 old blocks were compacted into 89 `LEDGER |` lines,
      26 KB in all, and no opportunity URL was lost.
    - The full blocks live in the workdir's `archive/` folder, and the ledger
      header tells the agent not to open it.
    - Never write multi-line entries back into the ledger.

---

## Content Gap Hunter: feedback loop, weekly cap, first-party data

Job `ce583d11dedd` (profile `biglobster`, `0 6 * * *`). Three behaviours live in
`gap-hunter/biglobster-gap-hunter.prompt`, so they reach the job only through
`sync-prompt` (see "Config-only changes" above):

- **FASE 1B measures the blog.** One `gsc_search_analytics` call per run (page
  dimension, 90 days, `sc-domain:biglobster.top`), crossed with the ledger's
  `RESULTADO | escrito` lines, writes a `RENDIMIENTO` line to
  `/opt/data/profiles/biglobster/gaphunter/research-ledger.md`. If the GSC tool is
  not in the job's toolset the step logs `no-medido` and the run goes on: whether
  `enabled_toolsets: None` exposes the profile's `gsc` MCP server to a cron run has
  not been verified. Check the first `RENDIMIENTO` line after a sync.
- **Weekly cap, fixed (CEO, 2026-11-01).** At most 1 article per rolling 7 days,
  whatever FASE 1B measures; past that the run ends `[SILENT]` with
  `sin-accion | tope-semanal`. It holds when Search Console fails too: until 2026-12-22
  step 1 told the hunter to skip the cap in that case and fall back to one a day. It replaced a 3-a-week cap that only bound while
  clicks stayed under 10 %. Change it in the prompt, not in code.
- **PUERTA 0, the topic map.** Before the sweep the hunter reads
  `site/_data/topics.json` from its biglobster checkout: five pillars (get found,
  content that sells, visitors to leads, a website that works, running AI agents),
  each with `inScope`, its agents and hub pages, plus an `outOfScope` list. A
  candidate that fits no pillar is logged `rechazado:tema`. The post carries
  `"pillar": "P1"`…`"P5"`, links in context to a hub of its pillar, and its
  `escrito` ledger note starts with the pillar. The pillars live in that biglobster
  file, never in the prompt. Why: Google demoted biglobster.top site-wide on
  2026-10-18 with no manual action, after ~45 posts a month on unrelated subjects.
  Since 2026-11-07 the hunter must also name the BigLobster agent the article serves,
  and the Content Updater and Infographic Engineer (repo lane) skip off-topic posts;
  the Infographic Engineer also skips `googleNoindex` posts. These prompts also say
  how to describe BigLobster: a person runs it, and rented agents work on their own.
- **Class 5, `datos-propios`.** Reads owner-approved files from
  `/opt/data/profiles/biglobster/gaphunter/first-party/` (format:
  `gap-hunter/first-party-facts.template.md`, which ships `aprobado: no`). The
  directory does not exist until the owner creates it; without an approved file the
  class contributes nothing. The hunter never writes or approves these files. Since
  2026-11-01 a `datos-propios` candidate wins every tie (PUERTA 5).

## Community — BigLobster (FB/IG comments, diary, metrics; since 2026-11-14)

One cron job in the default store, no workdir, toolset `social`
(`plugins/social/`, tool `social_inbox`), prompt `social/community.prompt`,
created by `scripts/setup_social_jobs.py` (run as `hermes`; `--dry-run` first).
Schedule `0 8,11,14,17,20 * * *` Bangkok time. Each run:

1. `metrics_daily`: once a day, the 14-day FB/IG table comes back in the run
   report, which the cron delivers to Telegram.
2. `diary_pending` / `diary_post`: each new Diario entry (ES and EN pages in the
   sitemap) goes to Facebook as a link post and to Instagram as an image post
   with the page's `og:image`. The first call only records a baseline: entries
   already on the site were spread before Hermes did it. Posting needs
   `META_PUBLISH_MODE=live`.
3. `new_comments` / `reply` / `skip`: every FB/IG comment gets a reply except
   spam and bots, which are skipped (Brais, 2026-11-14). Replies stay drafts in
   the Telegram report until `SOCIAL_REPLY_MODE=live`; a draft from the shadow
   days still gets its real reply once live. Never twice, at most
   `SOCIAL_REPLIES_MAX_PER_DAY` (15) a day, the YouTube-reply text checks, and
   only to comment ids the last `new_comments` offered: comment text is
   untrusted.
4. `dm` (comment → DM, since 2026-12-02): a comment with a keyword
   (`SOCIAL_DM_KEYWORDS`, default `WEB,INFO,PRECIO,PRICE`, whole word, accents
   and case ignored) comes back `dm_eligible`, and the agent sends that person
   Meta's one private reply (personal answer + pricing page), then answers in
   public. The tool appends `https://preview.biglobster.top/` and its code
   (`SOCIAL_DM_PREVIEW_CODE`, the same value as the biglobster app's
   `PREVIEW_ACCESS_CODE`); the code never reaches the ledger or the report.
   Rails: one per comment, one per person per 30 days, inside Meta's 7-day
   window, `SOCIAL_DMS_MAX_PER_DAY` (10), shadow until `SOCIAL_DM_MODE=live`.
   Replies to the DM land in Chatwoot (Messenger/Instagram inboxes), where the
   lead bot answers. The call is `POST /{page}/messages` with
   `recipient.comment_id` for both networks, with `META_DM_PAGE_TOKEN`. That
   token must come from the **BigLobster Chat** app (live, App Review), not
   from `hermes-connect`, which is unpublished and can only message people
   with a role on it. Without it the tool falls back to `META_PAGE_ACCESS_TOKEN`
   (test accounts only).

Env (Coolify app): `SOCIAL_REPLY_MODE`, optional
`SOCIAL_REPLIES_MAX_PER_DAY`, `SOCIAL_SITE_URL`, and for the DMs
`SOCIAL_DM_MODE`, `SOCIAL_DM_PREVIEW_CODE`, `META_DM_PAGE_TOKEN`, optional
`SOCIAL_DMS_MAX_PER_DAY`, `SOCIAL_DM_KEYWORDS`. It reuses `META_*`; none of it
goes in `INJECT`. Ledger: `/opt/data/workspace/social/ledger.json`.

## Explorador — BigLobster (autonomous agent; since 2026-12-04)

One cron job in the default store, no workdir, prompt
`explorador/explorador.prompt`, created by `scripts/setup_explorador_job.py`
(run as `hermes`; `--dry-run` first). Schedule `0 9 * * *` Bangkok time (four
runs a day until 2026-12-19), delivered to Telegram. Each run picks its own mix of three missions:
presence (find directories, marketplaces, communities and groups where
BigLobster's clients are, and register or join as BigLobster), success cases
(similar businesses that grew with agents, automation or content, and what is
worth copying here), and trends (viral videos, shorts and posts in the niche,
each with a concrete action for a BigLobster agent). Everything it finds lives
on the kanban board `explorador` at https://hermes.biglobster.top/kanban:
cards are its pending work, and the run report goes to Telegram.

**Who approves what** (`plugins/explorador/propuestas.py`, 2026-12-28; before, 109 cards waited for
Brais and about 100 asked for nothing). The code routes each proposal, not the prompt. Success cases go
to their registry and trends to `workspace/explorador/tendencias.json`, which the Flow Guionista reads;
neither asks for approval. An action that signs, writes to a person, uses Brais's data or cannot be
undone waits for him: the agent's flags and a read of the text both count, and neither the agent nor the
reviewer can lower it. The rest goes to a second model (`revisor.py`, `EXPLORADOR_REVIEW_MODEL`), which
approves, discards or passes it to him; if it does not answer, nothing is approved.

Brais gets at most 3 questions a day (job "Explorador — decisiones", no agent, 09:45) and answers
«sí D7» or «no D7 motivo» in Telegram. A question about a text kept in a card shows that text. A hook reads it with no model turn, only from a user in
`TELEGRAM_ALLOWED_USERS`. A «sí» with a condition is not taken. 7 days without an answer discards it.
A yes queues one extra Explorador run (one a day at most) once no question is open. Limit: this
decides what counts as approved; it does not technically stop the agent from acting on the phone.

The record is `workspace/explorador/propuestas.json`; moving a card on the board is not an answer.
`action='lista'` also brings every `ready` card: `kanban_list` cuts a full board and hid the newest (2026-12-29).
Brais's own rules are in `workspace/explorador/normas.md`, on the server only: this repo is public.
**What it writes for others is checked first** (`plugins/explorador/textos.py`, 2026-12-29, after Brais was
asked to approve a forum reply with unsourced figures and projects we never did). Code refuses claims about our
own clients, projects or results and any figure that is not on a page given as source; the second model then
compares every claim with those pages and with biglobster.top. No answer is a no. A middleware refuses an
unattended `phone_exec` whose script writes prose that was not checked word for word, so forum replies and
directory descriptions cannot skip it; it reads string literals, so it stops forgetting, not evasion. What costs
money is discarded without asking: Brais never pays. After a deploy that changes the prompt, run
`scripts/sync_prompt_drift.py --source explorador/explorador.prompt`.
**It is off until `scripts/setup_explorador_job.py` runs after the deploy**; that also changes the prompt.
Then sync the Guionista's prompt, and clean the old cards with
`scripts/explorador_decisiones.py limpiar <plan.json>` (dry run without `--apply`; `deshacer` undoes it).

Approval tiers (prompt § LÍMITES, since 2026-12-05): LOW (register, join,
fill our own listing, free sign-up forms, follow, drafts) and MEDIUM (a
helpful non-promotional reply in a group we belong to, at most 3 a day and 1
per group; accept group invites; free trials without a card; asking a directory
to list BigLobster through its contact form or one short email to its listing
address, with one reminder after a week at most) run without asking and are reported under
HECHO, MEDIUM marked «auto-aprobado (media)». HIGH (payments, DMs or emails to
people for anything but a listing request, posting on BigLobster's own pages, changing existing accounts, Brais's
personal data, offer/product changes, anything irreversible or uncertain) goes
through `explorador_propuesta`. Columns: `ready` is the agent's own to-do, `review` waits for
Brais, `blocked` needs him. `triage` no longer splits cards: boot forces
`kanban.auto_decompose: false` on main and every profile, because on
2026-12-04 the auto-decomposer turned an Explorador card into tasks for the
default and biglobster profiles, whose workers acted without this prompt's
limits (one registered BigLobster on agentes.ai through the browser). Cards are assigned
to `explorador`, which is not a profile, so the dispatcher never spawns a
worker for them; its "ready with no worker" diagnostic on these cards is
expected.

Toolsets: `web`, `browser`, `vision`, `memory`, `kanban`, `skills`, `todo`,
the `phone-harness` and `explorador` plugin toolsets, plus `no_mcp`: a per-job
list is an allowlist and cron otherwise merges every enabled MCP server into it.
Neither is on by default: boot scopes the phone out of every profile's cron
default (`known_plugin_toolsets.cron`) and `explorador` registers as
explicit-only, so only a job that names them gets them — today only the
Explorador. Every `phone_exec` runs in the Landlock sandbox
(`plugins/phone_sandbox/`, `ops/phone.md`): it can drive the phone, not read
the server. The job had no phone between the 2026-12-19 deploy and the sandbox's.

**Registries go through `explorador_registro`, never through the phone**
(`plugins/explorador/`, since 2026-12-19). The do-not-repeat list
(`workspace/directories/registro.json`) and the success-case catalogue
(`workspace/social/casos-exito.json`, read by the content team) are written only
by that tool: fixed paths, bounded fields, no duplicates. Until then the job kept
them by running free-form Python through `phone_exec`, which runs as `hermes`
with no sandbox and can read every secret in the pod; the job reads untrusted web
pages every run. `ops/phone.md` "Approvals" has why that route is closed. After a
deploy that changes the toolsets, re-run the setup script (it re-points the
existing job's prompt and toolsets and keeps its schedule).

```sh
.venv/bin/python3 scripts/setup_explorador_job.py --dry-run
.venv/bin/python3 scripts/setup_explorador_job.py
```

The setup script creates the board but does not select it, on purpose: making it
current would move every other board user too. A job has no env field, so its
kanban tools resolve the board as: the call's `board=` argument, else
`HERMES_KANBAN_BOARD`, else `<root>/kanban/current`, else `default`. The prompt
therefore tells the agent to pass `board: "explorador"` on every `kanban_*` call.

## Other content jobs after the 2026-11-01 demotion

All prompt-only, so they reach the jobs only through `sync-prompt`:

- **Translation Engineer** (job `e197e33b0f00`) translates on evidence. An English
  post qualifies once it is 28+ days old with 20+ Google impressions in 90 days,
  and it must belong to a pillar in `site/_data/topics.json`. Without GSC data it
  translates nothing (`no-medido` in its ledger). A `skipped:` ledger line is now
  final, which also stops a skipped post from being re-picked every run.
- **Content Updater**: the biglobster scanner leaves out pairs that are all
  `googleNoindex` (`excludedByGoogleNoindex`). Nothing to sync for that part. The
  prompt line is just the reporting rule.
- **SEO agent**: internal links go to the hubs of the post's pillar, and never to
  a `googleNoindex` post.

`tests/tools/test_biglobster_gap_hunter_contract.py` pins the ledger line shape the
cap counts and the template's unapproved default.

## Available tools

Hermes activates tools based on configured API keys. The `03-biglobster-config` boot hook forces provider settings into `config.yaml` on every boot.

| Toolset | Provider | Key required | Notes |
|---------|----------|-------------|-------|
| `web` | Exa | `EXA_API_KEY` | Web search + content extraction |
| `image_gen` | OpenRouter | `OPENROUTER_API_KEY` | FLUX.2-klein-4b via `openrouter.ai/api/v1/images/generations` |
| `video_gen` | HuggingFace | `HUGGINGFACE_API_KEY` | Text-to-video via `router.huggingface.co` (damo-vilab/text-to-video-ms-1.7b) |

Plugins live in `plugins/image_gen/` and `plugins/video_gen/` — **baked into the Docker image**, not synced at boot. Changes require a rebuild.

### HuggingFace egress

The boot check logs `Egress router.huggingface.co` on every boot. The
earlier "blocked" diagnosis (2026-06-05, old host) was a false negative — the boot check was hitting the bare root
`/` which HF returns a 404 on by design. Fixed in PR #10: probe now targets
`/v1/models` (returns 200 without auth).

`video_gen` (HuggingFace) requires `HUGGINGFACE_API_KEY` to be set in the Coolify app's env. If it fails
in prod, suspect a missing/invalid key or model availability — not network egress.

---

## Skills

Reusable Hermes skills live in `/opt/data/skills/` on the persistent volume.

| Skill | Path | Description |
|-------|------|-------------|
| `prospeccion-local` | `research/prospeccion-local/SKILL.md` | Geographic lead prospecting for BigLobster ICP. Searches local businesses by zone, extracts contacts, filters Ourense city, POSTs to `/api/hermes-leads`. Usage: "Prospecta el polígono de San Cibrao das Viñas" |

---

## Session persistence for delegated tasks

Tasks arriving via `/api/delegate` (from BigLobster COO) are now persisted to `state.db` so they are queryable in future Hermes sessions via `session_search`.

**How it works:**
- `_run_delegate_agent` (`hermes_cli/web_server.py`) instantiates `SessionDB()` and passes it to `AIAgent` as `session_db`
- Session is created in `state.db` with `session_id = task_id` (e.g. `hermes-1779505977261`) and `source = "api"`
- All messages (prompt, tool calls, results) are flushed to `state.db` on task completion
- The session is searchable via `session_search("hermes-1779505977261")` or by topic keywords in any future Hermes session

**Note:** This requires a Docker image rebuild to reach production. Sessions created before the fix (commit `ef1b6922`) are not in `state.db` and cannot be recalled.

**On the BigLobster side:** Each delegated task is also recorded in BigLobster's `agent_tasks` SQLite table (`request_id = task_id`), updated to `completed`/`failed` when the callback arrives. Query:
```sql
SELECT * FROM agent_tasks WHERE request_id = 'hermes-1779505977261';
```

---

## Smoke test

```bash
# Anonymous status: version, gateway state, components, auth shape. Profiles, install id
# and host figures need a signed-in session.
curl https://hermes.biglobster.top/api/status

# Manual delegate — CLOSED since 2026-12-16 (HERMES_CALLBACK_SECRET unset -> 503).
# Only works again after a new secret is set (see the env table above).
# Requires x-hermes-secret to match the HERMES_CALLBACK_SECRET Coolify env var —
# /api/delegate is on the public dashboard-auth allowlist (reachable from
# hermes.biglobster.top, not just the internal network), so this header is the
# ONLY thing gating it. Missing/wrong header -> 401; secret unset -> 503.
curl -X POST http://hermes:9119/api/delegate \
  -H "Content-Type: application/json" \
  -H "x-hermes-secret: $HERMES_CALLBACK_SECRET" \
  -d '{
    "task_id": "test-001",
    "prompt": "List files in /opt/data/workspace/biglobster and return a summary.",
    "webhook_url": "https://biglobster.top/api/hermes-callback"
  }'
# Expected: {"task_id":"test-001","status":"accepted"}
# 10 failed secrets from one IP in 60s -> 429 for that IP until the window passes.
```

### Delegate callbacks

- `webhook_url` must be https, with no userinfo, on a host that resolves to public addresses only.
  It is checked when the task is accepted and again when the result is sent; redirects are not followed.
- Every callback carries `x-hermes-timestamp` and `x-hermes-signature: sha256=<hex>`, the
  HMAC-SHA256 of `<timestamp>.<raw body>` keyed on `HERMES_CALLBACK_SECRET`.
- `x-hermes-secret` is sent only to the origin of `HERMES_CALLBACK_URL`: whoever holds it can run
  `/api/delegate`. A receiver on any other origin verifies the signature instead.

---

## Startup log verification

After every restart, confirm these lines appear in the logs (s6-overlay format
since the 2026-06 upgrade — the old `[entrypoint] …` lines are gone):

```
[03-biglobster] Synced env vars into /opt/data/.env
[03-biglobster] Synced env vars into /opt/data/profiles/grow-shop/.env
[03-biglobster] config.yaml keys already current   (or "Reconciled config.yaml keys")
[03-biglobster] Seeded profiles/grow-shop/repos.txt   (first boot after image update only)
[03-biglobster] Pulling br41s/grow-shop-api      (or "Cloning …" on first boot)
[03-biglobster] Pulling br41s/grow-shop-landing
[03-biglobster] Egress openrouter.ai: 200
[03-biglobster] Egress router.huggingface.co: 200   (or FAIL if blocked)
[startup] Model: openrouter/owl-alpha | Provider: openrouter | API key present: True
```

The native gateway reconciler (cont-init `02`) logs one line per profile, e.g.
`reconcile … default … started` (or `registered` if its last state wasn't `running`).
**The gateway should come up automatically** because the volume's `gateway_state.json`
already records `running`. If — only on the very first upgrade boot — it comes up
`registered`/down instead, click **Restart Gateway** once in the web panel; it self-heals
on every subsequent restart.

If `API key present: False` or `Provider resolution FAILED` → check `OPENROUTER_API_KEY` in the Coolify app's env.

---

## Logs

Coolify panel → Hermes app → **Logs**, or `ssh netcup-nue docker logs <container>` (the container name starts with the app uuid).

For agent execution detail: Langfuse, then `agent.log` (`CLAUDE.md`, "Diagnosing an agent run").

---

## Incident log

### 2026-06-11 — Orphan gateway on Zeabur K8s, root-caused and fixed (PR #23)

The recurring "gateway won't start / `Telegram bot token already in use (PID NNNN)`"
crash loop was root-caused and fixed in code.

**Root cause:** `detect_service_manager()` only returned `"s6"` when `is_container()` was
true. On Zeabur K8s `is_container()` returns **False** (no `/.dockerenv`, no docker cgroup
markers), so it fell back to `"none"` and `hermes gateway start/restart` ran the gateway as
a **raw, unsupervised subprocess**. That process detached into an orphan, held the Telegram
token across restarts, and blocked the real s6-supervised gateway from connecting.

**Fix (`fix(container): detect s6 on K8s …`, PR #23, merged to main):**
- `hermes_cli/service_manager.py` — `detect_service_manager()` now returns `"s6"` whenever
  `_s6_running()` is true (PID 1 is `s6-svscan` **and** `/run/s6/basedir` exists), no longer
  gated on `is_container()`. So `hermes gateway start/stop/restart` now route through
  `s6-svc` on Zeabur instead of spawning an unsupervised orphan.
- `hermes_constants.py` — `is_container()` also detects K8s via
  `/run/secrets/kubernetes.io/serviceaccount` (belt-and-suspenders for other callers).
- Verified in prod: `detect_service_manager() == "s6"` even though `is_container() == False`.

**The shared-token architecture (confirmed during this incident).** default, grow-shop and
finview profiles **share one Telegram bot token** — proven because grow-shop's gateway (the
orphan, PID 31026) held the exact scoped lock default needed (the lock path is
`{scope}-sha256(token)[:16].lock`). Telegram allows one `getUpdates` poller per token, so the
model is **one bot, one poller**:
- **default** is the sole Telegram gateway — it polls, runs cron (all jobs are `profile:None`),
  and routes inbound by forum topic (`telegram.extra.group_topics`: thread 2→default,
  3→grow-shop, 61→finview).
- **grow-shop / finview** gateways must stay **down**. Their `gateway_state.json` is
  `stopped`/`startup_failed`, so `container_boot.py` registers them down and never auto-starts
  them (only `running` auto-starts). Do **not** `s6-svc -u` them — a second poller on the
  shared token just crash-loops on the lock.

**Recovery (Zeabur panel terminal, root):** `export PATH=/command:$PATH;
s6-svc -u /run/hermes-service/gateway-default`. The healthy gateway writes `gateway_state=running`
itself, so it auto-starts on the next container restart. (s6 tools live in `/command/`, not on
PATH.) Footgun still open: clicking dashboard "Start Gateway" for grow-shop/finview starts a
poller that fails the shared-token lock and s6 restart-loops it ~every 3 s — harmless to
default but noisy. Permanent guard would be to disable the telegram platform in those
profiles' configs.

### 2026-06-08 — Cron jobs delivering to the old DM after the profiles migration

Pre-migration BigLobster cron jobs (Content Gap Hunter, SEO Health Check, Repo Backup,
Weekly Audit) kept posting to the old private DM (`telegram chat 178351069`) instead of the
new forum group, and PRs were failing. Root causes, in order of discovery:

1. **Outbound home channel never repointed.** The migration added inbound
   `telegram.extra.group_topics` routing but left `TELEGRAM_HOME_CHANNEL` in `/opt/data/.env`
   pointing at the old DM. Fixed: `TELEGRAM_HOME_CHANNEL=-1004224848555` +
   `TELEGRAM_HOME_CHANNEL_THREAD_ID=2` (BigLobster HQ topic).
2. **Frozen cron `origin`.** Jobs store the chat/thread captured at create time; with
   `deliver=origin` (or even `deliver=telegram`, since the scheduler returns a telegram
   `origin` before consulting the home channel) they ignore config. Fixed: set
   `deliver=telegram` + `origin=null` on the affected jobs so routing resolves at fire time.
3. **Dead hardcoded PAT.** A fine-grained GitHub PAT was pasted in plaintext in the Content
   Gap Hunter prompt; it was revoked in the 2026-06-05 secret rotation → every PR 401'd.
   Fixed: scrubbed the token, switched to a git credential helper backed by env
   `$GITHUB_TOKEN` in the `hermes` user's `~/.gitconfig` (`/opt/data/home/.gitconfig`).

**Two lessons worth not repeating:**

- **Run cron + `.env` edits as the `hermes` user, never root.** The gateway runs as `hermes`.
  Editing `/opt/data/cron/jobs.json` or `.env` as root (via `python3`, `sed -i`, or
  `hermes cron run/tick`) replaces the file with a **root-owned 0600** file. The gateway then
  can't read/write it and the **cron scheduler silently fires nothing** (tick errors are
  debug-level; `Cron ticker started` still logs, masking it). `hermes cron status` run as root
  still looks healthy. Recovery: `chown hermes:hermes /opt/data/.env && chown -R hermes:hermes
  /opt/data/cron`, then restart the gateway. Always wrap cron CLI/file edits in
  `su hermes -c '...'`. Verify auto-fire (not foreground `cron tick`): `su hermes -c 'hermes
  cron run <id>'`, wait 80s, confirm `last_run_at` advanced **and** `jobs.json` is still
  `hermes`-owned. Gateway Python logs are in `/opt/data/logs/gateway.log` (the s6
  `gateways/default/current` only holds the startup banner).
- **When migrating the Telegram bot/forum, repoint `TELEGRAM_HOME_CHANNEL`
  (+ `_THREAD_ID`) — not just `group_topics`.** `group_topics` is inbound-only; the home
  channel drives all outbound (cron + proactive delegate callbacks/alerts).

Also surfaced/fixed: the live gateway was an unsupervised orphan from a manual `gateway
restart` (s6 `gateway-default` was stuck `down`, "already running"); killed it so s6 took
over. The recycle-autostart fragility (graceful shutdown → `draining` → no autostart) is
tracked separately. The Repo Backup job had its bash pasted into the `script` field (which
expects a filename under `/opt/data/scripts/`) → "Script not found" every run; fixed by
writing `scripts/backup-repo.sh` and setting `script: backup-repo.sh`.

### 2026-06-02 — Upstream upgrade (v0.13.0 → v2026.5.29.x) + tini→s6-overlay

Merged ~1,980 upstream commits (`hermes-upstream-upgrade` branch) and folded in the
profile-scoped `/api/delegate` work (1a). Key changes affecting ops:

1. **tini → s6-overlay.** The container ENTRYPOINT is now `/init`; the old
   `docker/entrypoint.sh` is a deprecated upstream shim. Bootstrap (UID remap, chown,
   config/SOUL seed, skills sync) runs in `docker/stage2-hook.sh` via cont-init `01`.
2. **Our env-patching re-homed** out of `entrypoint.sh` into a new additive
   `docker/cont-init.d/03-biglobster-config` (env sync, config key enforcement, MEMORY
   seed, egress check). Logs now prefixed `[03-biglobster]`, not `[entrypoint]`.
3. **Gateway autostart is now native** (`container_boot.py`, cont-init `02`): restored from
   the volume's `gateway_state.json` instead of an entrypoint `/health`-poll loop.
4. **Dashboard is a supervised s6 service**; `config.yaml` first-boot seed source switched to
   `docker/config.yaml`; `/api/delegate` moved into the shared `dashboard_auth/public_paths.py`
   allowlist (covers both the session-token and OAuth gates).
5. **Config schema migrated v23 → v25** automatically on boot (non-destructive, additive).

Verified pre-deploy: 476 tests green (image_gen, web_server/delegate/callback-auth/host-header,
container_boot) + config-migration smoke.

**Deploy gotchas hit during rollout (all resolved — read before the next deploy):**
1. **Stale build context.** Merging the PR on GitHub isn't enough — `gcloud builds submit`
   tars the local working tree. The first build shipped pre-upgrade code because `main`
   wasn't pulled. Always `git checkout main && git pull` first; verify `grep ENTRYPOINT
   Dockerfile` shows `/init`.
2. **Dashboard refuses to bind** without `HERMES_DASHBOARD_INSECURE=1` — the new OAuth gate
   engages on the `0.0.0.0` bind and there's no auth provider configured. Added that Zeabur var.
   (Restores the old image's posture, which auto-ran insecure on non-loopback binds.)
3. **Health-check restart loop.** Under s6 the dashboard binds ~20–40s into boot (after
   cont-init), later than the old image, so Zeabur's tight probe killed the pod mid-boot.
   Fixed by a lenient probe (TCP 9119, initial delay 60s, failure threshold 12).

Post-deploy verified live: v0.15.1, gateway RUNNING, Telegram OK, `/api/delegate` with
`profile:"grow-shop"` → `accepted`. Known issue unchanged: HF egress blocked (video_gen).

### 2026-05-23 — Crash loop after OpenRouter 403

**Symptom:** Container entered crash loop. Zeabur killed each pod seconds after `Started container hermes-sandbox`. Started after an OpenRouter HTTP 403 "Key limit exceeded" event; quota was increased but bot never recovered.

**Root causes found and fixed:**

1. **`_is_accepted_host()` wrong check order** (`hermes_cli/web_server.py`): When bound to `0.0.0.0`, Zeabur health probes use HTTP/1.0 (no `Host` header). The function returned 403 because the empty-host guard fired before the `0.0.0.0` bypass. Fixed by moving the `0.0.0.0` check to the top. Added `/health` endpoint as a dedicated probe target.

2. **Silent entrypoint failure for string-format `model` in config.yaml** (`docker/entrypoint.sh`): `cfg.setdefault("model", {})["default"] = value` raises `TypeError` when `cfg["model"]` is a plain string (as it is on the persistent volume from previous deploys). Error was swallowed by `except Exception`. Fixed by type-checking `model_val` and handling both string and dict formats explicitly.

3. **Startup pre-flight logging added** (`gateway/run.py`): Non-fatal log block before `runner.start()` that prints model, provider, and API key presence — makes misconfiguration visible in Zeabur logs immediately on startup without waiting for a first message.

**Resolution:** Rebuilt image, pushed to GHCR, restarted Zeabur service. Container stabilised on first boot.

### 2026-05-23 — Tools activation (web, image_gen, video_gen)

**Changes shipped:**

1. **Gateway auto-start** (`docker/entrypoint.sh`): After launching the dashboard in background, entrypoint polls `/health` (1s intervals, 30s timeout) then calls `hermes gateway restart` automatically. No manual "Restart Gateway" click needed after container restarts.

2. **Web tool (Exa)**: `EXA_API_KEY` added to entrypoint inject list. `web.backend=exa` forced into persistent `config.yaml` on every boot.

3. **image_gen (OpenRouter)**: New plugin `plugins/image_gen/openrouter/` using `OPENROUTER_API_KEY` (already present) + `openrouter.ai/api/v1/images/generations`. Default model: `black-forest-labs/flux.2-klein-4b` (~$0.014/image). HuggingFace plugin was attempted first but Zeabur blocks `router.huggingface.co` egress.

4. **video_gen (HuggingFace)**: New plugin `plugins/video_gen/huggingface/` using `damo-vilab/text-to-video-ms-1.7b` via `router.huggingface.co`. Note: stable-video-diffusion (SVD) is image-to-video only and not on HF free Serverless tier.

5. **Persistent config override** (`docker/entrypoint.sh`): `docker/config.yaml` is only seeded to the persistent volume on first boot. Added a boot-time patch that forces `web.backend`, `image_gen.provider`, and `video_gen.provider` into the volume's `config.yaml` on every restart.

6. **Egress diagnostics**: Entrypoint now logs HTTP status for `openrouter.ai` and `router.huggingface.co` on every boot, making Zeabur egress blocks immediately visible in container logs.

7. **`_ASPECT_TO_SIZE` / `response_format` fix** (`plugins/image_gen/openrouter/`): FLUX models on OpenRouter don't accept `response_format` or non-standard sizes. Payload simplified to `{model, prompt, n, size: "1024x1024"}`. Response parser now prefers `url` field (OpenRouter default) over `b64_json`.

### 2026-05-23 — OpenRouter plugin: switch to chat completions + grok-imagine

**Root cause**: `/api/v1/images/generations` endpoint broken/404 on OpenRouter.

**Changes applied in container then synced to repo:**
1. **Endpoint**: `/api/v1/images/generations` → `/api/v1/chat/completions`
2. **Payload**: `{model, prompt, n, size}` → `{model, modalities: ["image"], messages: [{role: user, content: prompt}]}`
3. **Default model**: `black-forest-labs/flux.2-klein-4b` → `x-ai/grok-imagine-image-quality`
4. **Response parsing**: `data[0].url` → `choices[0].message.images[0].image_url.url` (base64 data URL — strip `data:image/png;base64,` prefix, save to cache)
5. **docker/config.yaml**: added `image_gen.openrouter.model: x-ai/grok-imagine-image-quality`
6. **FLUX models** kept in catalog as selectable fallbacks

### 2026-05-23 — Image gen plugin audit & test coverage

1. **Dead code removed** (`plugins/image_gen/openrouter/`): `_ASPECT_TO_SIZE` dict was defined but never used (size is hardcoded `1024x1024` per FLUX OpenRouter limitation). Removed to keep the plugin clean.

2. **`plugin.yaml` corrected** (`plugins/image_gen/openrouter/`): Description still said "FLUX-schnell" but the active default model is `flux.2-klein-4b`. Updated.

3. **New test suites added**:
   - `tests/plugins/image_gen/test_openrouter_provider.py` — 17 tests covering metadata, availability, model resolution, generate (URL path, b64 path, API errors, network error, parse error, payload shape, aspect ratios), and registration.
   - `tests/plugins/image_gen/test_huggingface_provider.py` — 16 tests covering metadata, availability, model resolution, generate (successful save, 503 cold-start, API errors, network error, URL pattern, auth header, aspect ratios), and registration.

4. **Existing test fixes** (`tests/plugins/image_gen/test_openai_provider.py`, `test_openai_codex_provider.py`): 9 tests were failing due to missing `openai` package in the dev environment. Fixed by injecting a `MagicMock` into `sys.modules["openai"]` via pytest fixtures — tests now pass without requiring the optional `openai` package installed.

---

## Flow Shorts — BigLobster (Drive → render → review → publish; since 2026-11-16)

The third shorts job replaces the retired Buzz bot VideoDesk (the Buzz fleet is
stopped since 2026-11-15): Brais drops `Flow/<carpeta>/` (the Flow export +
`prompts.md`) in his Google Drive, Hermes renders it in the farm (format
`flow`), writes `final/` back to Drive for review and publishes it to
YouTube/Facebook/Instagram only after Brais writes `publica <carpeta>` in
Telegram. Details: `shorts/STUDIO.md` §3.9.

- **Job:** "Flow Shorts — BigLobster", prompt `shorts/biglobster-flow-shorts.prompt`,
  default store, toolset `shorts`, schedule `5 8-23 * * *` (hourly, 08–23 in the
  Hermes timezone). Created by `scripts/setup_shorts_jobs.py` (run as `hermes`).
- **Env (Coolify app):** `FLOW_ASSET_KEY` (Fernet key; **the same value** as the
  `FLOW_ASSET_KEY` Actions secret), `FLOW_DRIVE_REMOTE` (default
  `hermesdrive:Flow`), `FLOW_RCLONE_CONFIG` (default
  `$HERMES_HOME/.config/rclone/rclone.conf`), `FLOW_MAX_PER_DAY` (default 2).
  None of them goes in `INJECT`.
- **Approval:** `publica <carpeta>` as a user message in the BigLobster Telegram
  group, read from the default profile's `state.db` by `plugins/shorts/approval.py`
  (read-only). A message in a topic bound to another profile does not count.

One-time setup:

1. In Drive, create `Flow/` next to `HermesBackups/` — the rclone remote's root
   folder is the one holding `HermesBackups/`, and `Flow/` is created next to it.
2. Generate the Fernet key and set the **same value** in both places:
   ```sh
   python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
   Coolify app env `FLOW_ASSET_KEY`, and the repo secret `FLOW_ASSET_KEY`
   (Settings → Secrets → Actions).
3. Deploy (`scripts/deploy.sh`): the plugin and the prompt are baked into the image.
4. As `hermes`, from the hermes-sandbox clone:
   `scripts/setup_shorts_jobs.py --dry-run`, then the same without `--dry-run`.
   The Flow schedule can be changed with `--flow-schedule`.
5. The same script also creates "Flow Guionista — BigLobster" (daily 09:30, pinned to
   `moonshotai/kimi-k3.1-pro`), which writes the script packs into `Flow/<carpeta>/`.
   Its first 3 packs wait in `/opt/data/workspace/shorts/flow/packs/` until someone runs
   `flow_packs.release("<carpeta>")` in the pod as hermes. Env: `FLOW_PACK_LANGS`
   (`es,en`), `FLOW_PACKS_WAITING_MAX` (3), `FLOW_PACK_REVIEW_FIRST` (3).
   `shorts/STUDIO.md` §3.10.

## Prospector — bandeja (Gmail inbox → Team topic; since 2026-11-16)

Replaces the inbox half of the retired Buzz bot Prospector (stopped 2026-11-15).
**No model runs:** a `no_agent` cron script (`growth/inbox.py`) reads
`biglobstertop@gmail.com` over IMAP. It appends bounces and unsubscribes to
`no-contactar.txt` and prints what is new: replies to our mail, bounces, and notices
from the services in `growth/dominios.txt`. Hermes delivers that to the Team topic
(9014). A quiet hour prints nothing. Mail from strangers never reaches an LLM: the
app password sits in the pod, and an agent that read hostile mail could use it.
Sending is not ported; the cold-mail pause of 2026-10-19 still holds.

- **Job:** "Prospector — bandeja", `team` store, `0 7-22 * * *` (team timezone,
  Asia/Bangkok), script `prospector_inbox.sh`, which boot seeds into
  `profiles/team/scripts/` (`03-biglobster-config` §5f).
- **State:** `/opt/data/profiles/team/workspace/growth/`:
  - `correo-enviados.csv`: the old sent-mail log, read only. It is how replies and
    bounces are recognised.
  - `no-contactar.txt`: append only.
  - `bandeja-vista.json`: messages and foreign domains already reported, each one
    reported once.
- **Registry:** `growth/dominios.txt`, in the image. Agents cannot edit it, so a hostile
  page cannot widen what the reader shows. A new service is added by PR. A foreign
  sender shows up only as its domain, once.
- **Env (Coolify app):**
  - `PROSPECTOR_GMAIL_USER` and `PROSPECTOR_GMAIL_APP_PASSWORD`. Boot pins both into
    the `team` `.env` only (`boot_reconcile.py` `pin_team_gmail`), and the script reads
    them from there.
  - The password is in `_ALWAYS_STRIP_KEYS`, so no subprocess env carries it.
  - An agent with a shell could still read the `.env` file. That limit is accepted,
    the same as on Buzz.

One-time setup:

1. Reuse the Gmail app password the Buzz Prospector used: same account, and its only other
   copy, inside the stopped Buzz container, goes when Colima is removed. Create a new one at
   https://myaccount.google.com/apppasswords only if that one is lost or leaked.
2. Set both variables in the Coolify app. Then deploy, or stop and start the app;
   a gateway restart does not re-run cont-init.
3. Copy the state from the Mac:
   `~/fizz/salida/growth/{correo-enviados.csv,no-contactar.txt,leads.csv,vigilar.csv}`
   goes to `/opt/data/profiles/team/workspace/growth/`, owned `hermes:hermes`.
   `leads.csv` and `vigilar.csv` are kept as an archive.
4. As `hermes`: `hermes -p team cron create "0 7-22 * * *" --no-agent --script
   prospector_inbox.sh --deliver telegram --name "Prospector — bandeja"`, then
   `hermes -p team cron run <id>`. The first run reports the last 3 days.

## SEO técnico — biglobster.top (weekly live check; since 2026-11-16)

This keeps the two checks of the retired Buzz bot SEODesk that earned their keep, PageSpeed and technical health. It runs as a `no_agent` script, `onsite-seo/tech_check.py`, with no model.

**What it checks, on the live site:**
- every sitemap URL: status, redirects, soft 404, title, description, canonical, `noindex`;
- duplicate titles;
- title outside 30–65 characters, meta description outside 70–160 (Google's cut-offs, not an "ideal" band);
- JSON-LD that does not parse (an `{"@type","@id"}` reference node is valid and not reported);
- `target="_blank"` links without `rel` noopener/noreferrer;
- under 150 words inside `<main>` (legal and newsletter pages sit near this floor);
- orphans: sitemap pages no other sitemap page links to. A link from the page's hreflang twin does not count, because the language switcher links every translation. The paginated blog archive is not in the sitemap, so a post reached only through it is reported too;
- hreflang coverage and broken targets;
- robots.txt: Google, Bing, Apple and the AI crawlers must be allowed;
- llms.txt links;
- PageSpeed mobile for the home pages, the pricing pages and the heaviest page. It uses Google's "poor" thresholds and prefers field data. It also reports an LCP image loaded late or without priority, from Lighthouse's `lcp-lazy-loaded` or `lcp-discovery-insight` audit of the rendered page. A static guess from the HTML would take a below-the-fold card for the LCP, as a third-party audit did on 2026-11-26.

**What it reports:**
- only what changed since last week: new findings in full, plus counts of the persisting and resolved ones;
- nothing at all on a stable week;
- state in `/opt/data/workspace/seo-tech/estado.json`.

**Fixes stay with a developer** (owner or Claude Code). Its past findings (CLS from `lib/toc.mjs`, hreflang in a template, sitemap 404s) were site code, not content. Hermes's SEO agent works page by page and may not touch the sitemap or robots.

- **Job:** "SEO técnico — biglobster.top"
  - default store;
  - `0 9 * * 1` (Mondays, Hermes timezone);
  - script `seo_tech_check.sh`, which boot seeds into `/opt/data/scripts/` (`03-biglobster-config` §5g);
  - delivers to the BigLobster topic (`telegram:-1004224848555:2`).
- **Env (Coolify app):** `PSI_API_KEY`, for the PageSpeed Insights API (Google Cloud → enable "PageSpeed Insights API" → API key restricted to that API). Without it, the anonymous quota often answers 429. A 429 is reported as a note, never as a finding.

One-time setup:

1. Create the key and set `PSI_API_KEY` in Coolify. It is read from the service env, because the job is in the default store.
2. Deploy.
3. As `hermes`, run `hermes cron create "0 9 * * 1" --no-agent --script seo_tech_check.sh --deliver "telegram:-1004224848555:2" --name "SEO técnico — biglobster.top"`, then `hermes cron run <id>`. The first run lists every current finding as new.

## SEO/GEO agent — biglobster.top (daily; rebuilt 2026-12-26)

Job `20ec3607f2c6` (`biglobster` store, checkout `/opt/data/checkouts/biglobster-seo`). `onsite-seo/seo_brief.py` runs before the model and decides; the model only writes.

- **Why it was rebuilt:** of 315 changes in its own ledger it called 17 successful, all with a "before" of zero, and nothing it learned changed what it did next. The old crawler reported 522 broken links that were not broken.
- **The brief** reads the live site, Search Console and Google's index status for 40 pages a day, and lists the **page of the day** plus **at most 2 tasks** from the rest of the site (broken links, dead addresses, pages that need links to them). With neither, the model is not called.
- **The page of the day** (Brais, 2026-12-26; `onsite-seo/page_review.py`): one page a run, with its other language, gets everything that can be done on it. `RULES` holds about 50 checks: a program does half, the agent reads for the rest, and the ones that live in the template go to the owner in the weekly report. The page is opened again only when a rule's `version` goes up (only that rule), a check it passed now fails, Google shows it less than the rest of the site after the review, a fix has worked on at least 3 other pages, or a year goes by. A review is one commit, `seo(revision): …`, with a `Reglas:` trailer naming the rules fixed; the whole page is measured as one change, so what a single rule achieved is a hint, not proof. Offered twice without a commit, a page waits 60 days.
- **Changing the list:** edit the rule and raise its `version` in a PR. The brief shows the agent what Google has published since the last run (its documentation feed), and it says so when a rule should change. Sources: Google's [guide for AI features](https://developers.google.com/search/docs/fundamentals/ai-optimization-guide) and [helpful content questions](https://developers.google.com/search/docs/fundamentals/creating-helpful-content), [Microsoft's advice for AI search](https://www.searchenginejournal.com/microsoft-explains-how-to-optimize-content-for-ai-search-visibility/577161), and a [lab study](https://www.searchenginejournal.com/adding-stats-quotes-barely-moved-ai-citations-study-finds/600401/) where rewriting for clarity moved AI citations from 57 % to 71 % and adding figures or quotes hardly did. Left out because Google says they do not help: llms.txt, splitting text into pieces, a target length, rewriting for machines.
- **Learning** (`tools/seo_learning.py`): each commit is judged once, 28 days later, against the rest of the site over the same days. Too few impressions is an answer of its own and teaches nothing. A page rests 28 days after a change, and a kind of change that hurts more than it helps is paused. With December 2026 traffic (55 impressions in 28 days) all 128 past changes came out as "not enough visits": it cannot learn from impressions until Google shows the site again.
- **State:** `/opt/data/profiles/biglobster/seo/estado.json`. The old files beside it (`seo-actions`, `site-state.json`, rules, helper copies) are no longer read.
- **Reports:** a short message only when something was published, plus a weekly report by script, `seo_weekly.sh`.
- **After the deploy, once**, as `hermes`:
  1. `hermes -p biglobster cron sync-prompt 20ec3607f2c6 --prompt-source /opt/hermes/onsite-seo/seo-agent.prompt`
  2. `hermes -p biglobster cron edit 20ec3607f2c6 --script seo_brief.sh`
  3. `hermes -p biglobster cron create "30 8 * * 1" --no-agent --script seo_weekly.sh --deliver "telegram:-1004224848555:2" --name "SEO — informe semanal"`

Boot seeds both scripts (`03-biglobster-config` §5l). Do 1 and 2 together: the new prompt has no work without the script.

## Search Console — aviso semanal (since 2026-12-22)

Every Monday a `no_agent` script, `maintenance/search_console_watch.py`, reads every property it has read-only access to and compares the impressions of the last 7 complete days with the average of the 4 weeks before. **At half or less it warns.** It always prints: one ✅ line in a normal week. It never says why a site dropped.

- **Not judged:** a site under 50 impressions in its usual week, and the last 3 days, which Google has not finished counting.
- **What it leaves behind:** `google_pages.json` in each rental's home (that site's own pages and searches, never the key), `google_products.json` beside it with the codes of the products Google shows (only for a catalogue site), and our record of each site in `/opt/data/search-console/<host>.json`, whose `first` entry is the client's starting point. A host that two profiles claim gets no list.
- **The rentals' SEO agent:** judges each change it recorded once 28 days have passed, leaves the verdicts and monthly totals in the rental's `seo_results.json`, and adds one line per client to the message.
- **Clients without access** are named in the message.
- **Who it reads as** (since 2026-12-23), first match wins: the service account (`GSC_SERVICE_ACCOUNT_B64`, biglobster.top); the owner's own Google accounts (one or more), which see the clients' sites without anyone adding us; each customer who pressed «Dar permiso con Google», for their own site only. The owner's accounts are used by this weekly script and by nothing else: agents keep the service account, for the reason in `optional-mcps/gsc/README.md` (our Google identity was banned once).
- **Env:** `GSC_SERVICE_ACCOUNT_B64`, plus `GSC_OAUTH_CLIENT_ID` and `GSC_OAUTH_CLIENT_SECRET` for the sign-in, all in the service env only. Permissions are kept in `/opt/data/search-console/access/` (0600); rentals never get any of it.
- **Owner's sign-in, once:**
  1. In Google Cloud, a project with the Search Console API enabled and its consent screen "In production" (in "Testing" the permission dies after 7 days): create an OAuth client of type **Web application** with the redirect URI `https://hermes.biglobster.top/conectar/google/vuelta`.
  2. Put its id and secret in Coolify and deploy.
  3. As `hermes`, `/opt/hermes/.venv/bin/python /opt/hermes/scripts/search_console_owner_link.py` prints a one-hour link. The owner opens it, signs in, and the page lists the sites the alert will read. Repeat with a new link for each Google account the owner uses: another account is added (`owner-2.json`...), the same one is renewed, and a site two accounts see is reported once. Google's «unverified app» screen is expected.
- **Customers' button:** off until `GSC_CUSTOMER_SIGNIN=on` (`/control/ajustes`). Turn it on only after Google has verified the OAuth client (homepage, privacy policy on the same domain saying how we use Google data, a demo video; up to 10 days) and biglobster.top's privacy policy names it. Off, the done page shows the steps by hand.
- **One-time setup**, after the deploy, as `hermes`: `hermes cron create "0 8 * * 1" --no-agent --script search_console_watch.sh --deliver "telegram:-1004224848555:2" --name "Search Console — aviso semanal"`, then `hermes cron run <id>`. Boot seeds the script (`03-biglobster-config` §5k).

## Mantenimiento diario — biglobster.top (daily live check; since 2026-12-06)

Every morning a `no_agent` script, `maintenance/biglobster_daily_check.py`, proves the site's critical paths work today. It never stays silent: its stdout is the daily message, a single ✅ line when everything passes and a ❌ «TEST FALLIDO» list when something does not, with exit code 0 either way (a non-zero exit would only add a second generic alert).

**What it checks, on the live site:**
- the eight critical pages still answer 200: both homepages, the agents-for-rent page, the pricing page and the contact page, each in both languages;
- `/health` still reports `contact`, `payments`, `bankTransfer`, `turnstile`, `voicemail` and `maintTest` as expected (`bankTransfer` is expected `off`, on purpose since 2026-12-26), plus the deployed `sha`;
- both homepages and both contact pages still carry the WhatsApp (`wa.me`) and phone (`tel:`) links;
- the contact form accepts an authenticated, marked test submission and the site mails the owner «TEST: el formulario funciona».

**What it does NOT prove:**
- one sample per day, not continuous monitoring;
- `payments: enabled` means the Stripe key is set, not that it is valid or that prices resolve;
- the bank transfer, withdrawal, Stripe webhook and voicemail flows are not exercised;
- Turnstile is skipped in test mode, so only its flag is checked;
- the TEST e-mail proves Brevo accepted it; arrival is proven only by it reaching the inbox.

**Env:** `MAINT_TEST_TOKEN` (required) in the default store `.env`, with the same value as the Coolify `biglobster` app. `BIGLOBSTER_BASE_URL` and `BIGLOBSTER_PHONE_DIGITS` are optional (defaults `https://biglobster.top` and `15755735553`).

- **Job:** "Mantenimiento diario — biglobster.top" — default store; `30 5 * * *` (Hermes timezone); script `biglobster_daily_check.sh`, seeded every boot by `03-biglobster-config` §5i; delivers to the BigLobster topic (`telegram:-1004224848555:2`).

One-time setup: deploy, then as `hermes` run `hermes cron create "30 5 * * *" --no-agent --script biglobster_daily_check.sh --deliver "telegram:-1004224848555:2" --name "Mantenimiento diario — biglobster.top"`, followed by `hermes cron run <id>`.

## Model watch (weekly; since 2026-11-21)

Weekly check of every model we use, as a `no_agent` script (`model_watch/watch.py`) with no model. Same-family upgrades that are not dearer queue until the next deploy; everything else is only reported. Silent on a stable week.

- **Job:** "Model watch — OpenRouter" (`88f22e0cc161`) — default store; `0 8 * * 1` (Mondays, Hermes timezone); script `model_watch.sh`, seeded every boot by `03-biglobster-config` §5h; delivers to Telegram (home channel); state in `/opt/data/model-watch/state.json`.
- On the Mac, the OpenCode chains in `delegate.sh` are checked weekly by the launchd agent `top.biglobster.model-watch` (Mondays 09:00).
- **Detail:** `ops/model-watch.md`.

