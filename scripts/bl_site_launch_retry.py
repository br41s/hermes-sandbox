#!/usr/bin/env python3
"""Finish a paid Site Launch order the connect page could not finish (fork-owned).

The free website (``hermes_cli/bl_connect/site_launch.py``) keeps what the customer gave in the
order record when the blank-instance pool was empty or provisioning failed, and the customer
was told we finish it within 24 business hours. Fix the cause (restock
``~/.hermes/bl_site_instances.json``, or whatever the CEO notice named), then run it in the
Hermes container as the hermes user:

    scripts/bl_site_launch_retry.py <order_id>

It provisions through the rental webhook's own path, e-mails the panel to the customer, and
prints the outcome (never the panel password: the customer gets it by e-mail, and reopening
their link shows it). An order already provisioned prints that and changes nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from hermes_cli.bl_connect import site_launch


def summary(outcome: dict) -> dict:
    """What is printed: the outcome without the panel password."""
    payload = outcome.get("payload") or {}
    return {"status": outcome["status"], "code": outcome.get("code"), "detail": outcome.get("detail"),
            "profile": payload.get("profile"), "site_url": payload.get("site_url"),
            "panel_url": payload.get("panel_url"), "emailed_to": outcome.get("emailed"),
            "already_provisioned": bool(outcome.get("replay"))}


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    outcome = asyncio.run(site_launch.retry(sys.argv[1]))
    print(json.dumps(summary(outcome), indent=2, ensure_ascii=False))
    return 0 if outcome["status"] == "provisioned" else 1


if __name__ == "__main__":
    sys.exit(main())
