---
name: verify
description: "Check a change to Hermes by running the real CLI, gateway, cron and rented-agent tools in a throwaway home with a scripted model, and trying to break it. Use before committing, or calling done, any change to what Hermes, its agents' tools, the boot scripts or the panel do. Not for docs or tests alone."
user-invocable: true
---

This runs customers' agents and their sites: green tests are not enough. Run from the repo root.
Never deploy, `ssh` or use real keys.

1. **Tests.** Always `scripts/run_tests.sh -j 2 <paths>`, never bare `pytest` or the whole suite
   (~9,800 files); why: `ops/local-tests.md`. The first run downloads ~2 GB. Pick files as CI does (~1.5 min):
   `CHANGED_FILES="$(git diff --name-only origin/main | jq -Rnc '[inputs]')" python3 scripts/ci/select_tests.py --out <scratch>/sel.txt`
   (`git add` new files first), then `scripts/run_tests.sh -j 2 --files-from <scratch>/sel.txt`.
   On `"mode": "full"`, run the areas you touched, in the background, and leave the rest to CI:
   - profiles, secrets, tenants: `tests/e2e/core/tenancy` (~2 min), `tests/hermes_cli/test_{boot_reconcile,tenant_sandbox}_fork.py`
   - cron, webhooks, gateway: `tests/cron/test_*_fork.py tests/gateway/test_*_fork.py`
   - rentals: `tests/tools/test_bl_site_*.py tests/scripts/test_provision_bl_*.py tests/test_bl_*.py`
   - system prompt, tool schemas, history: `tests/ci/test_prompt_surface.py tests/e2e/core/history`
   - then lint: `scripts/run-in-hermes-env python scripts/check` (~2 min; compare failures with `main`)
2. **Run the real thing.** Start the sandbox as a background task and use the path it prints as `$H`:
   `scripts/run-in-hermes-env python .claude/skills/verify/sandbox.py`
   Temp home, no credentials passed on, profiles `default`, `other` and `rental` (a tenant). The
   model is a local script: `[[tool NAME {json}]]` in a prompt makes it call that tool.
   - Tool: `$H -p rental chat -Q -t bl_site_publish -q '[[tool bl_site_publish {"action": "list_posts"}]]'`.
     For a site to talk to, run bl-site-package's own `verify` server and pass `--site http://127.0.0.1:4173`.
   - Cron: `$H -p rental cron create 1h '<prompt>' --name t --deliver local`, `$H -p rental cron run <id>`;
     the result is in `<home>/cron/output/`. For the ticker and multiplex, `$H gateway run` in the background.
   - Boot: `<dir>/python -m hermes_cli.fork_ext.boot_reconcile`, twice: the second must change nothing.
   - Panel: `$H dashboard --skip-build --no-open --port 9231` (the API and `/conectar`, `/bajas`; the
     web UI is a stub). Loopback has no login: for the login, set `dashboard password` and use `--host 0.0.0.0`.
   - `<dir>/requests.jsonl` holds every model request: whose key, which tools, which history.
3. **Try to break it.** Do what the change is for, end to end, then the cases that fit (from the failures in `CLAUDE.md`):
   - the same job from `default`, `other` and `rental`: right key, home and timezone? `os.getenv` gives the default profile's
   - `rental` reading another profile or the root `.env`, by terminal and by file tool: denied
   - a run through the gateway's ticker or a webhook, not only by hand: delivery broke only there
   - a hung or trickling model call, and a second job of the same profile waiting behind it
   - a no-agent script that needs `GITHUB_TOKEN`: it never sees it
   - a rule that only lives in a prompt: call the tool directly and see whether code enforces it. A site
     write with a stale `base_hash`, under 1,200 words or with another alphabet's letters is refused
   - an empty answer: a 401 or a missing field also reads as "nothing found"; check the status
4. **Stop the sandbox** (its own task only: it takes its gateways with it; `dashboard --stop` would stop
   every one on the machine). Report what you ran and what it showed, with the error text of anything
   that failed. Say what you did not check: what a real model does with a changed prompt, Telegram,
   mail, OpenRouter, Coolify, and the image (`scripts/gate.sh` needs Docker, so it is untested here).
   Tell a bug the change caused from one already on `main` (check it there); report the second, do not
   slip a fix in. Run as root, `test_real_landlock_confines_the_child` fails on a clean `main`; it passes
   under `setpriv --bounding-set=-perfmon,-sys_admin --inh-caps=-perfmon,-sys_admin`.

## Keep this skill getting better

When a bug gets past these steps, or a step here is wrong, fix this folder in the same change: in
`sandbox.py` if a script can catch it, else one line in step 3. Only for something that really
happened, and replace or delete lines that stopped earning their place.
