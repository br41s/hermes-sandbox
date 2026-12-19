#!/usr/bin/env python3
"""Create (or re-point) the BigLobster Explorador cron job. Idempotent.

    .venv/bin/python3 scripts/setup_explorador_job.py --dry-run
    .venv/bin/python3 scripts/setup_explorador_job.py

Run as `hermes`, never root (root flips jobs.json ownership), from the
hermes-sandbox clone (prompt_source paths resolve against it).

The job is deliberately created in the default store (no `-p`) and WITHOUT
`workdir`, for the same reasons as the Community job:

* it runs in the default profile, whose process env carries the phone and web
  credentials straight from Coolify, so those never have to be copied into
  every profile's .env by the boot hook;
* the default store's pool is unbounded, while a named profile's runs one job
  at a time (CLAUDE.md, "One cron job at a time per profile; profiles run side
  by side"), so the Explorador does not queue behind another one.

The schedule is in the configured Hermes timezone, which this script prints.

The job gets exactly the toolsets it names plus the ``no_mcp`` sentinel: cron
treats a per-job list as an allowlist and merges every enabled MCP server into
it (``cron/scheduler.py::_merge_mcp_into_per_job_toolsets``), while ``no_mcp``
stops that merge, so no MCP tools reach the unattended job.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("HERMES_HOME", os.path.join(os.path.expanduser("~"), ".hermes"))

JOB_NAME = "Explorador — BigLobster"
PROMPT_SOURCE = "explorador/explorador.prompt"
DEFAULT_SCHEDULE = "0 9 * * *"  # once a day since 2026-12-19 (Brais)
BOARD_SLUG = "explorador"
BOARD_NAME = "Explorador"
# No phone-harness since 2026-12-19: a phone_exec script runs as hermes with every
# secret readable, and this job reads untrusted pages. It comes back once phone_exec
# runs sandboxed (ops/phone.md).
TOOLSETS = ["web", "browser", "vision", "memory", "kanban", "skills", "todo",
            "explorador", "no_mcp"]


def ensure_board(dry_run: bool) -> None:
    """Create the job's board through the same API ``hermes kanban boards create`` uses.

    Creation does NOT select it: a job has no env/board field, so its kanban tools resolve the
    active board (``board=`` arg → ``HERMES_KANBAN_BOARD`` → ``kanban/current`` → ``default``).
    Making it current would move every other board user, so the prompt passes board="explorador".
    """
    from hermes_cli import kanban_db as kb

    if kb.board_exists(BOARD_SLUG):
        print(f"= board {BOARD_SLUG!r} exists")
    else:
        print(f"+ board {BOARD_SLUG!r}")
        if not dry_run:
            kb.create_board(BOARD_SLUG, name=BOARD_NAME)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--schedule", default=DEFAULT_SCHEDULE)
    parser.add_argument("--deliver", default="telegram")
    parser.add_argument("--model", default=None, help="Optional model override for the job")
    parser.add_argument("--provider", default=None, help="Optional provider override for the job")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    from cron.jobs import create_job, list_jobs, update_job

    try:
        from hermes_time import now as hermes_now

        print(f"Hermes timezone: {hermes_now().tzinfo}")
    except Exception:  # health: allow BLE001 -- the timezone probe is optional; its fallback prints
        print("Hermes timezone: (could not resolve — check `hermes config`)")

    prompt = (REPO_ROOT / PROMPT_SOURCE).read_text(encoding="utf-8-sig")
    ensure_board(args.dry_run)

    existing = {j.get("name"): j for j in list_jobs(include_disabled=True)}
    job = existing.get(JOB_NAME)
    if job:
        print(f"= {JOB_NAME} exists ({job['id']}); re-pointing prompt and toolsets")
        if not args.dry_run:
            updates = {"prompt": prompt, "prompt_source": PROMPT_SOURCE,
                       "enabled_toolsets": list(TOOLSETS)}
            if args.model:
                updates["model"] = args.model
            if args.provider:
                updates["provider"] = args.provider
            update_job(job["id"], updates)
    else:
        print(f"+ {JOB_NAME}: '{args.schedule}' → {args.deliver}, toolsets {TOOLSETS}")
        if not args.dry_run:
            created = create_job(
                prompt=prompt,
                schedule=args.schedule,
                name=JOB_NAME,
                deliver=args.deliver,
                model=args.model,
                provider=args.provider,
                enabled_toolsets=list(TOOLSETS),
                prompt_source=PROMPT_SOURCE,
            )
            print(f"  created {created['id']}")
    if args.dry_run:
        print("(dry run — nothing written)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
