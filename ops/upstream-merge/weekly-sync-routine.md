# Weekly upstream sync — instructions for the scheduled Claude session

A Routine (claude.ai → Routines) fires every Monday afternoon Bangkok time with
`br41s/hermes-sandbox` attached. Its whole prompt is: *"Run the weekly upstream
sync described in `ops/upstream-merge/weekly-sync-routine.md`."* This file is that
description. Edit it here, reviewed, rather than in the Routine.

The owner wants the fork kept current with upstream releases through **one reviewed
PR per week**. You prepare that PR. **You never merge it, never deploy, and never add
the `ci-reviewed` label**; the owner does all three.

## 0. Read first

`CLAUDE.md`, then `ops/upstream-merge/upstream-merge-hygiene.md` in full: "The merge
itself", "The failure mode that actually bites" and "Traps". The runbook is
authoritative; this file only adds the weekly logistics.

## 0b. The model this runs under (owner, 2026-12-10)

Upstream is a **dependency**, not a codebase we co-edit: our capability never patches an
upstream file (`CLAUDE.md`), and `ops/upstream-decoupling.md` is the plan that removes the
patches we still carry. This sync is how that dependency is bumped **until wave 4** of that
plan (our code as a package, Hermes pinned by tag and bumped by a bot PR). When wave 4
lands, this routine is replaced by the bump bot; delete this file then. Until then every
merge must move the fork towards that end state, never away from it:

- **Count before and after.** `scripts/ci/count_upstream_patches.sh <previous tag> origin/main`
  before the merge, `scripts/ci/count_upstream_patches.sh <tag>` after. The runtime count must
  not grow; put both in the PR and add the merge's row to `ops/upstream-decoupling.md`
  ("Upstream merges"): what it freed, and what it added and why that was unavoidable.
- **When upstream now covers a fork patch, take upstream's and drop ours** (adjusting the fork's
  own tests to the adopted rule, and saying so in the PR). That is the cheapest decoupling
  there is: v1.0.3 freed `cron/scheduler_preflight.py` this way.
- **New fork logic never goes into an upstream file.** Not a resolution, not a CI fix, not a
  test fix. It goes in a fork-owned file (`hermes_cli/fork_ext/`, `cron/fork_ext/`, a plugin,
  `scripts/ci/upstream_merge_*.py`, the fork's `ci.yml`, the fork's `conftest.py` lists) or
  through an input upstream already has. The most an upstream file may get is an E-class seam
  (one to three lines calling fork code), with the reason in the PR.
- **An upstream bug the merge exposes** (a test that cannot pass on our runners, a core bug)
  gets a fork patch only together with a wave 2 entry in `ops/upstream-decoupling.md` holding
  the draft upstream PR text. The owner publishes it.
- **Upstream-merge PRs get their own CI base.** Upstream's diff-scoped checks measure a PR
  against `HEAD^1`, which on a merge PR is every upstream change. The fork's `ci.yml` passes
  the merged tag (`scripts/ci/upstream_merge_base.py`) to `js-tests.yml` as `base_sha`, and the
  ty gate step runs `scripts/ci/upstream_merge_ty_gate.py`, which fails only on errors new
  against both `main` and the tag. Both do nothing on any other PR.

## 1. Is there anything to merge?

```bash
git remote get-url upstream || git remote add upstream https://github.com/NousResearch/hermes-agent.git
git fetch --unshallow origin 2>/dev/null || true   # ancestry on a shallow clone lies
git fetch origin main && git fetch --tags upstream
python3 scripts/upstream_drift.py
```

- Merge **release tags only**, never `upstream/main`. The target is the newest
  upstream release tag that is not an ancestor of `origin/main`, as
  `upstream_drift.py` names it ("upstream's newest is …"). Upstream switched
  from `vYYYY.M.D` to semver (`v0.x.y`) after `v2026.9.24`, and semver is
  newer; canary, `rc.*` and `abandoned-rc.*` tags are not releases. Don't pick
  the target with `git tag --sort=-v:refname` or a `v2026.*` pattern: both
  miss the semver releases (runbook, "Upstream's tag schemes").
- Sanity check before reporting "up to date": if `upstream/main` is thousands
  of commits ahead of the tag you think is newest, list
  `git ls-remote --tags upstream` and look for a new scheme.
- If an open PR titled `Upstream merge: …` already exists, don't open a second one.
  Bring that one up to the newest tag, or leave it and report why. If it has fallen
  behind `main` or conflicts with it, merge `origin/main` into its branch first (a
  merge commit, never a rebase), resolve with the same splice hunt and gate as step 2,
  and push.
- Read the last **Upstream rehearsal** run's summary (Actions tab) before merging: it
  lists the conflicts, lint checks and test files that broke on upstream `main` and which
  are new. Rehearse the exact tag with `gh api -X POST
  repos/br41s/hermes-sandbox/actions/workflows/upstream-rehearsal.yml/dispatches -f ref=main
  -f inputs[target]=<tag>` when its last run is older than the tag.
- **If every tag is merged and no such PR is open, stop.** Reply
  "Upstream: up to date on <tag>", with no branch and no PR.

## 2. Merge

Merge the target tag into a branch cut from `origin/main` with a real merge commit
(`git merge --no-ff <tag>`), never a rebase. Then follow the runbook's merge steps in
order:
- resolve conflicts;
- run `scripts/check_merge_splice.py --base <tag>` after each batch;
- regenerate `uv lock` and the model catalog, never hand-merging them;
- run `scripts/check_fork_collisions.py --ref <tag>` and `scripts/gate.sh`;
- **derive** `UPSTREAM_VERSION` with `python3 scripts/upstream_drift.py --newest-merged`
  (runbook step 7);
  `python3 scripts/upstream_drift.py` must then print "up to date".

Fork rules (see `CLAUDE.md` and section 0b):
- Fork code lives in `hermes_cli/fork_ext/`, `cron/fork_ext/` or a plugin, behind
  one-to-three-line call sites. Re-anchor call sites; never re-paste copies. Where upstream
  now does what our call site did, delete the call site instead.
- **Silent breaks are the new splice.** A fork seam that calls an upstream name merges with no
  conflict when upstream renames it, and fails only at run time (v1.0.3: `agent/secret_scope.py`
  still called `_is_process_home`, which would have silenced Telegram). After the merge, diff
  `ruff check --select F821` against the tag's own tree, and check that every
  `from <upstream module> import <name>` in fork code still resolves.
- Fork tests are the `*_fork.py` files.
- The two invariants hold: prompt caching, and a narrow core.
- Never touch `scripts/whatsapp-lead-bot`.
- Never print environment variable values or secrets.
- No model names or identifiers in commits or PR text.

Hunt for **merge splices** in every file that conflicted: duplicated definitions, or
blocks where both sides survived. That bug class caused six of nine past regressions.
Run the fork test files, and the suites covering every conflicted file. Compare
failures by **filename** against the same suites on `origin/main`, never by raw count.

## 3. PR

Open a PR titled `Upstream merge: <tag>` against `main`. The body covers:
- the tags covered, and the commit and conflicted-file counts;
- **anything you are unsure of, first**;
- **What's new for us** (owner's rule, 2026-12-15): from upstream's release notes for every
  tag covered, the new tools, plugin hooks and `register_*` APIs, commands, panel,
  Telegram/gateway, cron, memory/skills and provider features we could start using, one
  line each with its config key or command, then the defaults that changed under us.
  Mark the ones that touch something we run (a profile, a plugin, a cron job). Only
  what the notes state; say so when a tag has none;
- **every config default that changed**, from
  `python3 scripts/upstream_default_changes.py <previous UPSTREAM_VERSION> <tag>` (it reads
  upstream's own `DEFAULT_CONFIG` at both tags), the `ON` lines first: for each, say whether
  production should keep it or pin it off in `config_pins.py` (v1.0.8 turned
  `plugins.auto_apply` on and only a commit subject showed it);
- each conflict and how it was resolved: union, ours, theirs, or re-anchored;
- gate results, naming any new failing test files;
- the patch count before and after (section 0b), and what the merge freed or added;
- whether the `Dockerfile`, `.dockerignore`, `docker/` or
  `hermes_cli/fork_ext/boot_reconcile.py` changed, since those change how the
  production container boots;
- post-deploy checks from `CLAUDE.md`: wait for `Gateway running` in `agent.log`,
  send a plain message in General, and confirm
  `grep -c "exited UNCLEANLY" /opt/data/logs/gateway.log` did not grow;
- rollback: in Coolify, stop the Hermes app, set its image tag to `sha-<previous main, short 9>`, start it (what `scripts/deploy.sh` does).

Subscribe to the PR's activity and drive CI to green. Fix real failures and answer
auditor findings; never skip or disable a test. If something can't be resolved
safely, open the PR as a **draft** with the exact open question at the top.

## 4. Report

Finish with 3–5 lines: the tag, the PR link, the CI state, and what the owner must decide,
plus the three most useful items from "What's new for us".
