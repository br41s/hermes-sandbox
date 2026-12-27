#!/usr/bin/env python3
"""Remove a test order of the connect flow and everything it left in Hermes. Dry run unless ``--apply``.

For an order that was only a rehearsal (Brais's ``prueba-onboarding-1`` on 2026-12-20), so that the
next rehearsal starts from nothing. Never for a paying customer: theirs goes through ``/bajas``
(``hermes_cli/bl_offboarding.py``), with its 30 days, its copy and its record.

The removing itself is ``hermes_cli/bl_purge.py``, shared with ``/bajas``; its docstring lists what goes.

The pool instance it claimed is retired, never set free: a claimed instance is already set up and
``POST /api/setup/complete`` refuses it, and bl-site's reset leaves translations, uploads and history
behind for the next customer to inherit. The order sweep then has the sites runner delete its Coolify
app and drops it from the pool's list (``bl_site_ops.cleanup_sweep``), and the pool restocks on its own.
The rest that lives outside Hermes is listed for deleting by hand: the Chatwoot accounts and the Dograh flow.

Run in the pod as ``hermes``, never as root, while nobody is using ``/conectar``:

    /usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes \\
        env HOME=/opt/data PYTHONPATH=/opt/hermes /opt/hermes/.venv/bin/python \\
        /opt/hermes/scripts/bl_purge_order.py --order-id prueba-onboarding-1 [--apply]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Any

from hermes_cli import bl_purge
from hermes_cli import bl_rental_webhook as rental


def plan(order_id: str) -> dict[str, Any]:
    """What the order left, as ``bl_purge.target``; changes nothing."""
    orders = rental._load_state("bl_rental_orders.json")
    order = orders.get(order_id)
    if not isinstance(order, dict):
        raise SystemExit(f"No order {order_id!r} in bl_rental_orders.json.")
    profile = bl_purge.order_profile(order) or str(order.get("slug") or "")
    others = [oid for oid, o in orders.items()
              if oid != order_id and isinstance(o, dict) and bl_purge.order_profile(o) == profile]
    if others:
        raise SystemExit(f"Profile {profile} also belongs to {', '.join(sorted(others))}: refusing.")
    try:
        bl_purge.check(profile, [bl_purge.order_site(order)])
        return bl_purge.target(profile, [order_id])
    except bl_purge.Refused as exc:
        raise SystemExit(f"Order {order_id}: {exc}") from None


def describe(p: dict[str, Any]) -> list[str]:
    out = [f"Order {', '.join(p['orders'])} · profile {p['profile']} · site {', '.join(p['sites']) or '(none)'}"]
    out += [f"  {line}" for line in bl_purge.describe(p)]
    out += [f"  delete the Coolify app of {i['site_url']} (the sites runner, within the hour)" for i in p["instances"]]
    out.append("By hand afterwards (outside Hermes):")
    out += [f"  Chatwoot: delete account {a}" for a in sorted({*p["chat_accounts"], *p["registry"]})]
    out += [f"  Dograh: delete workflow {v['workflow_id']}" for v in p["voice_flows"]]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--apply", action="store_true", help="make the changes (default: only list them)")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:  # windows-footgun: ok (runs only in the Linux pod)
        print("Run this as hermes, never as root (see the docstring).")
        return 1
    p = plan(args.order_id)
    print("\n".join(describe(p)))
    if not args.apply:
        print("\nDry run: nothing changed. Add --apply to do it.")
        return 0
    asyncio.run(bl_purge.apply(p, "test order purged", delete_sites=True))
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
