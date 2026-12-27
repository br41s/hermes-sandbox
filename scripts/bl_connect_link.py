#!/usr/bin/env python3
"""Print the self-serve connect link for one paid order (fork-owned).

Until BigLobster's checkout mints it itself, this is how a WordPress customer gets their
``/conectar`` link: run it in the Hermes container (it reads BL_RENTAL_WEBHOOK_SECRET from
the environment, the secret the rental webhook already uses) and send the printed URL.

    scripts/bl_connect_link.py --order-id ord_123 --slug bl-tienda \
        --client-name "Tienda Ejemplo" --agents gap-hunter [--runs-per-week 2] [--days 14] \
        [--lang en] [--manual product-sheet-writer] [--site-launch]

``--agents shorts`` works too (free Mixkit footage, no key). ``--manual`` names agents of the
order the page does not set up: they are refunded (the last page says so); ``--lang en`` renders
the whole flow in English. ``--site-launch`` is the free website (BigLobster's pack offer): no
site to type, the Site Launch questionnaire instead, then a blank instance from the pool.

A rehearsal's ``--order-id`` starts with ``prueba-`` (or ``test-``, ``canary-``): Control then does
not count it as a paid order.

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

from hermes_cli.bl_connect import chat, flow, order_link, pages, voice


def build_link(order_id: str, slug: str, client_name: str, agents: list[str], runs_per_week: int,
               days: int, email: str | None = None, lang: str = "es", manual: list[str] | None = None,
               site_launch: bool = False) -> str:
    # chat-assistant and ai-receptionist are set up by the page itself (chat.py, voice.py), not by the
    # provisioner: the page splits them out before this same check (routes.py), and the shop sends them
    # under ``agents``.
    unknown = flow.unsupported_agents([a for a in agents if a not in (chat.KEY, voice.KEY)],
                                      "bl-site" if site_launch else None)
    if unknown:
        raise ValueError(f"{unknown} cannot be set up on the connect page")
    from scripts.provision_bl_client import MUTUALLY_EXCLUSIVE_AGENTS  # health: allow PLC0415 -- the provisioner loads cron code; only here

    if set(MUTUALLY_EXCLUSIVE_AGENTS) <= set(agents) | ({"site-setup"} if site_launch else set()):
        raise ValueError(f"{list(MUTUALLY_EXCLUSIVE_AGENTS)} cannot be in one order (Site Launch brings "
                         "site-setup): both fill the site's pages")
    if lang not in pages.LANGS:
        raise ValueError(f"--lang {lang!r}: use one of {', '.join(pages.LANGS)}")
    payload = {"order_id": order_id, "slug": slug, "client_name": client_name, "agents": agents,
               "runs_per_week": runs_per_week, "exp": int(time.time()) + days * 86400}
    if email:
        payload["email"] = email
    if lang != "es":
        payload["lang"] = lang
    if manual:
        payload["manual"] = manual
    if site_launch:
        payload["site_launch"] = True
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
    parser.add_argument("--lang", choices=pages.LANGS, default="es", help="Language of every page of the flow")
    parser.add_argument("--manual", default="",
                        help="Comma-separated agents we activate by hand, e.g. product-sheet-writer")
    parser.add_argument("--site-launch", action="store_true",
                        help="The free website: Site Launch questionnaire and a blank pool instance")
    args = parser.parse_args()
    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    try:
        manual = [m.strip() for m in args.manual.split(",") if m.strip()]
        print(build_link(args.order_id, args.slug, args.client_name, agents, args.runs_per_week, args.days,
                         args.email, args.lang, manual, args.site_launch))
    except (ValueError, RuntimeError) as exc:
        print(f"Could not build the link: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
