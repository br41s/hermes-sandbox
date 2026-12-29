#!/usr/bin/env python3
"""The lobster series' two no-agent cron scripts, and the switch that turns them on.

    scripts/serie_langosta.py activar [--dry-run]    the ledger, the Drive folder and both jobs; idempotent
    scripts/serie_langosta.py publicar               hourly: announce new videos, publish the approved ones
    scripts/serie_langosta.py informe                Mondays: what the test has brought so far

What ``publicar`` and ``informe`` print is the Telegram message; no output is no message. Run as ``hermes``,
never root, on the default profile: the networks' keys live only in its env. Design: ``shorts/STUDIO.md`` §3.11.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("HERMES_HOME", os.path.join(os.path.expanduser("~"), ".hermes"))

REPORT_NAME = "Serie de la langosta — informe semanal"


def switch_on(deliver: str, dry_run: bool) -> int:
    from cron.jobs import create_job, list_jobs
    from hermes_constants import get_hermes_home
    from hermes_time import now
    from plugins.shorts import flow_inbox, serie

    if dry_run:
        print("(dry run: nothing written)")
    else:
        flow_inbox._rclone(["mkdir", serie.drive_remote()])
        serie.switch_on(now().date())
    existing = {job.get("name"): job for job in list_jobs(include_disabled=True)}
    for name, what, schedule in ((serie.JOB_NAME, "publicar", "10 * * * *"), (REPORT_NAME, "informe", "0 10 * * 1")):
        if not dry_run:
            script = Path(get_hermes_home()) / "scripts" / f"serie_{what}.sh"
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text(f"#!/usr/bin/env bash\n# Written by scripts/serie_langosta.py.\ncd {REPO_ROOT} || exit 1\n"
                              f"exec .venv/bin/python scripts/serie_langosta.py {what}\n", encoding="utf-8")
            script.chmod(0o755)
        if name in existing:
            print(f"= {name} exists ({existing[name]['id']})")
            continue
        print(f"+ {name}: '{schedule}' → {deliver}, no agent")
        if not dry_run:
            created = create_job(prompt=None, schedule=schedule, name=name, deliver=deliver, script=f"serie_{what}.sh",
                                 no_agent=True)
            print(f"  created {created['id']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("what", choices=["activar", "publicar", "informe"])
    parser.add_argument("--deliver", default="telegram")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.what == "activar":
        return switch_on(args.deliver, args.dry_run)
    from plugins.shorts import serie

    if text := (serie.advance if args.what == "publicar" else serie.report)():
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
