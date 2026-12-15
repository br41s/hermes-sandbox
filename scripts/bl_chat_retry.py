#!/usr/bin/env python3
"""Send a blocked Chat Assistant set-up to the sites runner again (fork-owned).

``hermes_cli/bl_connect/chat.py`` leaves an order's chat ``blocked`` after three failed
``create_chat_inbox`` tasks, and the CEO hears it. Fix the cause (the runner's log,
``/var/log/bl-sites-runner.log``, names the Chatwoot call that failed), then run it in the Hermes
container as the hermes user:

    scripts/bl_chat_retry.py <order_id>

The runner finds whatever an earlier attempt made in Chatwoot and creates only what is missing.
"""

from __future__ import annotations

import asyncio
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from hermes_cli.bl_connect import chat


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    if asyncio.run(chat.retry(sys.argv[1])):
        print(f"{sys.argv[1]}: queued again; the order sweep follows it from here")
        return 0
    print(f"{sys.argv[1]}: no blocked chat for this order; nothing changed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
