#!/usr/bin/env python3
"""Send a blocked phone receptionist set-up to the sites runner again (fork-owned).

``hermes_cli/bl_connect/voice.py`` leaves an order's receptionist ``blocked`` after a step failed three times
(``create_voice_flow``, ``create_phone_inbox`` or ``set_voice_number``), and the CEO hears it. Fix the cause (the runner's log,
``/var/log/bl-sites-runner.log``, names the step that failed), then run it in the Hermes
container as the hermes user:

    scripts/bl_voice_retry.py <order_id>

The runner finds whatever an earlier attempt made in Dograh or Chatwoot and creates only what is missing.
"""

from __future__ import annotations

import asyncio
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from hermes_cli.bl_connect import voice


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    if asyncio.run(voice.retry(sys.argv[1])):
        print(f"{sys.argv[1]}: queued again; the order sweep follows it from here")
        return 0
    print(f"{sys.argv[1]}: no blocked receptionist for this order; nothing changed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
