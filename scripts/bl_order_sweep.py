#!/usr/bin/env python3
"""The sweep of paid orders, every 10 minutes, as a ``no_agent`` cron script (default store; boot seeds
``$HERMES_HOME/scripts/bl_order_sweep.sh``, which runs this file).

It asks the dashboard to do the work (``POST /api/bl/order/sweep``, signed with
``BL_RENTAL_WEBHOOK_SECRET`` like the rental webhook): the dashboard e-mails the customer's 24 h
and 72 h reminders itself, because a script never sees the SMTP password. It prints what came
back for the CEO, an order open after 7 days or with an expired link, and at 09:00 Madrid the
day's digest, so Hermes delivers it to Telegram. The same call moves every customer domain one
step (``bl_connect/domain.py``: DNS check, Coolify through the runner, the switch), which is why it
runs every 10 minutes; reminders, alerts and the digest are each marked once, so the cadence does
not repeat them. Silent when there is nothing to say: an empty stdout is no delivery. An
unreachable or refusing dashboard prints why and exits 1.

    hermes cron create "*/10 * * * *" --no-agent --script bl_order_sweep.sh --deliver telegram \\
        --name "Pedidos — barrido"

The job registered on 2026-12-15 (``95111db7b93c``) ran hourly; ``cron edit --schedule`` moves it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request

BODY = b'{"action":"sweep"}'


def main() -> int:
    secret = os.environ.get("BL_RENTAL_WEBHOOK_SECRET", "").strip()
    if not secret:
        print("Order sweep: BL_RENTAL_WEBHOOK_SECRET is not set, so no reminder or alert can go out.")
        return 1
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + BODY, hashlib.sha256).hexdigest()
    port = os.environ.get("HERMES_DASHBOARD_PORT", "").strip() or "9119"
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/bl/order/sweep", data=BODY, method="POST",
        headers={"Content-Type": "application/json", "X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={signature}"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            answer = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"Order sweep: the dashboard did not answer ({exc}). No reminder went out this hour.")
        return 1
    lines = list(answer.get("alerts") or [])
    if answer.get("digest"):
        lines.append(answer["digest"])
    if lines:
        print("\n\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
