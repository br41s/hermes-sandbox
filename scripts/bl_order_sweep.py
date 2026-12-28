#!/usr/bin/env python3
"""The sweep of paid orders, every 10 minutes, as a ``no_agent`` cron script (default store; boot seeds
``$HERMES_HOME/scripts/bl_order_sweep.sh``, which runs this file).

It asks the dashboard to do the work (``POST /api/bl/order/sweep``, signed with
``BL_RENTAL_WEBHOOK_SECRET`` like the rental webhook), or the gateway once ``ops/panel-switch.sh``
moved the customers' pages there (``ports``): the dashboard e-mails the customer's 24 h
and 72 h reminders itself, because a script never sees the SMTP password. The same call moves every
customer domain one step (``bl_connect/domain.py``: DNS check, Coolify through the runner, the
switch), which is why it runs every 10 minutes.

**It never prints to stdout, so the job itself never writes to Telegram** (Brais, 2026-12-20: a
message every 10 minutes was noise). The dashboard sends what matters straight to Telegram: a new
order when it arrives, and a stuck order or a failing step the round it is due, each once
(``bl_connect/notices.py``). The 09:00 digest goes to ``agent.log``. An unreachable dashboard is
reported on stderr with exit 0: a non-zero exit would make the cron runner post a failure on
every round.

    hermes cron create "*/10 * * * *" --no-agent --script bl_order_sweep.sh --deliver local \\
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
from pathlib import Path

BODY = b'{"action":"sweep"}'
DASHBOARD_PORT, GATEWAY_PORT = "9119", "9120"
MARKER = "panel-on-gateway"  # in the main home, written by ops/panel-switch.sh


def ports() -> list[str]:
    """Where to ask, first choice first. It must be the process that answers the customers: the locks
    that stop the sweep and an open page from doing one step twice are per process. The other one is
    asked only when nothing listens on the first."""
    dashboard = os.environ.get("HERMES_DASHBOARD_PORT", "").strip() or DASHBOARD_PORT
    # The job is in the default store, so HERMES_HOME is the main home.
    moved = (Path(os.environ.get("HERMES_HOME", "").strip() or "/opt/data") / MARKER).exists()
    return [GATEWAY_PORT, dashboard] if moved else [dashboard, GATEWAY_PORT]


def ask(port: str, headers: dict[str, str]) -> object:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/bl/order/sweep", data=BODY, method="POST", headers=headers)
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def ask_first_listening(headers: dict[str, str]) -> object:
    first, second = ports()
    try:
        return ask(first, headers)
    except urllib.error.URLError as exc:
        if not isinstance(exc.reason, ConnectionRefusedError):
            raise  # it may have started the sweep: a second one would repeat its steps
    return ask(second, headers)


def main() -> int:
    secret = os.environ.get("BL_RENTAL_WEBHOOK_SECRET", "").strip()
    if not secret:
        print("Order sweep: BL_RENTAL_WEBHOOK_SECRET is not set, so no reminder can go out.", file=sys.stderr)
        return 0
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + BODY, hashlib.sha256).hexdigest()
    try:
        answer = ask_first_listening({
            "Content-Type": "application/json", "X-BL-Timestamp": stamp, "X-BL-Signature": f"sha256={signature}"})
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"Order sweep: the dashboard did not answer ({exc}). No reminder went out this round.",
              file=sys.stderr)
        return 0
    alerts = len(answer.get("alerts") or []) if isinstance(answer, dict) else 0
    if alerts:  # the dashboard logged them; a hand run sees how many
        print(f"Order sweep: {alerts} alert(s) in agent.log.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
