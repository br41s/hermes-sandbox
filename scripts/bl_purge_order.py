#!/usr/bin/env python3
"""Remove a test order of the connect flow and everything it left in Hermes. Dry run unless ``--apply``.

For an order that was only a rehearsal (Brais's ``prueba-onboarding-1`` on 2026-12-20), so that the
next rehearsal starts from nothing. Never for a paying customer: it deletes their profile.

What it removes, keyed by the order id: the order and its result (``bl_rental_orders.json``), its
notice and reminders (``bl_order_notices.json``), its connect sessions, its domain, chat and
receptionist records, the lead bot's registry entries for its profile, its business rules, the
profile itself (``hermes profile delete``: cron jobs, memory, ``.env``), its line in
``tenant_profiles`` and its backups in ``/opt/data/bl-site-backups/<profile>``.

The pool instance it claimed is retired, never set free: a claimed instance is already set up and
``POST /api/setup/complete`` refuses it, and bl-site's reset leaves translations, uploads and history
behind for the next customer to inherit. The sites runner restocks the pool on its own. What lives
outside Hermes is listed for deleting by hand: the instance's Coolify app (the runner never deletes),
the Chatwoot accounts and the Dograh flow.

Run in the pod as ``hermes``, never as root, while nobody is using ``/conectar``:

    /usr/bin/env PATH=/command:/usr/local/bin:/usr/bin:/bin /command/with-contenv s6-setuidgid hermes \\
        env HOME=/opt/data PYTHONPATH=/opt/hermes /opt/hermes/.venv/bin/python \\
        /opt/hermes/scripts/bl_purge_order.py --order-id prueba-onboarding-1 [--apply]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from hermes_cli import bl_rental_webhook as rental

REFERENCE_URL = "https://cliente.biglobster.top"
BACKUPS_ROOT = Path("/opt/data/bl-site-backups")
# Files whose records are keyed by order id, and the key holding those records ("" = the top level).
BY_ORDER = (("bl_rental_orders.json", ""), ("bl_order_notices.json", "orders"),
            ("bl_order_notices.json", "once"), ("bl_order_notices.json", "renewed"),
            ("bl_site_domains.json", "domains"), ("bl_chat_setup.json", "chats"),
            ("bl_voice_setup.json", "voices"))


def _profile_of(record: dict) -> str:
    result = record.get("result")
    result = result if isinstance(result, dict) else {}
    return str(result.get("profile") or record.get("profile") or record.get("slug") or "")


def _site_of(record: dict) -> str:
    result = record.get("result")
    result = result if isinstance(result, dict) else {}
    return str(result.get("site_url") or record.get("site_url") or "")


def plan(order_id: str) -> dict[str, Any]:
    """Everything the order left, read from the state files; changes nothing."""
    order = rental._load_state("bl_rental_orders.json").get(order_id)
    if not isinstance(order, dict):
        raise SystemExit(f"No order {order_id!r} in bl_rental_orders.json.")
    profile, site = _profile_of(order), _site_of(order)
    if not profile.startswith("bl-"):
        raise SystemExit(f"Order {order_id} names profile {profile!r}, not a rental (bl-…): refusing.")
    if site.rstrip("/") == REFERENCE_URL:
        raise SystemExit(f"Order {order_id} is the reference instance {REFERENCE_URL}: refusing.")
    records = []
    for filename, key in BY_ORDER:
        state = rental._load_state(filename)
        holder = state.get(key) if key else state
        if isinstance(holder, dict) and order_id in holder:
            records.append((filename, key))
    sessions = [sid for sid, s in rental._load_state("bl_connect_sessions.json").items()
                if isinstance(s, dict) and isinstance(s.get("order"), dict) and s["order"].get("order_id") == order_id]
    registry = rental._load_state("bl_chat_registry.json").get("entries") or {}
    accounts = [key for key, item in registry.items() if isinstance(item, dict) and item.get("profile") == profile]
    chat = (rental._load_state("bl_chat_setup.json").get("chats") or {}).get(order_id) or {}
    voice = (rental._load_state("bl_voice_setup.json").get("voices") or {}).get(order_id) or {}
    instance = next((e for e in rental._load_state("bl_site_instances.json").get("instances") or []
                     if isinstance(e, dict) and site and e.get("site_url") == site), None)
    home = rental._hermes_home()
    rules = (rental._load_state("bl_business_rules.json").get("profiles") or {})
    return {"order_id": order_id, "profile": profile, "site_url": site, "records": records,
            "sessions": sessions, "registry_accounts": accounts, "rules": profile in rules,
            "profile_dir": (home / "profiles" / profile) if (home / "profiles" / profile).is_dir() else None,
            "tenant_line": profile in _tenant_lines(home), "backups": BACKUPS_ROOT / profile if (BACKUPS_ROOT / profile).is_dir() else None,
            "instance": instance,
            "chatwoot_accounts": sorted({str(x) for x in (chat.get("account_id"), voice.get("account_id"), *accounts) if x}),
            "dograh_workflow": voice.get("workflow_id")}


def _tenant_lines(home: Path) -> list[str]:
    try:
        text = (home / "tenant_profiles").read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def describe(p: dict[str, Any]) -> list[str]:
    out = [f"Order {p['order_id']} · profile {p['profile']} · site {p['site_url'] or '(none)'}"]
    out += [f"  remove {f}{' → ' + k if k else ''}[{p['order_id']}]" for f, k in p["records"]]
    out += [f"  remove connect session {sid[:8]}…" for sid in p["sessions"]]
    out += [f"  remove lead-bot registry entry, account {a}" for a in p["registry_accounts"]]
    if p["rules"]:
        out.append(f"  remove business rules of {p['profile']}")
    if p["profile_dir"]:
        out.append(f"  delete profile {p['profile']} ({p['profile_dir']})")
    if p["tenant_line"]:
        out.append(f"  remove {p['profile']} from tenant_profiles")
    if p["backups"]:
        out.append(f"  delete backups {p['backups']}")
    inst = p["instance"]
    if inst:
        out.append(f"  retire pool instance {inst.get('site_url')} (status {inst.get('status')} → broken)")
    out.append("By hand afterwards (outside Hermes):")
    if inst:
        out.append(f"  Coolify: delete app {inst.get('coolify_uuid') or inst.get('uuid') or inst.get('site_url')}")
    out += [f"  Chatwoot: delete account {a}" for a in p["chatwoot_accounts"]]
    if p["dograh_workflow"]:
        out.append(f"  Dograh: delete workflow {p['dograh_workflow']}")
    return out


async def apply(p: dict[str, Any]) -> None:
    from hermes_cli import bl_business_rules, bl_chat_registry
    from hermes_cli.bl_connect import sessions

    order_id = p["order_id"]
    for account in p["registry_accounts"]:
        await bl_chat_registry.remove(account)
    if p["rules"]:
        await bl_business_rules.save(p["profile"], {})  # empty rules drop the profile's entry
    async with rental._state_lock:
        for filename, key in p["records"]:
            state = rental._load_state(filename)
            holder = state.get(key) if key else state
            if isinstance(holder, dict):
                holder.pop(order_id, None)
            rental._save_state(filename, state)
        if p["instance"]:
            rental._retire_instance(p["site_url"], order_id, "test order purged")
    async with sessions.lock:
        state = rental._load_state(sessions.FILENAME)
        for sid in p["sessions"]:
            state.pop(sid, None)
        rental._save_state(sessions.FILENAME, state)
    if p["profile_dir"]:
        from hermes_cli.profiles import delete_profile
        delete_profile(p["profile"], yes=True)
    home = rental._hermes_home()
    if p["tenant_line"]:
        kept = [line for line in _tenant_lines(home) if line != p["profile"]]
        (home / "tenant_profiles").write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
    if p["backups"]:
        shutil.rmtree(p["backups"])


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
    asyncio.run(apply(p))
    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
