#!/usr/bin/env python3
"""Print the self-serve connect link for one paid order (fork-owned).

Until BigLobster's checkout mints it itself, this is how a WordPress customer gets their
``/conectar`` link: run it in the Hermes container (it reads BL_RENTAL_WEBHOOK_SECRET from
the environment, the secret the rental webhook already uses) and send the printed URL.

    scripts/bl_connect_link.py --order-id ord_123 --slug bl-tienda \
        --client-name "Tienda Ejemplo" --agents gap-hunter [--runs-per-week 2] [--days 14]

The link is valid for ``--days`` and provisions the order once; after that it shows the
"done" page. Format: hermes_cli/bl_connect/order_link.py.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from urllib.parse import urlencode

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from hermes_cli.bl_connect import flow, order_link
from scripts.provision_bl_client import WORDPRESS_AGENT_SOURCES


def build_link(order_id: str, slug: str, client_name: str, agents: list[str], runs_per_week: int,
               days: int, email: str | None = None) -> str:
    unknown = flow.unsupported_agents(agents)
    if unknown:
        raise ValueError(f"{unknown} cannot be set up on the connect page (offered: "
                         f"{sorted(set(WORDPRESS_AGENT_SOURCES) - set(flow.unsupported_agents(list(WORDPRESS_AGENT_SOURCES))))})")
    payload = {"order_id": order_id, "slug": slug, "client_name": client_name, "agents": agents,
               "runs_per_week": runs_per_week, "exp": int(time.time()) + days * 86400}
    if email:
        payload["email"] = email
    return f"{flow.base_url()}/conectar?{urlencode({'o': order_link.mint(payload)})}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--order-id", required=True)
    parser.add_argument("--slug", required=True, help="Profile name for the rental, e.g. bl-tienda")
    parser.add_argument("--client-name", required=True)
    parser.add_argument("--agents", required=True, help="Comma-separated, e.g. gap-hunter")
    parser.add_argument("--runs-per-week", type=int, choices=range(1, 8), default=2)
    parser.add_argument("--days", type=int, default=14, help="How long the link stays valid")
    parser.add_argument("--email", default=None)
    args = parser.parse_args()
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    try:
        print(build_link(args.order_id, args.slug, args.client_name, agents, args.runs_per_week, args.days, args.email))
    except (ValueError, RuntimeError) as exc:
        print(f"Could not build the link: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
